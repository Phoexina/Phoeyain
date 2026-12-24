"""Physical storage by UI domain, with a writable union for shared memory APIs."""
from __future__ import annotations

import re


LEGACY_PARTITIONS = {
    'short_term_records': "kind='short'",
    'relationship_records': "kind='long' AND category='relationship'",
    'person_records': "kind='long' AND category<>'relationship' AND (in_profile=1 OR category IN ('person','creature'))",
    'event_records': "kind='long' AND in_profile=0 AND category='event'",
    'knowledge_records': "kind='long' AND in_profile=0 AND category NOT IN ('person','creature','event','relationship')",
}


PARTITIONS = {k:v for k,v in LEGACY_PARTITIONS.items() if k != 'relationship_records'}

def initialize_memory_storage(repo):
    with repo._lock, repo._connect() as db:
        old = db.execute("SELECT type,sql FROM sqlite_master WHERE name='memories'").fetchone()
        if old['type'] == 'view':
            return
        if db.execute('SELECT 1 FROM memories LIMIT 1').fetchone():
            raise ValueError('此数据库使用早期 v2 记忆结构，请使用当前 v2 数据库。')
        # Foreign keys are checked before committing; no intermediate schema is published.
        db.execute('PRAGMA foreign_keys=OFF')
        db.execute('BEGIN IMMEDIATE')
        try:
            db.execute('''CREATE TABLE memory_ids (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
                source TEXT NOT NULL, source_key TEXT, UNIQUE(source,source_key))''')
            for table, condition in LEGACY_PARTITIONS.items():
                definition = re.sub(r'CREATE TABLE\s+(?:IF NOT EXISTS\s+)?["`\[]?memories["`\]]?', 'CREATE TABLE ' + table, old['sql'], count=1, flags=re.I)
                definition = definition.rstrip().removesuffix(')') + ', FOREIGN KEY(id) REFERENCES memory_ids(id) ON DELETE CASCADE, CHECK (' + condition + '))'
                db.execute(definition)
                db.execute(f'CREATE INDEX {table}_session ON {table}(session_id,created_at)')
                db.execute(f'CREATE INDEX {table}_filter ON {table}(kind,status,deleted_at,expires_at)')
            # Point event links to the stable ID registry.
            db.execute('ALTER TABLE event_people RENAME TO old_event_people')
            db.execute('''CREATE TABLE event_people (
                memory_id TEXT NOT NULL REFERENCES memory_ids(id) ON DELETE CASCADE,
                person_id TEXT NOT NULL REFERENCES people(id), PRIMARY KEY(memory_id,person_id))''')
            db.execute('DROP TABLE old_event_people')
            db.execute('CREATE INDEX event_people_person ON event_people(person_id,memory_id)')
            db.execute('DROP TABLE memories')
            install_memory_view(db)
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('记忆拆表外键校验失败')
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.execute('PRAGMA foreign_keys=ON')


