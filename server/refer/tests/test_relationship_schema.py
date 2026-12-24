import json

from app.storage.repository import Repository


def test_old_prose_migrates_to_event_with_both_people_and_no_loss(tmp_path, now, monkeypatch):
    import app.storage.repository as module
    with monkeypatch.context() as patch:
        patch.setattr(module, 'migrate_relationships', lambda repo: None)
        old = Repository(tmp_path / 'legacy.db')
    for uid in ('a','b'):
        old.save_user({'id':uid,'names':[uid],'role':'known'}, now)
    row = old.save_memory({'kind':'long','category':'relationship','content':'两人在去年一起种过树。',
        'subject_id':'a','source':'v1','source_key':'edge:old','in_profile':True}, now)
    with old._connect() as db:
        db.execute("INSERT INTO relationships VALUES ('edge:old','a','friend_of','b','两人一起种过树。','private','v1',2,'approved')")
    migrated = Repository(old.path)
    with migrated._connect() as db:
        assert {r['name'] for r in db.execute('PRAGMA table_info(relationships)')} == {'subject_id','object_id','predicate','text'}
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='relationship_records'").fetchone()
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
    event = migrated.memory(row['id'])
    assert event['content'] == row['content'] and event['category'] == 'event' and not event['in_profile']
    assert event['participant_ids'] == ['a','b']
    assert migrated.relationships()[0]['description'] == ''
    assert len(migrated.revisions(row['id'])) == 2
    relation = migrated.relationships()[0]
    migrated.delete_relationship(relation['id'],relation['version'],now)
    assert not migrated.memory(row['id'])['deleted_at']
    assert not migrated.relationships()
    Repository(old.path)


def test_relation_pair_uniqueness_and_events_are_independent(repo, now):
    a = repo.save_relationship({'subject_id':'mom','object_id':'dad','predicate':'friend_of'}, now)
    b = repo.save_relationship({'subject_id':'mom','object_id':'dad','predicate':'friend_of'}, now)
    assert a['id'] == b['id'] and len(repo.relationships()) == 1
    event = repo.save_memory({'kind':'long','category':'event','content':'Owner和Secondary一起参加观星活动。',
        'participant_ids':['mom','dad']},now)
    repo.delete_relationship(a['id'],a['version'],now)
    assert not repo.memory(event['id'])['deleted_at']
    assert repo.memory(event['id'])['participant_ids'] == ['dad','mom']


def test_pending_relationship_migration_does_not_publish_unapproved_claims(tmp_path, now, monkeypatch):
    import app.storage.repository as module
    with monkeypatch.context() as patch:
        patch.setattr(module, 'migrate_relationships', lambda repo: None)
        old = Repository(tmp_path / 'legacy.db')
    for uid in ('a','b'):
        old.save_user({'id':uid,'names':[uid]},now)
    with old._connect() as db:
        db.execute("INSERT INTO relationships VALUES ('old','a','friend_of','b','尚未核实的经历。','private','manual',1,'pending')")
    migrated = Repository(old.path)
    assert not migrated.relationships(active_only=True)
    with migrated._connect() as db:
        assert db.execute('SELECT count(*) FROM event_records').fetchone()[0]==0
        archived=db.execute("SELECT content_json FROM events WHERE type='event.archived_on_migration'").fetchone()
        assert json.loads(archived[0])['snapshot']['status']=='pending'
