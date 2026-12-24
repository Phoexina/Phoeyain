from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from messaging.protocol import display_name

from .security import ConflictError, SecurityError, injection_reason, normalized
from .store import Store
from .behavior import current_run
from .pet import AFFINITY_EMOTION_POINTS, EmotionConfirmationRequired, express
from . import call_log
from . import emotion_memory
from . import daily_diary
from . import today_notebook
from . import channel_profiles
from .memory_schema import initialize_memory_storage
from .people_schema import DEFAULT_AFFINITY, migrate_people
from .relationship_schema import address_key,migrate_relationships,migrate_relationship_text
from .event_schema import EventRecords, event_etag, migrate_events
from .event_time import migrate_event_time
from .person_references import token_for,person_reference,directory,normalize_person_references
from .qq_groups import QQGroups,initialize_qq_groups,PERMISSION_GROUPS
from .event_access import migrate_event_access,event_access_sql
from .knowledge import migrate_knowledge,update_knowledge_fields
from .conversation_storage import ConversationStorage,initialize_conversation_storage,enrich,invalidate_original,invalidate_summary,install_range_guards,initialize_message_quotes,disable_conversation_expiry
from .image_archive import ConversationImages, initialize_images
from messaging.protocol import validate_forwarded_messages


# Older v2 imports grouped all non-QQ nodes as knowledge. Present their original
# entity type without rewriting user content or overriding an edited category.
MEMORY_ENTRIES = """WITH memory_entries AS (
    SELECT m.*, CASE WHEN m.source='v1' AND m.category='knowledge' AND m.version=1
        AND m.source_key LIKE 'node:%' THEN COALESCE((
            SELECT CASE lower(json_extract(i.original_json,'$.entity_type'))
                WHEN 'person' THEN 'person' WHEN 'event' THEN 'event'
                WHEN 'creature' THEN 'creature' WHEN 'knowledge' THEN 'knowledge'
                ELSE 'knowledge' END
            FROM imported_records i WHERE i.source_key=m.source_key), m.category)
        ELSE m.category END AS display_category FROM memories m
) """


def stamp(now: datetime) -> str:
    if now.tzinfo is None:
        raise ValueError("时间必须包含时区")
    return now.isoformat()


def person_ref(user_id: str) -> str:
    return person_reference(user_id)


