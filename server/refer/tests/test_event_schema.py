import json
import sqlite3

import pytest

from app.storage.repository import Repository
from app.core.security import ConflictError


REMOVED={'status','source','source_key','evidence','created_at','updated_at','deleted_at','version'}


def test_event_has_nonempty_subject_list_without_legacy_columns(repo,now):
    saved=repo.save_event({'content':'Owner和Secondary一起看日落。','subject_id':['mom','dad']},now)
    public=repo.public_memory(saved)
    assert public['subject_id']==['dad','mom']
    assert not set(public) & REMOVED
    with repo._connect() as db:
        assert {r['name'] for r in db.execute('PRAGMA table_info(event_records)')}=={'id','content','subject_id','visibility','session_id','occurred_at','access_groups_json'}
        assert json.loads(db.execute('SELECT subject_id FROM event_records WHERE id=?',(saved['id'],)).fetchone()[0])==['dad','mom']
        assert db.execute('SELECT count(*) FROM event_people WHERE memory_id=?',(saved['id'],)).fetchone()[0]==2
        assert not db.execute('PRAGMA foreign_key_check').fetchall()


@pytest.mark.parametrize('people',[[],None,['missing'],[None],['mom']*101])
def test_invalid_event_people_rejected(repo,now,people):
    with pytest.raises(ValueError):
        repo.save_event({'content':'无效事件。','subject_id':people},now)
    assert repo.list_memories(now,category='event')['total']==0


def test_db_rejects_empty_and_unknown_person_arrays(repo,now):
    event=repo.save_event({'content':'Owner和Secondary看日落。','subject_id':['mom']},now)
    for value in ('[]','null','["missing"]','["mom","mom"]'):
        with pytest.raises(sqlite3.IntegrityError),repo._connect() as db:
            db.execute('UPDATE event_records SET subject_id=? WHERE id=?',(value,event['id']))
    assert repo.public_memory(repo.memory(event['id']))['subject_id']==['mom']


def test_etag_stops_stale_edits_and_deletion_is_physical(repo,now):
    event=repo.save_event({'content':'Owner和Secondary看日落。','subject_id':['mom']},now)
    saved=repo.save_event({'id':event['id'],'subject_id':['mom','dad']},now,event['etag'])
    with pytest.raises(ConflictError):
        repo.save_event({'id':event['id'],'content':'旧页面覆盖。'},now,event['etag'])
    repo.delete_event(event['id'],now,saved['etag'])
    with pytest.raises(KeyError):repo.memory(event['id'])
    repo.rebuild(now)
    with repo._connect() as db:
        assert not db.execute('SELECT 1 FROM event_records WHERE id=?',(event['id'],)).fetchone()
        assert not db.execute('SELECT 1 FROM event_people WHERE memory_id=?',(event['id'],)).fetchone()
        assert db.execute('SELECT 1 FROM memory_ids WHERE id=?',(event['id'],)).fetchone()


def test_legacy_migration_keeps_active_event_and_archives_deleted(tmp_path,now,monkeypatch):
    import app.storage.repository as module
    with monkeypatch.context() as patch:
        patch.setattr(module,'migrate_events',lambda repo:None)
        old=Repository(tmp_path/'legacy.db')
    for uid in ('a','b'):
        old.save_user({'id':uid,'names':[uid]},now)
    active=old.save_memory({'category':'event','content':'两个人一起种树。','subject_id':'a','participant_ids':['b']},now)
    retired=old.save_memory({'category':'event','content':'已经删除的旧事。'},now)
    old.delete_memory(retired['id'],retired['version'],now)
    new=Repository(old.path)
    assert new.public_memory(new.memory(active['id']))['subject_id']==['a','b']
    assert new.memory(active['id'])['content']==active['content']
    with pytest.raises(KeyError):new.memory(retired['id'])
    with new._connect() as db:
        assert db.execute("SELECT 1 FROM events WHERE type='event.archived_on_migration' AND json_extract(content_json,'$.id')=?",(retired['id'],)).fetchone()
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
    Repository(old.path)
