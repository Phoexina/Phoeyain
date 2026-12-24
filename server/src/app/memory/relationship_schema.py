"""Relationships contain only a directed pair and its type; prose is an event."""
import json
from datetime import datetime, timezone
from unicodedata import normalize

from app.memory.memory_schema import PARTITIONS, install_memory_view


def address_key(text):
    return normalize('NFKC', text).strip().casefold()


def migrate_relationship_text(repo):
    with repo._lock,repo._connect() as db:
        columns={r['name'] for r in db.execute('PRAGMA table_info(relationships)')}
        if 'id' in columns or 'text' in columns:return
        if db.execute('SELECT 1 FROM relationships LIMIT 1').fetchone():
            repo.backup(datetime.now(timezone.utc),'before-relationship-text')
        db.execute("ALTER TABLE relationships ADD COLUMN text TEXT NOT NULL DEFAULT '' CHECK(length(text)<=200)")


def migrate_relationships(repo):
    with repo._lock, repo._connect() as db:
        columns = {r['name'] for r in db.execute('PRAGMA table_info(relationships)')}
        if 'id' not in columns:
            return
        if db.execute("SELECT type FROM sqlite_master WHERE name='memories'").fetchone()[0] != 'view':
            return
        if db.execute('SELECT 1 FROM relationships LIMIT 1').fetchone() or db.execute('SELECT 1 FROM relationship_records LIMIT 1').fetchone():
            repo.backup(datetime.now(timezone.utc), 'before-simple-relationships')
        db.execute('BEGIN IMMEDIATE')
        now = datetime.now(timezone.utc)
        try:
            relations = [dict(r) for r in db.execute('SELECT * FROM relationships')]
            by_key = {r['id']: r for r in relations}
            for row in [dict(r) for r in db.execute("SELECT * FROM memories WHERE category='relationship'")]:
                relation = by_key.get(row['source_key'])
                participants = [row['subject_id']] if row['subject_id'] else []
                if relation:
                    participants = [relation['subject_id'], relation['object_id']]
                else:
                    raw = db.execute('SELECT original_json FROM imported_records WHERE source_key=?', (row['source_key'],)).fetchone()
                    if raw:
                        edge = json.loads(raw[0])
                        for endpoint in (edge.get('source'), edge.get('target')):
                            for person in db.execute('SELECT id,names_json FROM people'):
                                identities = [i[0] for i in db.execute('SELECT external_id FROM identities WHERE person_id=?', (person['id'],))]
                                if endpoint and (endpoint in json.loads(person['names_json']) or endpoint.removeprefix('QQ') in identities):
                                    participants.append(person['id'])
                if row['deleted_at']:
                    # Preserve tombstones and their existing revisions without resurrecting content.
                    db.execute("UPDATE memories SET category='event',in_profile=0 WHERE id=?", (row['id'],))
                    db.executemany('INSERT OR IGNORE INTO event_people VALUES (?,?)', [(row['id'], p) for p in set(participants)])
                else:
                    repo.save_memory({'id': row['id'], 'category': 'event', 'in_profile': False,
                        'participant_ids': sorted(set(participants))}, now, actor='relationship-migration', expected_version=row['version'], db=db)
            for relation in relations:
                description = relation.get('description', '').strip()
                existing = db.execute("SELECT id,content,deleted_at FROM memories WHERE (source='v1' AND source_key=?) OR (source='relationship_description' AND source_key=?)", (relation['id'], relation['id'])).fetchone()
                if description and (not existing or (not existing['deleted_at'] and existing['content'] != description)):
                    repo.save_memory({'kind':'long','category':'event','content':description,
                        'subject_id':relation['subject_id'], 'participant_ids':[relation['subject_id'],relation['object_id']],
                        'visibility':relation['visibility'], 'status':relation['status'],
                        'source':'relationship_description','source_key':relation['id']}, now, actor='relationship-migration', db=db)
                # Preserve policy/provenance in the audit trail, never in the relation table.
                repo.audit(db, 'relationship.saved', {'id':relation['id'], 'snapshot':{**relation, 'description':''}}, now)
            db.execute('DROP TABLE relationships')
            db.execute('''CREATE TABLE relationships (
                subject_id TEXT NOT NULL REFERENCES people(id),
                predicate TEXT NOT NULL,
                object_id TEXT NOT NULL REFERENCES people(id),
                PRIMARY KEY(subject_id,predicate,object_id), CHECK(subject_id<>object_id))''')
            db.executemany('INSERT OR IGNORE INTO relationships VALUES (?,?,?)',
                [(r['subject_id'],r['predicate'],r['object_id']) for r in relations if r['subject_id'] != r['object_id']])
            for name in ('memories_insert','memories_update','memories_delete'):
                db.execute('DROP TRIGGER '+name)
            db.execute('DROP VIEW memories')
            db.execute('DROP TABLE relationship_records')
            install_memory_view(db, {k:v for k,v in PARTITIONS.items() if k != 'relationship_records'})
            repo.set_setting('simple_relationships', True, db)
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('关系结构迁移外键校验失败')
            db.commit()
        except BaseException:
            db.rollback()
            raise
