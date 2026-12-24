"""Explicit, transactional consolidation of the bot and directed social addresses."""
import json
from app.memory.person_references import token_for


def consolidate_self(repo,now):
    old=repo.get_setting('bot_id','')
    if not old:raise ValueError('尚未配置本体身份')
    backup=repo.backup(now,'before-self-and-relational-addresses')
    with repo._lock,repo._connect() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('PRAGMA defer_foreign_keys=ON')
        row=db.execute('SELECT * FROM people WHERE id=?',(old,)).fetchone()
        if not row or row['entity_type']!='person':raise ValueError('本体身份无效')
        if old!='self' and db.execute("SELECT 1 FROM people WHERE id='self'").fetchone():
            raise ValueError('特殊ID已占用，不自动合并不同人物')
        has_address='address_as' in {v['name'] for v in db.execute('PRAGMA table_info(people)')}
        addresses=[(r['id'],r['address_as']) for r in db.execute('SELECT * FROM people') if has_address and r['address_as'].strip()]
        related=[r for r in repo._relationships(db) if old in {r['subject_id'],r['object_id']}]
        aliases=repo.get_setting('person_id_aliases',{})
        changed=set()
        if old!='self':
            db.execute("UPDATE people SET id='self' WHERE id=?",(old,))
            for table,column in [('identities','person_id'),('short_term_records','subject_id'),('person_records','subject_id'),('knowledge_records','subject_id'),('relationships','subject_id'),('relationships','object_id')]:
                db.execute(f"UPDATE {table} SET {column}='self' WHERE {column}=?",(old,))
            for r in db.execute('SELECT * FROM event_records').fetchall():
                people=json.loads(r['subject_id'])
                if old in people:
                    db.execute('UPDATE event_records SET subject_id=? WHERE id=?',(json.dumps(sorted({'self' if p==old else p for p in people})),r['id']))
                    changed.add(r['id'])
            db.execute("UPDATE event_people SET person_id='self' WHERE person_id=?",(old,))
            old_token,new_token=token_for(old),token_for('self')
            db.execute('UPDATE people SET summary=replace(summary,?,?)',(old_token,new_token))
            for table in ['short_term_records','person_records','knowledge_records','event_records']:
                changed.update(r[0] for r in db.execute(f'SELECT id FROM {table} WHERE instr(content,?)>0',(old_token,)))
                db.execute(f'UPDATE {table} SET content=replace(content,?,?) WHERE instr(content,?)>0',(old_token,new_token,old_token))
            aliases={uid:('self' if target==old else target) for uid,target in aliases.items()}
            aliases[old]='self'
            repo.set_setting('person_id_aliases',aliases,db)
            repo.set_setting('bot_id','self',db)
            # Preserve policy, stable relation IDs and revisions across the key change.
            for relation in related:
                state={**relation,'subject_id':'self' if relation['subject_id']==old else relation['subject_id'],
                    'object_id':'self' if relation['object_id']==old else relation['object_id'],'version':relation['version']+1}
                repo.audit(db,'relationship.saved',{'id':state['id'],'snapshot':state},now)
        added=0
        for uid,address in addresses:
            target='self' if uid==old else uid
            if target=='self':continue
            current=next((r for r in repo._relationships(db) if r['subject_id']=='self' and r['object_id']==target and r['predicate']=='social_calls_as'),None)
            if current and current.get('text') and current['text']!=address:
                raise ValueError('已有专属称呼冲突，不覆盖已保存的关系')
            if current and current.get('text')==address:continue
            value={**(current or {}),'subject_id':'self','object_id':target,'predicate':'social_calls_as','text':address,
                'source':'bot-address-migration','visibility':current['visibility'] if current else 'public'}
            repo.save_relationship(value,now,expected_version=current['version'] if current else None,db=db)
            added+=1
        if has_address:db.execute('ALTER TABLE people DROP COLUMN address_as')
        repo.set_setting('relational_addresses',True,db)
        for mid in changed:repo._index(db,mid,now)
        repo.audit(db,'identity.self_consolidated',{'old_id':old,'new_id':'self','addresses_migrated':added},now)
        if db.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('身份关联校验失败，迁移已回滚')
    return {'backup':backup,'self_id':'self','addresses_migrated':added}
