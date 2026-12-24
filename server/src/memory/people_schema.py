"""Replace obsolete person columns without rebuilding referenced identities."""
from datetime import datetime, timezone
import json


DEFAULT_AFFINITY = 50


def migrate_people(repo):
    with repo._lock, repo._connect() as db:
        columns = {r['name'] for r in db.execute('PRAGMA table_info(people)')}
        obsolete = columns & {'metadata_json', 'reduce_seconds', 'version', 'role'}
        if not obsolete and 'groups_json' in columns:
            return
        if db.execute('SELECT 1 FROM people LIMIT 1').fetchone():
            repo.backup(datetime.now(timezone.utc), 'before-person-permission-groups')
        db.execute('BEGIN IMMEDIATE')
        try:
            if 'groups_json' not in columns:
                db.execute("ALTER TABLE people ADD COLUMN groups_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(groups_json) AND json_type(groups_json)='array')")
            if 'entity_type' not in columns:
                db.execute("ALTER TABLE people ADD COLUMN entity_type TEXT NOT NULL DEFAULT 'person' CHECK(entity_type IN ('person','pet'))")
            if 'affinity' not in columns:
                db.execute("ALTER TABLE people ADD COLUMN affinity INTEGER NOT NULL DEFAULT 0 CHECK(typeof(affinity)='integer' AND affinity BETWEEN 0 AND 100)")
            if 'metadata_json' in columns:
                for row in db.execute('SELECT id,names_json,metadata_json FROM people').fetchall():
                    metadata = json.loads(row['metadata_json'])
                    names = json.loads(row['names_json'])
                    alias = metadata.get('v1_entity')
                    if isinstance(alias, str) and alias and alias not in names:
                        names.append(alias)
                    db.execute('UPDATE people SET names_json=?,entity_type=? WHERE id=?',
                        (json.dumps(names, ensure_ascii=False), 'pet' if metadata.get('entity_type') == 'pet' else 'person', row['id']))
            if 'role' in columns:
                for key, role in (('owner_id','owner'),('bot_id','bot')):
                    current=db.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()
                    if not current or not json.loads(current[0]):
                        person=db.execute('SELECT id FROM people WHERE role=? ORDER BY rowid LIMIT 1',(role,)).fetchone()
                        if person:repo.set_setting(key,person[0],db)
                for row in db.execute("SELECT id,groups_json FROM people WHERE role IN ('owner','admin')").fetchall():
                    groups=json.loads(row['groups_json'])
                    if '管理员组' not in groups:
                        db.execute('UPDATE people SET groups_json=? WHERE id=?',
                                   (json.dumps(['管理员组',*groups],ensure_ascii=False),row['id']))
            for column in sorted(obsolete):
                db.execute('ALTER TABLE people DROP COLUMN ' + column)
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('人物字段迁移外键校验失败')
            db.commit()
        except BaseException:
            db.rollback()
            raise
