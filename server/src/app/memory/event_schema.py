"""Events have prose, a nonempty person list, and their sharing scope."""
import hashlib
import json
import uuid
from datetime import datetime, timezone

from app.memory.memory_schema import PARTITIONS, install_memory_view
from app.core.security import ConflictError, injection_reason
from app.memory.event_time import infer_event_time, validate_event_time, strip_redundant_event_time
from app.memory.person_references import directory,normalize_person_references,validate_event_participant_mentions
from app.memory.event_access import canonical_event_access
from app.memory.event_prose import validate_event_prose


def migrate_events(repo):
    with repo._lock, repo._connect() as db:
        if 'id' in {r['name'] for r in db.execute('PRAGMA table_info(relationships)')}:
            return
        columns = {r['name'] for r in db.execute('PRAGMA table_info(event_records)')}
        if 'status' not in columns:
            return
        old = [dict(r) for r in db.execute('SELECT * FROM event_records')]
        if old:
            repo.backup(datetime.now(timezone.utc), 'before-simple-events')
        db.execute('BEGIN IMMEDIATE')
        try:
            people = {r['id']: [p[0] for p in db.execute('SELECT person_id FROM event_people WHERE memory_id=?', (r['id'],))] for r in old}
            for trigger in ('memories_insert','memories_update','memories_delete'):
                db.execute('DROP TRIGGER '+trigger)
            db.execute('DROP VIEW memories')
            db.execute('ALTER TABLE event_records RENAME TO old_event_records')
            db.execute('''CREATE TABLE event_records (
                id TEXT PRIMARY KEY REFERENCES memory_ids(id), content TEXT NOT NULL CHECK(length(trim(content)) BETWEEN 1 AND 50000),
                subject_id TEXT NOT NULL CHECK(json_valid(subject_id) AND json_type(subject_id)='array' AND json_array_length(subject_id) BETWEEN 1 AND 100),
                visibility TEXT NOT NULL DEFAULT 'private' CHECK(visibility IN ('private','session','public')),
                session_id TEXT NOT NULL DEFAULT '', CHECK(visibility<>'session' OR length(session_id)>0))''')
            for action in ('INSERT','UPDATE'):
                db.execute(f'''CREATE TRIGGER event_people_validate_{action.lower()} BEFORE {action} ON event_records BEGIN
                    SELECT CASE WHEN EXISTS (SELECT 1 FROM json_each(NEW.subject_id) j WHERE j.type<>'text' OR NOT EXISTS (SELECT 1 FROM people p WHERE p.id=j.value))
                        OR (SELECT count(DISTINCT value) FROM json_each(NEW.subject_id))<>json_array_length(NEW.subject_id)
                        THEN RAISE(ABORT,'invalid event people') END;
                END''')
                db.execute(f'''CREATE TRIGGER event_people_sync_{action.lower()} AFTER {action} ON event_records BEGIN
                    DELETE FROM event_people WHERE memory_id=NEW.id;
                    INSERT INTO event_people SELECT NEW.id,value FROM json_each(NEW.subject_id);
                END''')
            db.execute('''CREATE TRIGGER event_people_sync_delete AFTER DELETE ON event_records BEGIN
                DELETE FROM event_people WHERE memory_id=OLD.id; END''')
            for row in old:
                participants = sorted(set(people[row['id']] + ([row['subject_id']] if row['subject_id'] else [])))
                db.execute('DELETE FROM event_people WHERE memory_id=?', (row['id'],))
                if row['deleted_at'] or row['status'] != 'approved':
                    # Keep history without reviving removed or unreviewed material.
                    repo.audit(db, 'event.archived_on_migration', {'id':row['id'],'snapshot':row}, datetime.now(timezone.utc))
                    continue
                if not participants:
                    raise ValueError('有效事件缺少关联人物，迁移已回滚')
                db.execute('INSERT INTO event_records VALUES (?,?,?,?,?)',
                    (row['id'],row['content'],json.dumps(participants),row['visibility'],row['session_id']))
                manual=db.execute("SELECT 1 FROM memory_revisions WHERE memory_id=? AND actor='admin' AND operation='update' LIMIT 1",(row['id'],)).fetchone()
                repo.audit(db,'event.saved',{'id':row['id'],'manual':bool(manual) or row['source']=='manual',
                    'input_status':'approved','snapshot':{'content':row['content'],'subject_id':participants,
                    'visibility':row['visibility'],'session_id':row['session_id']}},datetime.now(timezone.utc))
            db.execute('DROP TABLE old_event_records')
            install_memory_view(db, PARTITIONS, simple_events=True)
            repo.set_setting('simple_events', True, db)
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('事件结构迁移外键校验失败')
            db.commit()
        except BaseException:
            db.rollback()
            raise


def event_etag(row):
    return hashlib.sha256(json.dumps(dict(row),sort_keys=True,ensure_ascii=False).encode()).hexdigest()