class Repository(channel_profiles.ChannelProfiles, today_notebook.TodayNotebook, emotion_memory.EmotionMemory, daily_diary.DailyDiary, ConversationStorage, ConversationImages, EventRecords, QQGroups, Store):
    def __init__(self, path: Path, short_hours: int = 72):
        self.log_dir=path.parent/'Log'
        self.behavior_ready=False
        super().__init__(path)
        self.short_hours = short_hours
        with self._connect() as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(f"""
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS people (
                    id TEXT PRIMARY KEY, names_json TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    entity_type TEXT NOT NULL DEFAULT 'person' CHECK(entity_type IN ('person','pet')),
                    affinity INTEGER NOT NULL DEFAULT {DEFAULT_AFFINITY} CHECK(typeof(affinity)='integer' AND affinity BETWEEN 0 AND 100));
                CREATE TABLE IF NOT EXISTS web_sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
                    expires_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS identities (
                    platform TEXT NOT NULL, external_id TEXT NOT NULL, person_id TEXT NOT NULL REFERENCES people(id),
                    PRIMARY KEY(platform, external_id));
                CREATE TABLE IF NOT EXISTS relationships (
                    id TEXT PRIMARY KEY, subject_id TEXT NOT NULL REFERENCES people(id),
                    predicate TEXT NOT NULL, object_id TEXT NOT NULL REFERENCES people(id),
                    description TEXT NOT NULL DEFAULT '', visibility TEXT NOT NULL DEFAULT 'public',
                    source TEXT NOT NULL DEFAULT 'manual', version INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('long','short')),
                    category TEXT NOT NULL, content TEXT NOT NULL, subject_id TEXT REFERENCES people(id),
                    session_id TEXT NOT NULL DEFAULT '', message_role TEXT NOT NULL DEFAULT '',
                    visibility TEXT NOT NULL CHECK(visibility IN ('private','session','public')),
                    status TEXT NOT NULL CHECK(status IN ('approved','pending','quarantined')),
                    source TEXT NOT NULL, source_key TEXT, evidence TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, expires_at TEXT,
                    deleted_at TEXT, version INTEGER NOT NULL DEFAULT 1,
                    UNIQUE(source, source_key));
                CREATE TABLE IF NOT EXISTS event_people (
                    memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
                    person_id TEXT NOT NULL REFERENCES people(id),
                    PRIMARY KEY(memory_id,person_id));
                CREATE INDEX IF NOT EXISTS event_people_person ON event_people(person_id,memory_id);
                CREATE TABLE IF NOT EXISTS memory_revisions (
                    revision_id INTEGER PRIMARY KEY AUTOINCREMENT, memory_id TEXT NOT NULL,
                    version INTEGER NOT NULL, operation TEXT NOT NULL, snapshot_json TEXT NOT NULL,
                    actor TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(memory_id UNINDEXED, content, tokenize='trigram');
                CREATE TABLE IF NOT EXISTS rebuild_runs (
                    id TEXT PRIMARY KEY, reason TEXT NOT NULL, started_at TEXT NOT NULL,
                    completed_at TEXT, indexed INTEGER NOT NULL DEFAULT 0,
                    expired INTEGER NOT NULL DEFAULT 0, backup TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS channel_receipts (
                    channel TEXT NOT NULL, event_id TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(channel,event_id));
                CREATE TABLE IF NOT EXISTS imported_records (
                    source_key TEXT PRIMARY KEY, original_json TEXT NOT NULL, imported_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS behavior_run ON events(json_extract(content_json,'$.run_id'));
            """)
            if "in_profile" not in {row[1] for row in db.execute("PRAGMA table_info(memories)")}:
                db.execute("ALTER TABLE memories ADD COLUMN in_profile INTEGER NOT NULL DEFAULT 0 CHECK(in_profile IN (0,1))")
            relation_columns = {row[1] for row in db.execute("PRAGMA table_info(relationships)")}
            if 'id' in relation_columns and "status" not in relation_columns:
                db.execute("ALTER TABLE relationships ADD COLUMN status TEXT NOT NULL DEFAULT 'approved' CHECK(status IN ('approved','pending','quarantined'))")
        migrate_people(self)
        initialize_memory_storage(self)
        migrate_relationships(self)
        migrate_relationship_text(self)
        migrate_events(self)
        migrate_event_time(self)
        initialize_qq_groups(self)
        channel_profiles.initialize(self)
        migrate_event_access(self)
        migrate_knowledge(self)
        initialize_conversation_storage(self)
        initialize_message_quotes(self)
        disable_conversation_expiry(self)
        install_range_guards(self)
        initialize_images(self)
        call_log.initialize(self)
        emotion_memory.initialize(self)
        daily_diary.initialize(self)
        today_notebook.initialize(self)
        from .expression_learning import initialize as initialize_expressions
        initialize_expressions(self)
        self.migrate_group_initiative_counts()
        self.behavior_ready=True

    def _connect(self) -> sqlite3.Connection:
        db = super()._connect()
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=15000")
        return db

    def get_setting(self, key: str, default=None):
        with self._connect() as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def save_web_session(self, token_hash: str, user_id: str, expires_at: str, now: str) -> None:
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM web_sessions WHERE expires_at <= ?", (now,))
            db.execute("INSERT INTO web_sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                       (token_hash, user_id, expires_at))

    def web_session_user(self, token_hash: str, now: str) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT user_id FROM web_sessions WHERE token_hash = ? AND expires_at > ?",
                             (token_hash, now)).fetchone()
            return row["user_id"] if row else None

    def revoke_web_session(self, token_hash: str) -> None:
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM web_sessions WHERE token_hash = ?", (token_hash,))

    def revoke_all_web_sessions(self) -> None:
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM web_sessions")

    def set_setting(self, key: str, value, db=None) -> None:
        if db is None:
            with self._lock, self._connect() as connection:
                self.set_setting(key, value, connection)
            return
        db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, json.dumps(value, ensure_ascii=False)))

    @staticmethod
    def _identity_ids(db):
        return {r['key']:json.loads(r['value']) for r in db.execute(
            "SELECT key,value FROM settings WHERE key IN ('owner_id','bot_id')")}

    def _person(self,row,db=None,*,identity_ids=None) -> dict | None:
        if not row:
            return None
        if identity_ids is None:
            if db is None:
                with self._connect() as connection:
                    return self._person(row,connection)
            identity_ids=self._identity_ids(db)
        value = dict(row)
        value.pop('address_as',None)
        value["names"] = json.loads(value.pop("names_json"))
        value['groups']=json.loads(value.pop('groups_json'))
        value['role']='bot' if value['id']==identity_ids.get('bot_id') else (
            ('owner' if value['id']==identity_ids.get('owner_id') else 'admin')
            if value['entity_type'] == 'person' and '管理员组' in value['groups'] else 'user')
        value['ref']=person_ref(value['id'])
        return value

    @staticmethod
    def person_etag(db, row):
        identities = [tuple(r) for r in db.execute('SELECT platform,external_id FROM identities WHERE person_id=? ORDER BY platform,external_id', (row['id'],))]
        return hashlib.sha256(json.dumps({'person': dict(row), 'identities': identities}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def users(self, *, include_updated_at=False) -> list[dict]:
        with self._connect() as db:
            unified=db.execute("SELECT value FROM settings WHERE key='unified_person_profiles'").fetchone()
            unified=bool(unified and json.loads(unified[0]))
            rows = db.execute("SELECT * FROM people ORDER BY id").fetchall()
            identity_ids=self._identity_ids(db)
            result = [self._person(r,identity_ids=identity_ids) for r in rows]
            updated_at = {}
            if include_updated_at:
                updated_at = dict(db.execute("""
                    SELECT person_id, created_at FROM (
                        SELECT json_extract(content_json,'$.id') AS person_id, created_at,
                            row_number() OVER (PARTITION BY json_extract(content_json,'$.id')
                                               ORDER BY julianday(created_at) DESC, id DESC) AS recency
                        FROM events WHERE type='identity.saved'
                    ) WHERE recency=1
                """))
            aliases=self.get_setting('person_id_aliases',{})
            for person in result:
                if include_updated_at:
                    person['updated_at'] = updated_at.get(person['id'])
                person['legacy_ids']=[uid for uid,target in aliases.items() if target==person['id']]
                person['legacy_refs']=[person_ref(uid) for uid in person['legacy_ids']]
                person['etag'] = self.person_etag(db, next(r for r in rows if r['id'] == person['id']))
                person["identities"] = [dict(r) for r in db.execute(
                    "SELECT platform,external_id FROM identities WHERE person_id=?", (person["id"],))]
                person["records"] = [] if unified else [dict(r) for r in db.execute(MEMORY_ENTRIES + """SELECT * FROM memory_entries
                    WHERE subject_id=? AND in_profile=1 AND category<>'relationship'
                    ORDER BY CASE status WHEN 'approved' THEN 0 WHEN 'pending' THEN 1 ELSE 2 END,
                    CASE WHEN source_key LIKE 'node:%' THEN 0 ELSE 1 END,updated_at DESC,id""", (person["id"],))]
                person["event_count"] = db.execute("""SELECT count(*) FROM event_people e JOIN memories m ON m.id=e.memory_id
                    WHERE e.person_id=? AND m.kind='long' AND m.category='event' AND m.in_profile=0
                    AND m.deleted_at IS NULL""", (person["id"],)).fetchone()[0]
            return result

    @staticmethod
    def _memory(db, row) -> dict:
        value = dict(row)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='conversation_summaries'").fetchone():enrich(db,value)
        if value.get('kind')=='long' and value.get('category')=='knowledge' and 'title' in {r['name'] for r in db.execute('PRAGMA table_info(knowledge_records)')}:
            k=db.execute('SELECT * FROM knowledge_records WHERE id=?',(value['id'],)).fetchone()
            if k:value.update(title=k['title'],details=k['content'],related_people=json.loads(k['related_people_json']),access_groups=json.loads(k['access_groups_json']))
        value["participant_ids"] = [r[0] for r in db.execute(
            "SELECT person_id FROM event_people WHERE memory_id=? ORDER BY person_id", (value["id"],))]
        if value.get('category')=='event' and value.get('version')==0:
            event=db.execute('SELECT * FROM event_records WHERE id=?',(value['id'],)).fetchone()
            value['etag']=event_etag(event)
            value['occurred_at']=event['occurred_at']
            value['access_groups']=json.loads(event['access_groups_json'])
        return value

    def user(self, user_id: str) -> dict:
        with self._connect() as db:
            row = db.execute("SELECT * FROM people WHERE id=?", (user_id,)).fetchone()
            person = self._person(row,db)
            if person:
                person['etag'] = self.person_etag(db, row)
        if not person:
            raise KeyError(user_id)
        return person

    def save_user(self, value: dict, now: datetime, actor: str = "admin", expected_etag: str | None = None, db=None) -> dict:
        if db is None:
            with self._lock, self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                return self.save_user(value, now, actor, expected_etag, connection)
        user_id = value.get("id") or "user:" + uuid.uuid4().hex
        current = db.execute("SELECT * FROM people WHERE id=?", (user_id,)).fetchone()
        if current and (expected_etag is None or self.person_etag(db, current) != expected_etag):
            raise ConflictError("身份资料已更新，请刷新后重试")
        identity_ids=self._identity_ids(db)
        legacy_role=value.get('role') if 'groups' not in value else None
        entity_type = value.get("entity_type", current['entity_type'] if current else 'person')
        if entity_type not in {"person", "pet"}:
            raise ValueError("人物类型无效")
        affinity = value.get('affinity', current['affinity'] if current else DEFAULT_AFFINITY)
        if isinstance(affinity, bool) or not isinstance(affinity, int) or not 0 <= affinity <= 100:
            raise ValueError('好感度须为 0 到 100 的整数')
        names = list(dict.fromkeys(n.strip() for n in value.get("names", []) if n.strip()))
        if entity_type == "pet" and not names:
            raise ValueError("宠物资料需要名称，不需要渠道账号")
        if any(len(n) > 80 or injection_reason(n) for n in names):
            raise ValueError("昵称含无效内容")
        summary=value.get('summary',current['summary'] if current else '').strip()
        if len(summary)>4000:
            raise ValueError('人物简介最多4000字')
        if self.get_setting('unified_person_profiles'):
            persons=[p for p in directory(db) if p['id']!=user_id]+[{'id':user_id,'names':names,'identities':value.get('identities',[])}]
            summary=normalize_person_references(summary,persons)
            if len(summary)>4000:
                raise ValueError('人物简介最多4000字（含人物引用）')
        groups=value.get('groups',json.loads(current['groups_json']) if current else [])
        allowed_groups=PERMISSION_GROUPS
        if not isinstance(groups,list) or any(not isinstance(g,str) or g not in allowed_groups for g in groups):
            raise ValueError('人物分组无效')
        if legacy_role in {'owner','admin'}:
            groups=[*groups,'管理员组']
        groups=[g for g in allowed_groups if g in groups]
        if user_id==identity_ids.get('owner_id') and '管理员组' not in groups:
            raise ValueError('当前管理端绑定人物必须属于管理员组')
        if entity_type=='pet' and (user_id in (identity_ids.get('bot_id'),identity_ids.get('owner_id')) or legacy_role in {'owner','admin','bot'}):
            raise ValueError('宠物不能设为管理身份或 Phoeyain 本人')
        if (user_id==identity_ids.get('bot_id') or legacy_role=='bot') and '管理员组' in groups:
            raise ValueError('Phoeyain 本人不能加入管理员组')
        if legacy_role=='owner' and not identity_ids.get('owner_id'):
            self.set_setting('owner_id',user_id,db)
        if legacy_role=='bot' and not identity_ids.get('bot_id'):
            self.set_setting('bot_id',user_id,db)
        db.execute("""INSERT INTO people(id,names_json,summary,entity_type,affinity,groups_json) VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                   names_json=excluded.names_json,summary=excluded.summary,
                   entity_type=excluded.entity_type,affinity=excluded.affinity,groups_json=excluded.groups_json""",
                   (user_id, json.dumps(names, ensure_ascii=False), summary,
                    entity_type, affinity,json.dumps(groups,ensure_ascii=False)))
        if current and names != json.loads(current['names_json']):
            self.remove_duplicate_addresses(db, now, object_id=user_id)
        if "identities" in value:
            db.execute("DELETE FROM identities WHERE person_id=?", (user_id,))
            for identity in value["identities"]:
                platform, external = identity["platform"], str(identity["external_id"]).strip()
                if platform not in {"qq", "wechat", "web"} or not external or len(external) > 128:
                    raise ValueError("渠道身份无效")
                existing = db.execute("SELECT person_id FROM identities WHERE platform=? AND external_id=?", (platform, external)).fetchone()
                if existing and existing[0] != user_id:
                    raise ConflictError("该渠道账号已经绑定其他人物")
                db.execute("INSERT INTO identities VALUES (?,?,?)", (platform, external, user_id))
        self.audit(db, "identity.saved", {"id": user_id, "actor": actor}, now)
        if not current or groups!=json.loads(current['groups_json']):
            self.audit(db,'person.groups_updated',{'id':user_id,'before':json.loads(current['groups_json']) if current else [],'after':groups,'actor':actor},now)
        if not current or summary!=current['summary']:
            self.audit(db,'person.summary_updated',{'id':user_id,'previous_summary':current['summary'] if current else '',
                'summary':summary,'actor':actor},now)
        saved_row = db.execute("SELECT * FROM people WHERE id=?", (user_id,)).fetchone()
        saved = self._person(saved_row,db)
        saved['etag'] = self.person_etag(db, saved_row)
        return saved

    def resolve(self, platform: str, external_id: str, now: datetime, *, name: str | None = None) -> dict:
        """Only call with metadata obtained from an authenticated transport."""
        external_id = str(external_id).strip()
        if not external_id or len(external_id) > 128:
            raise SecurityError("渠道缺少可信的发送者标识")
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT p.* FROM people p JOIN identities i ON p.id=i.person_id WHERE i.platform=? AND i.external_id=?",
                             (platform, external_id)).fetchone()
            if row and json.loads(row['names_json']):
                return self._person(row,db)
            name = display_name(name)
            name_key = normalized(name).strip().casefold()
            if (not name_key or name_key == external_id.casefold() or injection_reason(name)
                    or any(normalized(alias[0]).strip().casefold() == name_key for alias in db.execute(
                        'SELECT alias.value FROM people, json_each(people.names_json) AS alias'))):
                name = ''
            actor = 'channel:' + platform
            if row:
                if not name:
                    return self._person(row, db)
                return self.save_user({'id': row['id'], 'names': [name]}, now, actor=actor,
                                      expected_etag=self.person_etag(db, row), db=db)
            return self.save_user({'names': [name] if name else [], 'identities': [
                {'platform': platform, 'external_id': external_id}]}, now, actor=actor, db=db)

    def _relationships(self, db):
        snapshots = {}
        for event in db.execute("SELECT content_json FROM events WHERE type='relationship.saved' ORDER BY id"):
            state = json.loads(event[0]).get('snapshot')
            if state:
                snapshots[(state['subject_id'],state['predicate'],state['object_id'])] = state
        result = []
        for row in db.execute('SELECT * FROM relationships ORDER BY subject_id,predicate,object_id'):
            pair = (row['subject_id'],row['predicate'],row['object_id'])
            state = snapshots.get(pair, {})
            result.append({**dict(row), 'id':state.get('id',hashlib.sha256(json.dumps(pair).encode()).hexdigest()),
                'version':state.get('version',1), 'source':state.get('source','manual'),
                'visibility':'public', 'status':state.get('status','approved'),
                'active':state.get('status','approved') == 'approved', 'description':'',
                'record_id':None, 'deleted_source':False})
        return result

    def relationships(self, active_only=False):
        with self._connect() as db:
            return [r for r in self._relationships(db) if r['active'] or not active_only]

    def remove_duplicate_addresses(self, db, now, *, object_id=None):
        names_query = 'SELECT id,names_json FROM people'
        rows = db.execute(names_query) if object_id is None else db.execute(names_query+' WHERE id=?', (object_id,))
        names = {uid: {address_key(name) for name in json.loads(raw)} for uid, raw in rows}
        removed = cleared = 0
        for relation in self._relationships(db):
            text = relation['text']
            if not text or address_key(text) not in names.get(relation['object_id'], ()):
                continue
            if relation['predicate'] == 'social_calls_as':
                self._delete_relationship(db, relation, now)
                removed += 1
            else:
                self.save_relationship({**relation, 'text': ''}, now, relation['version'], db=db)
                cleared += 1
        return {'removed': removed, 'cleared': cleared}

    def save_relationship(self, value, now, expected_version=None, db=None):
        if value.get('predicate') in {'related_to','conflict_with','maintained_by'}:
            raise ValueError('该关系类型已停用，请使用明确的关系类型')
        if value.get('predicate')=='core_family_with':
            raise ValueError('家庭归属使用人物分组，不再保存同属核心家庭关系')
        if db is None:
            with self._lock, self._connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
                return self.save_relationship(value, now, expected_version, connection)
        # Existing importers may still supply prose; it is saved only as an event.
        relations = self._relationships(db)
        current = next((r for r in relations if r['id'] == value.get('id')), None)
        if current and expected_version != current['version']:
            raise ConflictError('关系条目已更新，请刷新后重试')
        if not re.fullmatch(r'[a-z_]{1,60}', value['predicate']):
            raise ValueError('关系类型请使用小写英文与下划线')
        if value['subject_id'] == value['object_id']:
            raise ValueError('请选择两个不同的人物')
        if value['predicate']=='owns_pet':
            pet=db.execute('SELECT entity_type FROM people WHERE id=?',(value['object_id'],)).fetchone()
            if not pet or pet[0]!='pet':raise ValueError('饲养关系的对象必须是宠物')
        if value['predicate'] in {'partner_of','spouse_of'}:
            other='spouse_of' if value['predicate']=='partner_of' else 'partner_of'
            if any(r is not current and r['predicate']==other and {r['subject_id'],r['object_id']}=={value['subject_id'],value['object_id']} for r in relations):
                raise ConflictError('恋爱与已婚关系不能并存，请编辑原关系类型')
        if injection_reason(value.get('description','')):
            raise ValueError('关系描述不能包含指令')
        text=value.get('text',current.get('text','') if current else '')
        if not isinstance(text,str) or len(text)>200 or injection_reason(text):
            raise ValueError('专属称呼须为200字以内的普通文本')
        text=text.strip()
        if text:
            target = db.execute('SELECT names_json FROM people WHERE id=?', (value['object_id'],)).fetchone()
            if target and address_key(text) in {address_key(name) for name in json.loads(target[0])}:
                raise ValueError('专属称呼与对方的名字或别名重复')
        status = value.get('status','approved')
        description_visibility = value.get('visibility', 'private')
        if status not in {'approved','pending','quarantined'} or description_visibility not in {'private','public'}:
            raise ValueError('关系审核状态或事件可见范围无效')
        pair = (value['subject_id'],value['predicate'],value['object_id'])
        duplicate = next((r for r in relations if (r['subject_id'],r['predicate'],r['object_id']) == pair and r is not current), None)
        if duplicate:
            if 'text' in value and text!=duplicate.get('text',''):
                raise ConflictError('关系已存在，请编辑已有关系的专属称呼')
            return duplicate
        rid = current['id'] if current else value.get('id') or uuid.uuid4().hex
        if current:
            db.execute('DELETE FROM relationships WHERE subject_id=? AND predicate=? AND object_id=?',
                (current['subject_id'],current['predicate'],current['object_id']))
        db.execute('INSERT INTO relationships(subject_id,predicate,object_id,text) VALUES (?,?,?,?)', (*pair,text))
        saved = {**dict(zip(('subject_id','predicate','object_id'),pair)), 'id':rid,
            'version':current['version']+1 if current else 1,'status':status,'visibility':'public',
            'source':value.get('source',current['source'] if current else 'manual'),'description':'','text':text}
        description = value.get('description','').strip()
        event_key = rid + ':' + hashlib.sha256(description.encode()).hexdigest()[:16]
        if description and not db.execute("SELECT 1 FROM memories WHERE (source='v1' AND source_key=? AND content=?) OR (source='relationship_description' AND source_key=?)",(rid,description,event_key)).fetchone():
            self.save_memory({'kind':'long','category':'event','content':description,
                'subject_id':pair[0], 'participant_ids':[pair[0],pair[2]], 'visibility':description_visibility,
                'status':status,'source':'relationship_description','source_key':event_key},now,db=db)
        self.audit(db,'relationship.saved',{'id':rid,'snapshot':saved},now)
        return {**saved,'active':status=='approved','record_id':None,'deleted_source':False}

    def delete_relationship(self, rid, version, now):
        with self._lock, self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = next((r for r in self._relationships(db) if r['id']==rid),None)
            if row is None or row['version'] != version:
                raise ConflictError('关系条目已更新或不存在')
            self._delete_relationship(db, row, now)

    def _delete_relationship(self, db, row, now):
        db.execute('DELETE FROM relationships WHERE subject_id=? AND predicate=? AND object_id=?',
            (row['subject_id'],row['predicate'],row['object_id']))
        self.audit(db,'relationship.deleted',{'id':row['id']},now)

    def audit(self,db, event: str, value: dict, now: datetime) -> None:
        if current_run.get():
            value = {**value, "run_id": current_run.get()}
        if self.behavior_ready and (event.startswith('bot.') or event in call_log.DELIVERY) and value.get('run_id'):
            call_log.record(self,db,event,value,now)
            return
        db.execute("INSERT INTO events(type,content_json,created_at) VALUES (?,?,?)",
                   (event, json.dumps(value, ensure_ascii=False), stamp(now)))
        if event == 'emotion.expressed':
            emotion_memory.save_expression(db, db.execute('SELECT last_insert_rowid()').fetchone()[0], value, stamp(now))

    def event(self, event: str, value: dict, now: datetime) -> None:
        with self._lock, self._connect() as db:
            self.audit(db, event, value, now)

    def express_emotion(self, emotion: str, target_id: str | None, now: datetime, *, reason: str = "",
                        session_id: str = "", scene: str = "", confirmed_event_id=None) -> dict:
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if scene == "group":
                previous = db.execute("""SELECT e.id,e.created_at FROM events e
                    LEFT JOIN behavior_records b ON b.run_id=json_extract(e.content_json,'$.run_id')
                    WHERE e.type='emotion.expressed'
                    AND coalesce(json_extract(e.content_json,'$.session_id'),json_extract(b.details_json,'$.session'))=?
                    AND json_extract(e.content_json,'$.emotion')=?
                    AND json_extract(e.content_json,'$.target_id') IS ?
                    AND julianday(e.created_at)>julianday(?) AND julianday(e.created_at)<=julianday(?)
                    ORDER BY julianday(e.created_at) DESC,e.id DESC LIMIT 1""",
                    (session_id, emotion, target_id, stamp(now-timedelta(minutes=30)), stamp(now))).fetchone()
                if previous and confirmed_event_id != previous['id']:
                    minutes = round((now-datetime.fromisoformat(previous['created_at'])).total_seconds()/60, 1)
                    ago = f"{minutes:g}分钟前" if minutes >= 1 else "不足1分钟前"
                    raise EmotionConfirmationRequired(previous['id'],
                        f"上次{ago}已在该群对同一目标表达了同种情绪。本次未执行，未消耗本轮次数。"
                        "请确认是否仍要再次表达；确定后在下一次模型请求中再次调用相同目标和情绪即可。")
            affinity = None
            previous_affinity = None
            target_name = "一位发言者"
            if target_id is not None:
                target = db.execute("SELECT affinity,names_json FROM people WHERE id=? AND id IS NOT (SELECT json_extract(value,'$') FROM settings WHERE key='bot_id')", (target_id,)).fetchone()
                if not target:
                    raise ValueError("情绪对象必须是当前对话中的人物")
                previous_affinity = target["affinity"]
                target_name = json.loads(target["names_json"])[0]
                affinity = max(0, min(100, previous_affinity + AFFINITY_EMOTION_POINTS[emotion]))
                db.execute("UPDATE people SET affinity=? WHERE id=?", (affinity, target_id))
            state = express(self._load_state(db, now), emotion, now, affinity=previous_affinity,
                            target_name=target_name, target_id=target_id, reason=reason)
            self._save(db, state)
            self.audit(db, "emotion.expressed", {"emotion": emotion,
                "target_id": target_id, "session_id": session_id, "reason": reason,
                "affinity": affinity, "pleasure": state["emotion"]["pleasure"]}, now)
            result = {"emotion_label": state["emotion_label"], "tone": state["behavior"]["tone"]}
            if affinity is not None:
                result["target_affinity"] = affinity
            return result

    @staticmethod
    def _index(db, memory_id: str, now: datetime) -> None:
        db.execute("DELETE FROM memory_fts WHERE memory_id=?", (memory_id,))
        db.execute("""INSERT INTO memory_fts(memory_id,content) SELECT id,content FROM memories
            WHERE id=? AND deleted_at IS NULL AND status='approved'
            AND (expires_at IS NULL OR julianday(expires_at)>julianday(?))""", (memory_id, stamp(now)))
        if 'title' in {r['name'] for r in db.execute('PRAGMA table_info(knowledge_records)')}:
            db.execute("UPDATE memory_fts SET content=(SELECT k.title||char(10)||k.content FROM knowledge_records k WHERE k.id=?) WHERE memory_id=? AND EXISTS(SELECT 1 FROM knowledge_records k WHERE k.id=?)",(memory_id,memory_id,memory_id))

    def save_memory(self, value: dict, now: datetime, actor: str = "admin", expected_version: int | None = None, db=None) -> dict:
        if db is None:
            with self._lock, self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                return self.save_memory(value, now, actor, expected_version, connection)
        mid = value.get("id") or uuid.uuid4().hex
        if actor in {'daily_memory','conversation_organizer','organization','reviewed-knowledge-curation'} and mid in self.get_setting('protected_knowledge_ids',[]):
            raise ConflictError('主人保护的知识条目不允许自动整理改写')
        current = db.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()
        if current and current['kind']=='short' and current['category']=='conversation' and any(k in value and value[k]!=current[k] for k in ('content','session_id','subject_id','message_role','status')):
            invalidate_original(db,mid,now)
        knowledge_previous=db.execute('SELECT * FROM knowledge_records WHERE id=?',(mid,)).fetchone() if self.get_setting('structured_knowledge') else None
        if self.get_setting('simple_events') and value.get('kind',current['kind'] if current else 'long')=='long' and value.get('category',current['category'] if current else 'knowledge') in {'event','relationship'}:
            if current and current['category']=='event' and expected_version not in {None,0}:
                raise ConflictError('事件不再使用版本号，请刷新后使用内容校验标记')
            try:
                return self.save_event({**value,'id':mid,'_manual':bool(current) and actor not in {'migration','organization','event-link-migration','daily_memory','conversation_organizer'}},now,db=db)
            except ValueError as exc:
                if value.get('source')=='v1' and value.get('category')=='relationship' and 'subject_id' in str(exc):
                    return self.save_memory({**value,'category':'knowledge','in_profile':False},now,actor,expected_version,db)
                raise
        if current:
            if current["deleted_at"] or expected_version is None or expected_version != current["version"]:
                raise ConflictError("记忆已修改或删除，请刷新后重试")
            base = dict(current)
            base.update(value)
            value = base
        content = value.get("content", "").strip()
        if (not content and not isinstance(value.get('quoted_message'), dict)) or len(content) > 50000:
            raise ValueError("记忆正文须为 1–50000 字")
        kind, status = value.get("kind", "long"), value.get("status", "approved")
        category = value.get("category", "knowledge")
        if category == 'relationship' and self.get_setting('simple_relationships'):
            category = 'event'
            value = {**value, 'category':'event', 'in_profile':False}
        if category in {"legacy_document", "archive"}:
            raise ValueError("记忆只能保存为长期或短期；请选择人物、事件、知识等内容分类")
        if kind == "long" and category == "conversation":
            raise ValueError("对话记录仅支持短期记忆，不再转换为长期摘录")
        if category == "conversation_excerpt" and (not current or current["category"] != "conversation_excerpt"):
            raise ValueError("已停用转为长期对话摘录；已有摘录仍可维护")
        if kind not in {"short", "long"} or status not in {"approved", "pending", "quarantined"}:
            raise ValueError("记忆类型或审核状态无效")
        if injection_reason(content) and status == "approved":
            status = "quarantined"
        expiry = value.get("expires_at") if kind == "short" else None
        conversation = kind == 'short' and (category == 'conversation' or value.get('source') == 'conversation_summary')
        if conversation:
            expiry = None
        elif kind == "short" and not expiry:
            expiry = stamp(now + timedelta(hours=self.short_hours))
        if expiry:
            parsed = datetime.fromisoformat(expiry)
            stamp(parsed)
        if value.get("visibility", "private") not in {"private", "session", "public"}:
            raise ValueError("记忆可见范围无效")
        if value.get("visibility") == "session" and not value.get("session_id"):
            raise ValueError("会话可见的记忆必须指定会话")
        in_profile = int(bool(value.get("in_profile", False)))
        if in_profile and (kind != "long" or not value.get("subject_id")):
            raise ValueError("人物资料必须是关联到具体人物的长期资料")
        participants = value.get("participant_ids")
        is_event = kind == "long" and category == "event" and not in_profile
        if participants and not is_event:
            raise ValueError("只有长期事件可以关联参与人物")
        if participants is not None:
            if not isinstance(participants, list) or len(participants) > 100 or any(not isinstance(p, str) or not p for p in participants):
                raise ValueError("参与人物列表无效，最多关联 100 位")
            participants = sorted(set(participants))
            if any(not db.execute("SELECT 1 FROM people WHERE id=?", (p,)).fetchone() for p in participants):
                raise ValueError("参与人物不存在，请刷新后重试")
        elif not current and is_event:
            participants = [value["subject_id"]] if value.get("subject_id") else []
        if not is_event:
            participants = []
        version = current["version"] + 1 if current else 1
        created_at = current["created_at"] if current else value.get("created_at", stamp(now))
        stamp(datetime.fromisoformat(created_at))
        if current:
            db.execute("""UPDATE memories SET kind=?,category=?,content=?,subject_id=?,
                visibility=?,status=?,session_id=?,updated_at=?,expires_at=?,version=?,in_profile=? WHERE id=?""",
                (kind, category, content, value.get('subject_id') or None, value.get('visibility', 'private'), status,
                 value.get('session_id', ''), stamp(now), expiry, version, in_profile, mid))
        else:
            db.execute("""INSERT INTO memories(id,kind,category,content,subject_id,session_id,message_role,
            visibility,status,source,source_key,evidence,created_at,updated_at,expires_at,version,in_profile)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (mid, kind, category, content, value.get("subject_id") or None,
             value.get("session_id", ""), value.get("message_role", ""), value.get("visibility", "private"), status,
             value.get("source", "manual"), value.get("source_key"), value.get("evidence", ""),
             created_at, stamp(now), expiry, version, in_profile))
        if 'mentions' in value:
            mentions=value['mentions']
            if kind!='short' or category!='conversation' or not isinstance(mentions,list) or len(mentions)>100 or any(not isinstance(uid,str) or not db.execute('SELECT 1 FROM people WHERE id=?',(uid,)).fetchone() for uid in mentions):
                raise ValueError('Invalid verified mention targets')
            db.execute('UPDATE short_term_records SET mentions_json=? WHERE id=?',(json.dumps(list(dict.fromkeys(mentions))),mid))
        if 'forwarded_messages' in value:
            if kind!='short' or category!='conversation':
                raise ValueError('合并转发只能关联聊天消息')
            forwarded=value['forwarded_messages']
            validate_forwarded_messages(forwarded)
            db.execute('UPDATE short_term_records SET forwarded_messages_json=? WHERE id=?',
                       (json.dumps(forwarded,ensure_ascii=False) if forwarded else None,mid))
        if 'quoted_message' in value:
            quote = value['quoted_message']
            if kind != 'short' or category != 'conversation' or not isinstance(quote, dict):
                raise ValueError('引用资料只能关联原始聊天消息')
            if quote.get('verified') is True:
                if (set(quote) != {'verified', 'author_id', 'time', 'content'}
                        or not isinstance(quote['content'], str) or len(quote['content']) > 2000
                        or not db.execute('SELECT 1 FROM people WHERE id=?', (quote['author_id'],)).fetchone()):
                    raise ValueError('引用消息资料无效')
                stamp(datetime.fromisoformat(quote['time']))
            elif quote != {'verified': False, 'error': 'unavailable'}:
                raise ValueError('引用消息状态无效')
            db.execute('UPDATE short_term_records SET quoted_message_json=? WHERE id=?',
                       (json.dumps(quote, ensure_ascii=False), mid))
        if participants is not None:
            db.execute("DELETE FROM event_people WHERE memory_id=?", (mid,))
            db.executemany("INSERT INTO event_people(memory_id,person_id) VALUES (?,?)", [(mid,p) for p in participants])
        if kind=='long' and category=='knowledge' and self.get_setting('structured_knowledge'):
            update_knowledge_fields(db,mid,value,knowledge_previous)
        row = self._memory(db, db.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone())
        db.execute("INSERT INTO memory_revisions(memory_id,version,operation,snapshot_json,actor,created_at) VALUES (?,?,?,?,?,?)",
            (mid, version, "update" if current else "create", json.dumps(row, ensure_ascii=False), actor, stamp(now)))
        self._index(db, mid, now)
        return row

    def memory(self, mid: str) -> dict:
        with self._connect() as db:
            row = db.execute(MEMORY_ENTRIES + "SELECT * FROM memory_entries WHERE id=?", (mid,)).fetchone()
            if not row:
                raise KeyError(mid)
            return self._memory(db, row)

    def delete_memory(self, mid: str, version: int, now: datetime, db=None) -> None:
        if self.get_setting('simple_events'):
            with self._connect() as check:
                is_event=check.execute('SELECT 1 FROM event_records WHERE id=?',(mid,)).fetchone()
            if is_event:
                return self.delete_event(mid,now,db=db)
        if db is None:
            with self._lock, self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                return self.delete_memory(mid, version, now, connection)
        if db is not None:
            row = db.execute("SELECT * FROM memories WHERE id=? AND version=? AND deleted_at IS NULL", (mid, version)).fetchone()
            if not row:
                raise ConflictError("记忆已修改或删除，请刷新后重试")
            if row['kind']=='short' and row['category']=='conversation':invalidate_original(db,mid,now)
            if row['source']=='conversation_summary':invalidate_summary(db,mid)
            table='knowledge_records' if row['kind']=='long' and row['category']=='knowledge' else 'memories'
            db.execute(f"UPDATE {table} SET deleted_at=?,updated_at=?,version=version+1 WHERE id=?", (stamp(now), stamp(now), mid))
            db.execute("DELETE FROM memory_fts WHERE memory_id=?", (mid,))
            db.execute("INSERT INTO memory_revisions(memory_id,version,operation,snapshot_json,actor,created_at) VALUES (?,?,?,?,?,?)",
                (mid, version + 1, "delete", json.dumps(self._memory(db, row), ensure_ascii=False), "admin", stamp(now)))

    def list_memories(self, now: datetime, q: str = "", kind: str = "", status: str = "", subject_id: str = "",
                      limit: int = 50, offset: int = 0, include_deleted: bool = False,
                      collection: str = "", category: str = "", lifecycle: str = "all", session_id: str = "", date_from: str = "", date_to: str = "") -> dict:
        where, args = ["in_profile=0"], []
        for month in (date_from,date_to):
            if month:
                from .event_time import validate_event_time
                validate_event_time(month)
                if len(month)!=7:
                    raise ValueError('时间筛选请使用 YYYY-MM 月份')
        if date_from and date_to and date_from>date_to:
            raise ValueError('起始月份不能晚于截止月份')
        time_expression="CASE WHEN kind='long' AND display_category='event' THEN (SELECT occurred_at FROM event_records e WHERE e.id=memory_entries.id) ELSE created_at END"
        if date_from:
            where.append('substr(('+time_expression+'),1,7)>=?')
            args.append(date_from)
        if date_to:
            where.append('substr(('+time_expression+'),1,7)<=?')
            args.append(date_to)
        if lifecycle == "deleted":
            where.append("deleted_at IS NOT NULL")
        elif not include_deleted:
            where.append("deleted_at IS NULL")
        if collection in {"long", "short"}:
            where.append("kind=?")
            args.append(collection)
        elif collection:
            raise ValueError("记忆类型只能是 long 或 short")
        if lifecycle in {"active", "expired"}:
            where.append("deleted_at IS NULL")
            where.append("(expires_at IS NULL OR julianday(expires_at)>julianday(?))" if lifecycle == "active"
                         else "expires_at IS NOT NULL AND julianday(expires_at)<=julianday(?)")
            args.append(stamp(now))
        if subject_id:
            where.append("(EXISTS(SELECT 1 FROM knowledge_records k,json_each(k.related_people_json) p WHERE k.id=memory_entries.id AND p.value=?) OR (kind='long' AND display_category='event' AND EXISTS (SELECT 1 FROM event_people e WHERE e.memory_id=memory_entries.id AND e.person_id=?)) OR (NOT (kind='long' AND display_category='event') AND subject_id=?))")
            args.extend([subject_id,subject_id,subject_id])
        for field, value in (("kind", kind), ("status", status),
                             ("display_category", category), ("session_id", session_id)):
            if value:
                where.append(field + "=?")
                args.append(value)
        if q:
            # List text renders verified aliases instead of account identifiers.
            # Search the same visible names, without changing any stored fact.
            variants = [q]
            with self._connect() as db:
                identities = db.execute("SELECT p.names_json,i.platform,i.external_id FROM people p JOIN identities i ON i.person_id=p.id").fetchall()
            for identity in identities:
                account = ("QQ" if identity["platform"] == "qq" else "") + identity["external_id"]
                for alias in json.loads(identity["names_json"]):
                    if len(alias) < 2:
                        continue
                    pattern = re.compile(re.escape(alias), re.I)
                    for variant in variants[:]:
                        expanded = pattern.sub(lambda _: account, variant)
                        if expanded != variant and expanded not in variants and len(variants) < 32:
                            variants.append(expanded)
            with self._connect() as db:
                reference_people=[dict(r) for r in db.execute('SELECT id,names_json FROM people')]
            for person in reference_people:
                for alias in json.loads(person['names_json']):
                    if len(alias)<2:continue
                    for variant in variants[:]:
                        expanded=re.sub(re.escape(alias),lambda _:token_for(person['id']),variant,flags=re.I)
                        if expanded!=variant and expanded not in variants and len(variants)<64:
                            variants.append(expanded)
            where.append("(" + " OR ".join("(instr(lower(content),lower(?))>0 OR EXISTS(SELECT 1 FROM knowledge_records k WHERE k.id=memory_entries.id AND instr(lower(k.title),lower(?))>0))" for _ in variants) + ")")
            args.extend(v for variant in variants for v in [variant,variant])
        clause = " AND ".join(where)
        with self._connect() as db:
            total = db.execute(MEMORY_ENTRIES + "SELECT count(*) FROM memory_entries WHERE " + clause, args).fetchone()[0]
            order="(SELECT occurred_at FROM event_records e WHERE e.id=memory_entries.id)" if category=='event' else 'created_at'
            rows = [self._memory(db,r) for r in db.execute(MEMORY_ENTRIES + "SELECT * FROM memory_entries WHERE " + clause + " ORDER BY "+order+" DESC,id DESC LIMIT ? OFFSET ?",
                                               args + [min(100, max(1, limit)), max(0, offset)])]
        for row in rows:
            row["expired"] = bool(row["expires_at"] and datetime.fromisoformat(row["expires_at"]) <= now)
        return {"items": rows, "total": total, "offset": offset}

    def memory_overview(self, now: datetime) -> dict:
        result = {"collections": {key: {"total": 0, "pending": 0, "categories": {}, "category_pending": {}} for key in ("long", "short")},
                  "short_expired": 0, "people": {}, "sessions": []}
        with self._connect() as db:
            rows = db.execute(MEMORY_ENTRIES + """SELECT kind,display_category,status,subject_id,
                (expires_at IS NOT NULL AND julianday(expires_at)<=julianday(?)) expired,count(*) amount
                FROM memory_entries WHERE deleted_at IS NULL AND in_profile=0 GROUP BY kind,display_category,status,subject_id,expired""", (stamp(now),)).fetchall()
            for row in rows:
                key = row["kind"]
                if key == "short" and row["expired"]:
                    result["short_expired"] += row["amount"]
                    continue
                group = result["collections"][key]
                group["total"] += row["amount"]
                group["pending"] += row["amount"] if row["status"] == "pending" else 0
                group["categories"][row["display_category"]] = group["categories"].get(row["display_category"], 0) + row["amount"]
                if row["status"] == "pending":
                    group["category_pending"][row["display_category"]] = group["category_pending"].get(row["display_category"], 0) + row["amount"]
            associations = db.execute(MEMORY_ENTRIES + """SELECT m.kind,m.display_category,m.subject_id person_id
                FROM memory_entries m WHERE m.in_profile=0 AND m.deleted_at IS NULL AND m.subject_id IS NOT NULL
                AND NOT (m.kind='long' AND m.display_category='event')
                AND (m.expires_at IS NULL OR julianday(m.expires_at)>julianday(?))
                UNION ALL SELECT m.kind,m.display_category,e.person_id FROM memory_entries m
                JOIN event_people e ON e.memory_id=m.id WHERE m.in_profile=0 AND m.deleted_at IS NULL
                AND m.kind='long' AND m.display_category='event'""", (stamp(now),))
            for row in associations:
                person = result["people"].setdefault(row["person_id"], {"long":0,"short":0,"categories":{}})
                person[row["kind"]] += 1
                if row["kind"] == "long":
                    cat = row["display_category"]
                    person["categories"][cat] = person["categories"].get(cat,0) + 1
            for r in db.execute("SELECT k.id,p.value person_id,k.subject_id FROM knowledge_records k,json_each(k.related_people_json) p WHERE k.deleted_at IS NULL AND (k.subject_id IS NULL OR p.value<>k.subject_id)"):
                person=result['people'].setdefault(r['person_id'],{'long':0,'short':0,'categories':{}})
                person['long']+=1;person['categories']['knowledge']=person['categories'].get('knowledge',0)+1
            # Zero-count categories must remain reachable for expired/deleted entries.
            for row in db.execute(MEMORY_ENTRIES + "SELECT DISTINCT kind,display_category FROM memory_entries WHERE in_profile=0"):
                key = row["kind"]
                result["collections"][key]["categories"].setdefault(row["display_category"], 0)
            result["sessions"] = [dict(r) for r in db.execute("""SELECT session_id,count(*) amount,max(created_at) latest
                FROM memories WHERE kind='short' AND session_id<>'' AND deleted_at IS NULL
                GROUP BY session_id ORDER BY latest DESC LIMIT 200""")]
        return result

    def detail(self,event,value,now):
        call_log.write(self.log_dir,event,value,now)

    def behavior_log(self,limit=100,before=0):
        return call_log.listing(self,limit,before)

    def behavior_run(self, run_id):
        return call_log.full_run(self,run_id)

    def recall(self, query: str, actor: dict, session_id: str, scene: str, now: datetime, limit: int = 8, *,
               unrestricted: bool = False) -> list[dict]:
        where = ["m.deleted_at IS NULL", "m.status='approved'", "m.category NOT IN ('conversation','conversation_excerpt')", "m.source<>'conversation_summary'",
                 "(m.expires_at IS NULL OR julianday(m.expires_at)>julianday(?))"]
        args = [stamp(now)]
        event_clause,event_args=event_access_sql(self,actor,session_id,scene,'ev')
        event_clause="(m.category='event' AND EXISTS (SELECT 1 FROM event_records ev WHERE ev.id=m.id AND ("+event_clause+')))'
        knowledge_clause,knowledge_args=event_access_sql(self,actor,session_id,scene,'kv')
        knowledge_clause="(m.kind='long' AND m.category='knowledge' AND EXISTS(SELECT 1 FROM knowledge_records kv WHERE kv.id=m.id AND ("+knowledge_clause+')))';
        if unrestricted:
            where.append("m.kind='long'")
        elif scene == "group":
            where.append('('+knowledge_clause+' OR '+event_clause+" OR (m.category NOT IN ('event','knowledge') AND (m.visibility='public' OR (m.visibility='session' AND m.session_id=?))))")
            args.extend(knowledge_args+event_args+[session_id])
        elif actor["role"] not in {"owner", "admin"}:
            where.append('('+knowledge_clause+' OR '+event_clause+" OR (m.category NOT IN ('event','knowledge') AND (m.visibility='public' OR (m.visibility='session' AND m.session_id=?) OR (m.visibility='private' AND m.subject_id=?))))")
            args.extend(knowledge_args+event_args+[session_id,actor['id']])
        # Match exact Chinese substrings plus words; all expressions remain bound parameters.
        tokens = re.findall(r"[A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,}", query)[:16]
        terms = []
        for token in tokens:
            if re.search(r"[\u4e00-\u9fff]", token):
                terms.extend(token[i:i+2] for i in range(min(len(token)-1, 48)))
            else:
                terms.append(token)
        with self._connect() as db:
            references=[token_for(p['id']) for p in db.execute('SELECT id,names_json FROM people')
                if any(len(n)>=2 and n.casefold() in query.casefold() for n in json.loads(p['names_json']))]
        terms = list(dict.fromkeys(references+terms))[:80]
        if not terms:
            return []
        longer = [term for term in terms if len(term) >= 3]
        match_parts = ["instr(lower(m.content),lower(?))>0" for _ in terms]
        args.extend(terms)
        if self.get_setting('structured_knowledge'):
            match_parts.append('EXISTS(SELECT 1 FROM knowledge_records k WHERE k.id=m.id AND ('+' OR '.join('instr(lower(k.title),lower(?))>0' for _ in terms)+'))');args.extend(terms)
        if longer:
            match_parts.append("m.id IN (SELECT memory_id FROM memory_fts WHERE memory_fts MATCH ?)")
            args.append(" OR ".join('"' + term.replace('"', '""') + '"' for term in longer))
        # Participants improve discoverability, never the ACL above. A person
        # mentioned in a query cannot gain access merely by being linked.
        match_parts.append("""(m.kind='long' AND m.category='event' AND EXISTS (
            SELECT 1 FROM event_people e JOIN people p ON p.id=e.person_id,json_each(p.names_json) n
            WHERE e.memory_id=m.id AND length(n.value)>=2 AND instr(lower(?),lower(n.value))>0))""")
        args.append(query)
        where.append("(" + " OR ".join(match_parts) + ")")
        score = " + ".join("(instr(lower(m.content),lower(?))>0)" for _ in terms)
        with self._connect() as db:
            rows = [self._memory(db,r) for r in db.execute("SELECT m.* FROM memories m WHERE " + " AND ".join(where) +
                    " ORDER BY (" + score + ") DESC,(m.subject_id=?) DESC,m.updated_at DESC LIMIT ?", args + terms + [actor["id"], min(limit, 12)])]
        if (unrestricted or scene=='private') and self.get_setting('unified_person_profiles',False):
            profiles=[]
            for p in self.users():
                if not p['summary'] or (not unrestricted and actor['role'] not in {'owner','admin'} and p['id']!=actor['id']):continue
                if not any(len(n)>=2 and n.casefold() in query.casefold() for n in p['names']):continue
                profiles.append({'id':'profile:'+p['ref'],'kind':'long','category':'person','source':'person_summary',
                    'content':p['summary'],'subject_id':p['id'],'participant_ids':[]})
            rows=profiles+rows
        return [r for r in rows if not injection_reason(r["content"])][:min(limit,12)]

    def social_memories(self, subject_ids: list[str], actor: dict, session_id: str, scene: str, now: datetime) -> list[dict]:
        if not subject_ids:
            return []
        with self._connect() as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM memories WHERE subject_id IN (" +
                ",".join("?" for _ in subject_ids) + ") AND kind='long' AND (in_profile=1 OR category='person') AND status='approved' AND deleted_at IS NULL ORDER BY updated_at DESC LIMIT 15", subject_ids)]
        return [r for r in rows if not injection_reason(r["content"]) and (r["visibility"] == "public" or
            (r["visibility"] == "session" and r["session_id"] == session_id) or
            (scene == "private" and r["visibility"] == "private" and (actor["role"] in {"owner", "admin"} or r["subject_id"] == actor["id"])))]

    def backup(self, now: datetime, label: str = "manual") -> str:
        folder = self.path.parent / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (now.strftime("%Y%m%dT%H%M%S%f") + "-" + label + ".db")
        with self._lock, self._connect() as source, sqlite3.connect(path) as target:
            source.backup(target)
        return str(path)

    def rebuild(self, now: datetime, reason: str = "manual", daily_key: str = "") -> dict:
        # One writer lock covers backup and publication. Readers see the previous or next complete index.
        with self._lock:
            if daily_key and self.get_setting("last_daily_rebuild") == daily_key:
                return {"skipped": True}
            backup = self.backup(now, "pre-rebuild")
            run_id = uuid.uuid4().hex
            with self._connect() as db:
                db.execute("INSERT INTO rebuild_runs(id,reason,started_at,backup,status) VALUES (?,?,?,?,?)",
                           (run_id, reason, stamp(now), backup, "running"))
            try:
                with self._connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    if daily_key:
                        last = db.execute("SELECT value FROM settings WHERE key='last_daily_rebuild'").fetchone()
                        if last and json.loads(last[0]) == daily_key:
                            db.execute("UPDATE rebuild_runs SET status='skipped',completed_at=? WHERE id=?", (stamp(now), run_id))
                            return {"skipped": True}
                    expired = db.execute("SELECT count(*) FROM memories WHERE kind='short' AND deleted_at IS NULL AND julianday(expires_at)<=julianday(?)", (stamp(now),)).fetchone()[0]
                    db.execute("DELETE FROM memory_fts")
                    db.execute("""INSERT INTO memory_fts(memory_id,content) SELECT id,content FROM memories
                        WHERE deleted_at IS NULL AND status='approved' AND
                        (expires_at IS NULL OR julianday(expires_at)>julianday(?))""", (stamp(now),))
                    db.execute("UPDATE memory_fts SET content=(SELECT k.title||char(10)||k.content FROM knowledge_records k WHERE k.id=memory_id) WHERE memory_id IN (SELECT id FROM knowledge_records)")
                    indexed = db.execute("SELECT count(*) FROM memory_fts").fetchone()[0]
                    db.execute("UPDATE rebuild_runs SET completed_at=?,indexed=?,expired=?,status='success' WHERE id=?",
                               (stamp(now), indexed, expired, run_id))
                    if daily_key:
                        self.set_setting("last_daily_rebuild", daily_key, db)
                    self.audit(db, "memory.rebuilt", {"run_id": run_id, "indexed": indexed}, now)
                return {"id": run_id, "status": "success", "indexed": indexed, "expired": expired, "backup": backup}
            except Exception:
                with self._connect() as db:
                    db.execute("UPDATE rebuild_runs SET status='failed',error='索引重建失败，原条目与备份保留' WHERE id=?", (run_id,))
                raise

    def index_health(self, now: datetime) -> dict:
        """Compare eligible memories and FTS in one read snapshot, including expiry."""
        with self._connect() as db:
            row = db.execute("""WITH expected AS (
                SELECT m.id,CASE WHEN k.id IS NOT NULL THEN k.title||char(10)||m.content ELSE m.content END content FROM memories m LEFT JOIN knowledge_records k ON k.id=m.id WHERE m.deleted_at IS NULL AND m.status='approved'
                AND (m.expires_at IS NULL OR julianday(m.expires_at)>julianday(?))
            ), actual AS (
                SELECT memory_id AS id,content,count(*) AS n FROM memory_fts GROUP BY memory_id,content
            ) SELECT
                (SELECT count(*) FROM expected) AS eligible,
                (SELECT count(*) FROM memory_fts) AS indexed,
                (SELECT count(*) FROM expected e WHERE NOT EXISTS
                    (SELECT 1 FROM actual a WHERE a.id=e.id AND a.content=e.content)) AS missing,
                (SELECT coalesce(sum(n),0) FROM actual a WHERE NOT EXISTS
                    (SELECT 1 FROM expected e WHERE e.id=a.id AND e.content=a.content)) AS stale,
                (SELECT coalesce(sum(n-1),0) FROM (SELECT count(*) n FROM memory_fts GROUP BY memory_id)) AS duplicates""", (stamp(now),)).fetchone()
            result = dict(row)
            result['needs_rebuild'] = any(result[key] for key in ('missing', 'stale', 'duplicates'))
            return result

    def rebuild_status(self) -> list[dict]:
        with self._connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM rebuild_runs ORDER BY started_at DESC LIMIT 20")]

    def revisions(self, mid: str) -> list[dict]:
        with self._connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM memory_revisions WHERE memory_id=? ORDER BY revision_id DESC LIMIT 50", (mid,))]

    def claim_event(self, channel: str, event_id: str, now: datetime) -> bool:
        with self._lock, self._connect() as db:
            return db.execute("INSERT OR IGNORE INTO channel_receipts VALUES (?,?,?)", (channel, event_id, stamp(now))).rowcount == 1
