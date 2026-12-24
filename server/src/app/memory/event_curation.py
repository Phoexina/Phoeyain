"""Apply reviewed event prose edits and exact duplicate merges transactionally."""
import hashlib
import json

from app.memory.person_references import directory,normalize_person_references,validate_event_participant_mentions
from app.memory.event_prose import validate_event_prose


def curate_events(repo,plan,now):
    backup=repo.backup(now,'before-event-curation')
    with repo._lock,repo._connect() as db:
        db.execute('BEGIN IMMEDIATE')
        for item in plan['records']:
            row=db.execute('SELECT * FROM event_records WHERE id=?',(item['id'],)).fetchone()
            if not row or hashlib.sha256(row['content'].encode()).hexdigest()!=item['sha256']:
                raise ValueError('事件已变化，精简计划已回滚：'+item['id'])
        for update in plan.get('aliases',[]):
            person=db.execute('SELECT * FROM people WHERE id=?',(update['id'],)).fetchone()
            value=repo._person(person)
            repo.save_user({**value,'names':list(dict.fromkeys(value['names']+update['names']))},now,
                actor='event-curation',expected_etag=repo.person_etag(db,person),db=db)
        people=directory(db)
        edited=merged=0
        for item in plan['records']:
            row=db.execute('SELECT * FROM event_records WHERE id=?',(item['id'],)).fetchone()
            if item.get('merge_into'):
                targets=item['merge_into'] if isinstance(item['merge_into'],list) else [item['merge_into']]
                target_people=set()
                for mid in targets:
                    target=db.execute('SELECT * FROM event_records WHERE id=?',(mid,)).fetchone()
                    if not target or any(target[key]!=row[key] for key in ('visibility','session_id','access_groups_json')):
                        raise ValueError('重复事件的可见范围不同，不能直接合并')
                    target_people.update(json.loads(target['subject_id']))
                if not set(json.loads(row['subject_id']))<=target_people:
                    raise ValueError('合并会丢失关联人物，已回滚')
                repo.audit(db,'event.curated_merge',{'id':row['id'],'targets':targets,'original':dict(row)},now)
                repo.delete_event(row['id'],now,db=db)
                merged+=1
                continue
            content=normalize_person_references(item['content'],people)
            validate_event_prose(content,people)
            validate_event_participant_mentions(content,json.loads(row['subject_id']),people)
            occurred=item.get('occurred_at',row['occurred_at'])
            repo.audit(db,'event.curated',{'id':row['id'],'original':dict(row)},now)
            db.execute('UPDATE event_records SET content=?,occurred_at=? WHERE id=?',(content,occurred,row['id']))
            repo._index(db,row['id'],now)
            repo.audit(db,'event.saved',{'id':row['id'],'manual':True,'snapshot':{'content':content,
                'subject_id':json.loads(row['subject_id']),'visibility':row['visibility'],
                'session_id':row['session_id'],'occurred_at':occurred}},now)
            edited+=1
        if db.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('事件整理外键检查失败')
    return {'edited':edited,'merged':merged,'backup':backup}