def install_memory_view(db, partitions=LEGACY_PARTITIONS, simple_events=False):
    columns = [r['name'] for r in db.execute('PRAGMA table_info(short_term_records)') if r['name'] not in {'short_checkpoint','long_checkpoint','quoted_message_json','mentions_json','forwarded_messages_json'}]
    has_summaries=bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='conversation_summaries'").fetchone())
    if has_summaries:
        partitions={**partitions,'short_term_records':"kind='short' AND source<>'conversation_summary'",'conversation_summaries':"kind='short' AND source='conversation_summary'"}
    names = ','.join(columns)
    new_values = ','.join('NEW.' + c for c in columns)
    structured_knowledge='title' in {r['name'] for r in db.execute('PRAGMA table_info(knowledge_records)')}
    preserved=({'knowledge_records'} if structured_knowledge else set())|({'short_term_records','conversation_summaries'} if has_summaries else set())
    event_projection = """SELECT k.sequence AS rowid,t.id,'long' AS kind,'event' AS category,t.content,
        json_extract(t.subject_id,'$[0]') AS subject_id,t.session_id,'' AS message_role,t.visibility,
        'approved' AS status,k.source,k.source_key,'' AS evidence,
        '1970-01-01T00:00:00+00:00' AS created_at,'1970-01-01T00:00:00+00:00' AS updated_at,
        NULL AS expires_at,NULL AS deleted_at,0 AS version,0 AS in_profile
        FROM event_records t JOIN memory_ids k ON k.id=t.id"""
    union = ' UNION ALL '.join(event_projection if simple_events and t=='event_records' else 'SELECT k.sequence AS rowid,'+','.join('t.'+c for c in columns)+f' FROM {t} t JOIN memory_ids k ON k.id=t.id' for t in partitions)
    db.execute('CREATE VIEW memories AS ' + union)
    route = ''
    for table, condition in partitions.items():
        predicate = re.sub(r'\b(kind|category|in_profile|source)\b', r'NEW.\1', condition)
        if simple_events and table=='event_records':
            route += """INSERT INTO event_records(id,content,subject_id,visibility,session_id)
                SELECT NEW.id,NEW.content,COALESCE((SELECT subject_id FROM event_records WHERE id=NEW.id),json_array(NEW.subject_id)),NEW.visibility,NEW.session_id
                WHERE NEW.kind='long' AND NEW.category='event' AND COALESCE(NEW.in_profile,0)=0
                ON CONFLICT(id) DO UPDATE SET content=excluded.content,visibility=excluded.visibility,session_id=excluded.session_id;"""
            continue
        suffix=(' ON CONFLICT(id) DO UPDATE SET '+','.join(c+'=excluded.'+c for c in columns if c!='id')) if table in preserved else ''
        route += f'INSERT INTO {table}({names}) SELECT {new_values} WHERE {predicate}{suffix};'
    # Explicit defaults are needed because view columns do not inherit table defaults.
    values = ','.join(('COALESCE(NEW.' + c + ',' + default + ')' if default is not None else 'NEW.' + c)
        for c, default in [(r['name'], r['dflt_value']) for r in db.execute('PRAGMA table_info(short_term_records)') if r['name'] in columns])
    insert_route = ''
    for table, condition in partitions.items():
        if simple_events and table=='event_records':
            insert_route += route[route.index('INSERT INTO event_records'):route.index(';',route.index('INSERT INTO event_records'))+1]
            continue
        predicate = re.sub(r'\b(kind|category|in_profile|source)\b', lambda m: 'COALESCE(NEW.in_profile,0)' if m[0] == 'in_profile' else 'NEW.' + m[0], condition)
        insert_route += f'INSERT INTO {table}({names}) SELECT {values} WHERE {predicate};'
    routed = "SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM memories WHERE id=NEW.id) THEN RAISE(ABORT,'invalid memory partition') END;"
    db.execute('''CREATE TRIGGER memories_insert INSTEAD OF INSERT ON memories BEGIN
        INSERT INTO memory_ids(id,source,source_key) VALUES (NEW.id,NEW.source,NEW.source_key);''' + insert_route + routed + ' END')
    deletes = ''.join(f'DELETE FROM {t} WHERE id=OLD.id;' for t in partitions)
    update_deletes = ''.join(f'DELETE FROM {t} WHERE id=OLD.id;' for t in partitions if not (simple_events and t=='event_records') and t not in preserved)
    for table in preserved:
        condition=re.sub(r'\b(kind|category|in_profile|source)\b',r'NEW.\1',partitions[table])
        update_deletes+=f'DELETE FROM {table} WHERE id=OLD.id AND NOT ('+condition+');'
    if simple_events:
        update_deletes += "DELETE FROM event_records WHERE id=OLD.id AND NOT (NEW.kind='long' AND NEW.category='event' AND NEW.in_profile=0);"
    db.execute('''CREATE TRIGGER memories_update INSTEAD OF UPDATE ON memories BEGIN
        SELECT CASE WHEN NEW.id<>OLD.id THEN RAISE(ABORT,'memory id is immutable') END;
        UPDATE memory_ids SET source=NEW.source,source_key=NEW.source_key WHERE id=OLD.id;''' + update_deletes + route + routed + ' END')
    db.execute('CREATE TRIGGER memories_delete INSTEAD OF DELETE ON memories BEGIN ' + deletes + 'DELETE FROM memory_ids WHERE id=OLD.id; END')
