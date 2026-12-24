"""Apply a reviewed, content-pinned cleanup without guessing people or relations."""
import hashlib

from app.memory.event_schema import event_etag


def apply_plan(repo,plan,now):
    backup=repo.backup(now,'before-event-classification-fix')
    counts={'removed':0,'rewritten':0,'skipped':0,'backup':backup}
    with repo._lock,repo._connect() as db:
        db.execute('BEGIN IMMEDIATE')
        for item in plan:
            row=db.execute('SELECT * FROM event_records WHERE id=?',(item['id'],)).fetchone()
            if not row or hashlib.sha256(row['content'].encode()).hexdigest()!=item['sha256']:
                counts['skipped']+=1
                continue
            for relation in item.get('relations',[]):
                rows=repo._relationships(db)
                pair=(relation['subject_id'],relation['object_id'])
                desired=next((r for r in rows if (r['subject_id'],r['object_id'],r['predicate'])==(*pair,relation['predicate'])),None)
                generic=next((r for r in rows if (r['subject_id'],r['object_id'])==pair and r['predicate']=='related_to'),None)
                if desired:
                    if generic and relation['predicate']!='related_to':
                        db.execute('DELETE FROM relationships WHERE subject_id=? AND object_id=? AND predicate=?',(*pair,'related_to'))
                        repo.audit(db,'relationship.deleted',{'id':generic['id'],'reason':'reclassified'},now)
                    continue
                base=generic or {}
                repo.save_relationship({**base,**relation,'visibility':base.get('visibility',row['visibility'] if row['visibility']!='session' else 'private')},
                    now,expected_version=base.get('version'),db=db)
            if item.get('content') is None:
                repo.delete_event(row['id'],now,event_etag(row),db=db)
                counts['removed']+=1
            else:
                repo.save_event({'id':row['id'],'content':item['content']},now,event_etag(row),db=db)
                counts['rewritten']+=1
            repo.audit(db,'event.reclassified',{'id':row['id'],'reason':'static_relationship','original_content':row['content']},now)
        if db.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('分类修正外键校验失败')
    return counts
