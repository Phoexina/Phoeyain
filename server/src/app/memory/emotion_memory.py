"""Durable successful emotion expressions, separate from daily extraction."""
import json
import re

from app.memory.event_access import EVENT_GROUPS, event_access_sql


def save_expression(db, event_id, value, created_at):
    reason = (value.get('reason') or '').strip()
    if value.get('emotion') not in {'happy', 'unhappy'} or not reason or reason == '未记录原因':
        return
    session = value.get('session_id') or ''
    if not session and value.get('run_id'):
        row = db.execute('SELECT details_json FROM behavior_records WHERE run_id=?', (value['run_id'],)).fetchone()
        if row:
            session = json.loads(row[0]).get('session') or ''
    channel_id = session.removeprefix('onebot:group:')
    channel = db.execute('SELECT permission_group FROM conversation_channels WHERE id=?', (channel_id,)).fetchone()
    permission = channel[0] if channel else None
    groups = [permission] if permission in EVENT_GROUPS else []
    db.execute('''INSERT OR IGNORE INTO emotion_records
        (event_id,target_id,emotion,reason,created_at,run_id,visibility,access_groups_json)
        VALUES (?,?,?,?,?,?,'private',?)''',
        (event_id, value.get('target_id'), value['emotion'], reason,
         created_at, value.get('run_id'), json.dumps(groups, ensure_ascii=False)))


def initialize(repo):
    with repo._lock, repo._connect() as db:
        db.executescript('''CREATE TABLE IF NOT EXISTS emotion_records (
            event_id INTEGER PRIMARY KEY,
            target_id TEXT,
            emotion TEXT NOT NULL CHECK(emotion IN ('happy','unhappy')),
            reason TEXT NOT NULL, created_at TEXT NOT NULL,
            run_id TEXT, visibility TEXT NOT NULL, access_groups_json TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS emotion_target_time ON emotion_records(target_id,created_at DESC,event_id DESC);
        ''')
        db.execute('BEGIN IMMEDIATE')
        if 'session_id' in {row['name'] for row in db.execute('PRAGMA table_info(emotion_records)')}:
            db.execute('ALTER TABLE emotion_records DROP COLUMN session_id')
        db.execute("DELETE FROM emotion_records WHERE trim(reason) IN ('','未记录原因')")
        for row in db.execute("SELECT * FROM events WHERE type='emotion.expressed' AND id NOT IN (SELECT event_id FROM emotion_records)").fetchall():
            save_expression(db, row['id'], json.loads(row['content_json']), row['created_at'])


class EmotionMemory:
    def emotion_memories(self, *, target_id=None, target_filter=False, emotion='', limit=50, offset=0,
                         actor=None, session='', scene='', now=None, query='', target_ids=()):
        clauses, args = ['1'], []
        if target_filter:
            clauses.append('e.target_id IS ?')
            args.append(target_id)
        if emotion:
            clauses.append('e.emotion=?')
            args.append(emotion)
        if actor is not None:
            acl, acl_args = event_access_sql(self, actor, session, scene)
            clauses.append('(' + acl + ')')
            args.extend(acl_args)
        if now is not None:
            clauses.append('julianday(e.created_at)<=julianday(?)')
            args.append(now.isoformat())
        if query:
            terms = [word for word in re.findall(r"[\w]{2,}", query.casefold()) if word not in {'心情','情绪','感受','原因'}]
            matches = ['instr(lower(e.reason),?)>0' for _ in terms]
            args.extend(terms)
            if target_ids:
                matches.append('e.target_id IN (SELECT value FROM json_each(?))')
                args.append(json.dumps(target_ids))
            for label, aliases in [('happy', ('开心','高兴','快乐')), ('unhappy', ('不开心','难过','生气','不高兴'))]:
                if any(word in query for word in aliases) and not (label=='happy' and '不开心' in query):
                    matches.append('e.emotion=?')
                    args.append(label)
            if any(word in query for word in ('自己','小啾','我为什么')):
                matches.append('e.target_id IS NULL')
            if matches:
                clauses.append('('+' OR '.join(matches)+')')
        where = ' AND '.join(clauses)
        with self._connect() as db:
            total = db.execute('SELECT count(*) FROM emotion_records e WHERE '+where, args).fetchone()[0]
            rows = db.execute('SELECT e.* FROM emotion_records e WHERE '+where+
                ' ORDER BY julianday(e.created_at) DESC,e.event_id DESC LIMIT ? OFFSET ?', [*args, limit, offset]).fetchall()
        return {'total': total, 'items': [dict(row) for row in rows]}

    def prompt_emotions(self, target_id, limit, actor, session, scene, now, scrub):
        rows = self.emotion_memories(target_id=target_id, target_filter=True, limit=limit,
                                    actor=actor, session=session, scene=scene, now=now)['items']
        return [{'time': r['created_at'], 'emotion': r['emotion'], 'reason': scrub(r['reason'])} for r in rows]
