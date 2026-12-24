"""A single private factual introduction per person; old notes remain audit-only."""
import hashlib
import json

from app.memory.person_references import directory,normalize_person_references,render_person_references
from app.core.security import injection_reason,ConflictError


def update_profiles(repo,plan,now):
    backup=repo.backup(now,'before-unified-person-introductions')
    with repo._lock,repo._connect() as db:
        db.execute('BEGIN IMMEDIATE')
        rows={r['id']:r for r in db.execute('SELECT * FROM people')}
        if set(rows)!={r['id'] for r in plan}:
            raise ConflictError('人物列表已变化，请重新审阅')
        people=directory(db)
        for item in plan:
            current=rows[item['id']]
            if repo.person_etag(db,current)!=item['etag']:
                raise ConflictError('人物资料已变化，请重新审阅')
            records=[tuple(r) for r in db.execute('SELECT id,version FROM person_records WHERE subject_id=? AND deleted_at IS NULL ORDER BY id',(item['id'],))]
            if hashlib.sha256(json.dumps(records).encode()).hexdigest()!=item['records_hash']:
                raise ConflictError('人物原始资料已变化，请重新审阅')
        archived=0
        for item in plan:
            value=repo._person(rows[item['id']])
            value['identities']=[dict(r) for r in db.execute('SELECT platform,external_id FROM identities WHERE person_id=?',(item['id'],))]
            summary=normalize_person_references(item['summary'],people)
            if not summary or len(summary)>4000 or injection_reason(render_person_references(summary,people)):
                raise ValueError('人物简介无效')
            repo.save_user({**value,'summary':summary},now,actor='profile-curation',expected_etag=item['etag'],db=db)
            for record in db.execute('SELECT id,version FROM person_records WHERE subject_id=? AND deleted_at IS NULL',(item['id'],)).fetchall():
                repo.delete_memory(record['id'],record['version'],now,db=db)
                archived+=1
        repo.set_setting('unified_person_profiles',True,db)
        if db.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('人物简介迁移外键校验失败')
    return {'people':len(plan),'archived':archived,'backup':backup}


def append_profile_fact(repo,uid,content,now,db):
    if repo.get_setting('composed_persona',repo.get_setting('prompt.persona') is None) and uid==repo.get_setting('bot_id'):
        return None  # Chat evidence cannot rewrite the owner-maintained persona.
    row=db.execute('SELECT * FROM people WHERE id=?',(uid,)).fetchone()
    if not row:raise ValueError('人物不存在')
    people=directory(db)
    fact=normalize_person_references(content.strip(),people)
    if not fact or injection_reason(render_person_references(fact,people)):
        raise ValueError('人物新增事实无效')
    current=row['summary'].strip()
    if fact in current:return None
    summary=current+'\n'+fact if current else fact
    if len(summary)>4000:
        raise ValueError('人物简介超过4000字，保留任务等待整理，不覆盖旧资料')
    saved=repo.save_user({**repo._person(row),'summary':summary},now,actor='daily-profile-update',expected_etag=repo.person_etag(db,row),db=db)
    return {'id':uid,'summary':saved['summary']}
