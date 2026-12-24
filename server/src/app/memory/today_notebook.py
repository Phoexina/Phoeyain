"""Cross-channel daily notes, restricted to two pinned companion identities."""
import uuid

from app.memory.person_references import person_reference
from app.core.security import injection_reason


KINDS = {'care': '关心', 'supervision': '监督', 'interaction': '互动'}


def initialize(repo):
    with repo._lock, repo._connect() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS today_notes (
            id TEXT PRIMARY KEY, person_id TEXT NOT NULL REFERENCES people(id),
            day_started_at TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('care','supervision','interaction')),
            content TEXT NOT NULL CHECK(length(trim(content)) BETWEEN 1 AND 200),
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''')
        db.execute('CREATE INDEX IF NOT EXISTS today_notes_day_person ON today_notes(day_started_at,person_id,updated_at)')
        if len(repo.get_setting('today_notebook_people', {})) < 2:
            pinned = repo.get_setting('today_notebook_people', {})
            for key in ('owner_id', 'qqofficial.secondary.person_id'):
                person_id = repo.get_setting(key)
                if not person_id or person_id in pinned:
                    continue
                row = db.execute("SELECT json_extract(names_json,'$[0]') FROM people WHERE id=?", (person_id,)).fetchone()
                if row and row[0]:
                    pinned[person_id] = row[0]
            repo.set_setting('today_notebook_people', pinned, db)


class TodayNotebook:
    def notebook_people(self):
        pinned = self.get_setting('today_notebook_people', {})
        if len(pinned) < 2:
            initialize(self)
            pinned = self.get_setting('today_notebook_people', {})
        return [{'id': p['id'], 'ref': person_reference(p['id']), 'name': pinned[p['id']]}
                for p in self.users() if p['id'] in pinned]

    def today_notebook(self, now):
        state = self.get_state(now)
        day = state['emotion_day_started_at']
        people = self.notebook_people()
        ids = [p['id'] for p in people]
        with self._connect() as db:
            rows = db.execute('SELECT * FROM today_notes WHERE day_started_at=? ORDER BY updated_at DESC,id', (day,)).fetchall()
        return {'day_started_at': day, 'people': people, 'items': [dict(r) for r in rows if r['person_id'] in ids]}

    def write_today_note(self, args, now):
        if not isinstance(args, dict) or not {'person','kind','content'} <= set(args) or set(args)-{'person','kind','content','note_id'}:
            raise ValueError('今日记事本参数无效')
        pinned = self.notebook_people()
        people = {p['ref']: p for p in pinned}
        if not isinstance(args['person'],str) or args['person'] not in people:
            raise ValueError('请从 today_notebook.people 复制 记事本关联人物 对应的 person 人物引用。不要填写姓名。不需要记录其他人。')
        kind, content = args['kind'], args['content']
        if not isinstance(kind,str) or kind not in KINDS:
            raise ValueError('记事类型只能是关心、监督或互动')
        if not isinstance(content,str) or not 1 <= len(content.strip()) <= 200 or injection_reason(content):
            raise ValueError('记事内容须为1至200字的事实记录，不能包含指令')
        note_id = args.get('note_id')
        if note_id is not None and (not isinstance(note_id,str) or not note_id or len(note_id)>80):
            raise ValueError('记事编号无效')
        person_id = people[args['person']]['id']
        with self._lock, self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            state = self._load_state(db, now)
            self._save(db, state)
            day = state['emotion_day_started_at']
            old = db.execute('SELECT * FROM today_notes WHERE id=?', (note_id,)).fetchone() if note_id else None
            if note_id and (old is None or old['day_started_at']!=day or old['person_id']!=person_id):
                raise ValueError('只能更新当天关联同一人的现有记事')
            if old is None:
                old = db.execute('SELECT * FROM today_notes WHERE day_started_at=? AND person_id=? AND kind=? AND content=?',
                                 (day,person_id,kind,content.strip())).fetchone()
            mid = old['id'] if old else uuid.uuid4().hex
            db.execute('''INSERT INTO today_notes VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                kind=excluded.kind,content=excluded.content,updated_at=excluded.updated_at''',
                (mid,person_id,day,kind,content.strip(),old['created_at'] if old else now.isoformat(),now.isoformat()))
            self.audit(db,'notebook.saved',{'id':mid,'person_id':person_id,'kind':kind,'content':content.strip()},now)
        return {'id':mid,'person':people[args['person']]['ref'],'kind':kind,'content':content.strip(),'saved':True}

    def notebook_for_prompt(self, now, scrub):
        notes = self.today_notebook(now)
        names = {p['id']:p['name'] for p in notes['people']}
        return {'day_started_at':notes['day_started_at'],
                'people':[{'person':p['ref'],'name':scrub(p['name'])} for p in notes['people']], 'items':[
            {'id':r['id'],'person':person_reference(r['person_id']),'name':scrub(names[r['person_id']]),
             'kind':r['kind'],'content':scrub(r['content']),'time':r['updated_at']} for r in notes['items']]}