class EventRecords:
    def public_memory(self, value):
        if value.get('kind') != 'long' or value.get('category') != 'event':
            return value
        with self._connect() as db:
            row = db.execute('SELECT * FROM event_records WHERE id=?',(value['id'],)).fetchone()
            if row is None:
                raise KeyError(value['id'])
            result=dict(row);result['access_groups']=json.loads(result.pop('access_groups_json'))
            return {**result, 'subject_id':json.loads(row['subject_id']), 'etag':event_etag(row),
                'kind':'long','category':'event','in_profile':False}

    def save_event(self, value, now, expected_etag=None, db=None):
        if db is None:
            with self._lock, self._connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
                return self.save_event(value,now,expected_etag,connection)
        mid = value.get('id') or uuid.uuid4().hex
        current = db.execute('SELECT * FROM event_records WHERE id=?',(mid,)).fetchone()
        existing=db.execute('SELECT * FROM memories WHERE id=?',(mid,)).fetchone()
        if expected_etag is not None and (current is None or event_etag(current)!=expected_etag):
            raise ConflictError('事件已修改或删除，请刷新后重试')
        content = value.get('content',current['content'] if current else '').strip()
        if not content or len(content)>50000 or injection_reason(content):
            raise ValueError('事件正文无效或包含指令型内容')
        occurred_at=value.get('occurred_at',current['occurred_at'] if current else infer_event_time(content))
        if occurred_at is not None:
            occurred_at=validate_event_time(occurred_at)
            content=strip_redundant_event_time(content,occurred_at)
            if not content:
                raise ValueError('事件正文需要描述发生的事情，不能只有日期')
        legacy_import = value.get('source') == 'v1'
        people = directory(db)
        if value.get('_canonicalize_people') or value.get('source')=='daily_memory' or '{{person:' in content:
            content=normalize_person_references(content,people)
        if not legacy_import:
            validate_event_prose(content,people)
        subject = value.get('subject_id')
        if isinstance(subject,list):
            participants=subject
        elif 'participant_ids' in value and value['participant_ids'] is not None:
            participants=value['participant_ids']
        elif current:
            participants=json.loads(current['subject_id'])
        else:
            participants=[subject] if isinstance(subject,str) and subject else []
            # Legacy imports can resolve explicit existing account references, never invent people.
            if value.get('source')=='v1':
                original = db.execute('SELECT original_json FROM imported_records WHERE source_key=?',(value.get('source_key'),)).fetchone()
                edge=json.loads(original[0]) if original else {}
                endpoints={edge.get('source'),edge.get('target')}
                text=content+' '+str(value.get('source_key',''))
                import re
                accounts=set(re.findall(r'QQ(\d{5,12})(?!\d)',text))
                accounts.update(re.findall(r'(?:mem|seed)_event_(\d{5,12})_',text))
                for row in db.execute('SELECT * FROM people'):
                    identities={r[0] for r in db.execute('SELECT external_id FROM identities WHERE person_id=?',(row['id'],))}
                    source_key=str(value.get('source_key',''))
                    source_actor=any(source_key.startswith('doc:'+prefix+'_event_'+external+'_') for external in identities for prefix in ('mem','seed'))
                    if source_actor or identities & accounts or any(name in endpoints for name in json.loads(row['names_json'])) or any(('QQ'+i) in endpoints for i in identities):
                        participants.append(row['id'])
        if not isinstance(participants,list) or not 1<=len(participants)<=100 or any(not isinstance(p,str) or not p for p in participants):
            raise ValueError('事件 subject_id 必须是非空人物 ID 列表，最多 100 位')
        participants=sorted(set(participants))
        known_ids = {person['id'] for person in people}
        if any(p not in known_ids for p in participants):
            raise ValueError('事件关联人物不存在')
        if not legacy_import:
            validate_event_participant_mentions(content, participants, people)
        visibility,access_groups=canonical_event_access(value,current)
        session=value.get('session_id',current['session_id'] if current else '')
        if visibility not in {'private','public','session'} or (visibility=='session' and not session):
            raise ValueError('事件可见范围或会话无效')
        registry=db.execute('SELECT 1 FROM memory_ids WHERE id=?',(mid,)).fetchone()
        existing=db.execute('SELECT * FROM memories WHERE id=?',(mid,)).fetchone()
        if registry and not existing:
            raise ConflictError('事件已删除，不能通过旧请求恢复')
        if not registry:
            db.execute('INSERT INTO memory_ids(id,source,source_key) VALUES (?,?,?)',
                (mid,value.get('source','manual'),value.get('source_key')))
        elif not current:
            for table in ('short_term_records','person_records','knowledge_records'):
                db.execute(f'DELETE FROM {table} WHERE id=?',(mid,))
        db.execute('''INSERT INTO event_records(id,content,subject_id,visibility,session_id,occurred_at,access_groups_json) VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            content=excluded.content,subject_id=excluded.subject_id,visibility=excluded.visibility,session_id=excluded.session_id,occurred_at=excluded.occurred_at,access_groups_json=excluded.access_groups_json''',
            (mid,content,json.dumps(participants),visibility,session,occurred_at,json.dumps(access_groups,ensure_ascii=False)))
        origin=db.execute('SELECT source FROM memory_ids WHERE id=?',(mid,)).fetchone()[0]
        self.audit(db,'event.saved',{'id':mid,'input_status':value.get('status','approved'),'manual':bool(value.get('_manual')) or expected_etag is not None or origin not in {'v1','daily_memory','relationship_description'},
            'snapshot':{'content':content,'subject_id':participants,'visibility':visibility,'session_id':session,'occurred_at':occurred_at,'access_groups':access_groups}},now)
        self._index(db,mid,now)
        return self._memory(db,db.execute('SELECT * FROM memories WHERE id=?',(mid,)).fetchone())

    def delete_event(self, mid, now, expected_etag=None, db=None):
        if db is None:
            with self._lock, self._connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
                return self.delete_event(mid,now,expected_etag,connection)
        row=db.execute('SELECT * FROM event_records WHERE id=?',(mid,)).fetchone()
        if not row or (expected_etag is not None and expected_etag!=event_etag(row)):
            raise ConflictError('事件已修改或删除，请刷新后重试')
        self.audit(db,'event.deleted',{'id':mid,'snapshot':dict(row)},now)
        db.execute('DELETE FROM event_records WHERE id=?',(mid,))
        db.execute('DELETE FROM memory_fts WHERE memory_id=?',(mid,))
