import sqlite3

import pytest


def test_edit_moves_physical_partition_and_preserves_id_and_history(repo, now):
    row = repo.save_memory({'kind':'short','category':'temporary','content':'一条事实'}, now)
    saved = repo.save_memory({'id':row['id'],'kind':'long','category':'knowledge'}, now, expected_version=1)
    with repo._connect() as db:
        assert db.execute('SELECT count(*) FROM short_term_records WHERE id=?',(row['id'],)).fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM knowledge_records WHERE id=?',(row['id'],)).fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM memory_ids WHERE id=?',(row['id'],)).fetchone()[0] == 1
    assert len(repo.revisions(row['id'])) == 2
    repo.delete_memory(row['id'],saved['version'],now)
    assert repo.memory(row['id'])['deleted_at']


def test_invalid_direct_write_rolls_back_registry(repo, now):
    with pytest.raises(sqlite3.IntegrityError), repo._connect() as db:
        db.execute("INSERT INTO memories(id,kind,category,content,visibility,status,source,created_at,updated_at) VALUES ('bad','wrong','knowledge','x','private','approved','test',?,?)", (now.isoformat(),now.isoformat()))
    with repo._connect() as db:
        assert db.execute("SELECT count(*) FROM memory_ids WHERE id='bad'").fetchone()[0] == 0
