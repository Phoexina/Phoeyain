import json
import sqlite3

import pytest

from app.storage.repository import Repository
from app.core.security import ConflictError


def test_migration_removes_columns_preserves_pets_and_links(repo, now):
    repo.save_user({'id': 'cloud', 'names': ['示例宠物'], 'entity_type': 'pet', 'role': 'known'}, now)
    with repo._connect() as db:
        db.execute('ALTER TABLE people ADD COLUMN reduce_seconds INTEGER DEFAULT 10')
        db.execute('ALTER TABLE people ADD COLUMN metadata_json TEXT DEFAULT \'{}\'')
        db.execute('ALTER TABLE people ADD COLUMN version INTEGER DEFAULT 3')
        db.execute('UPDATE people SET metadata_json=? WHERE id=?', (json.dumps({'entity_type': 'pet', 'v1_entity': '旧宠物名'}), 'cloud'))
        db.execute('ALTER TABLE people DROP COLUMN affinity')
        db.execute('ALTER TABLE people DROP COLUMN entity_type')
    migrated = Repository(repo.path)
    pet = migrated.user('cloud')
    assert pet['entity_type'] == 'pet' and pet['affinity'] == 0
    assert '旧宠物名' in pet['names']
    with migrated._connect() as db:
        columns = {r['name'] for r in db.execute('PRAGMA table_info(people)')}
        assert not columns & {'reduce_seconds', 'metadata_json', 'version'}
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        assert db.execute('SELECT count(*) FROM identities').fetchone()[0] == 8
    assert Repository(repo.path).user('cloud') == pet


@pytest.mark.parametrize('affinity', [-1, 101, 1.5, True, '20'])
def test_affinity_invalid_values_rejected(repo, now, affinity):
    person = repo.user('mom')
    with pytest.raises(ValueError):
        repo.save_user({**person, 'affinity': affinity}, now, expected_etag=person['etag'])


def test_bounds_and_stale_identity_edits(repo, now):
    person = repo.user('mom')
    changed = repo.save_user({**person, 'affinity': 100}, now, expected_etag=person['etag'])
    assert changed['affinity'] == 100
    with pytest.raises(ConflictError):
        repo.save_user({**person, 'affinity': 0}, now, expected_etag=person['etag'])
    before_identity_edit = changed
    changed = repo.save_user({**changed, 'identities': []}, now, expected_etag=changed['etag'])
    assert changed['etag'] != before_identity_edit['etag']
    with pytest.raises(ConflictError):
        repo.save_user({**before_identity_edit, 'affinity': 0}, now, expected_etag=before_identity_edit['etag'])
    assert repo.save_user({**changed, 'affinity': 0}, now, expected_etag=changed['etag'])['affinity'] == 0
    with repo._connect() as db, pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE people SET affinity=-1 WHERE id='mom'")
