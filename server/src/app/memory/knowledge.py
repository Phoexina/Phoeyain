"""Knowledge terms, related people and sharing; content remains the detail source."""
import json,re
from datetime import datetime,timezone
from app.memory.memory_schema import PARTITIONS,LEGACY_PARTITIONS,install_memory_view
from app.memory.event_access import canonical_event_access,event_access_sql
from app.core.security import injection_reason

def guess_title(content):
    return re.split(r'[：:\n。]',content.strip(),maxsplit=1)[0].strip()[:120] or '未命名词条'

def migrate_knowledge(repo):
    with repo._lock,repo._connect() as db:
        columns={r['name'] for r in db.execute('PRAGMA table_info(knowledge_records)')}
        if not columns or 'title' in columns:return
        if db.execute('SELECT 1 FROM knowledge_records LIMIT 1').fetchone():repo.backup(datetime.now(timezone.utc),'before-knowledge-entries')
        db.execute('BEGIN IMMEDIATE')
        for t in ('memories_insert','memories_update','memories_delete'):db.execute('DROP TRIGGER '+t)
        db.execute('DROP VIEW memories')
        db.execute("ALTER TABLE knowledge_records ADD COLUMN title TEXT NOT NULL DEFAULT '' CHECK(length(title)<=120)")
        for col in ['related_people_json','access_groups_json']:
            db.execute(f"ALTER TABLE knowledge_records ADD COLUMN {col} TEXT NOT NULL DEFAULT '[]' CHECK(json_valid({col}) AND json_type({col})='array')")
        for r in db.execute('SELECT id,content,subject_id FROM knowledge_records').fetchall():
            db.execute('UPDATE knowledge_records SET title=?,related_people_json=? WHERE id=?',(guess_title(r['content']),json.dumps([r['subject_id']] if r['subject_id'] else []),r['id']))
        partitions=LEGACY_PARTITIONS if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='relationship_records'").fetchone() else PARTITIONS
        install_memory_view(db,partitions,simple_events=bool(repo.get_setting('simple_events')))
        repo.set_setting('structured_knowledge',True,db)
        for action in ['INSERT','UPDATE']:
            db.execute(f'''CREATE TRIGGER knowledge_links_validate_{action.lower()} BEFORE {action} ON knowledge_records BEGIN
                SELECT CASE WHEN EXISTS (SELECT 1 FROM json_each(NEW.related_people_json) j WHERE j.type<>'text' OR NOT EXISTS(SELECT 1 FROM people p WHERE p.id=j.value))
                OR (SELECT count(DISTINCT value) FROM json_each(NEW.related_people_json))<>json_array_length(NEW.related_people_json)
                OR EXISTS(SELECT 1 FROM json_each(NEW.access_groups_json) WHERE type<>'text' OR value NOT IN ('亲人组','亲友组','同事组','游戏组'))
                OR (SELECT count(DISTINCT value) FROM json_each(NEW.access_groups_json))<>json_array_length(NEW.access_groups_json)
                THEN RAISE(ABORT,'invalid knowledge links or groups') END; END''')
        if db.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('知识结构升级校验失败')

def update_knowledge_fields(db,mid,value,previous):
    title=value.get('title',previous['title'] if previous else guess_title(value['content']))
    if 'title' not in value and (not previous or previous['title']==guess_title(previous['content'])):
        title=guess_title(value['content'])
        if injection_reason(title):title='待核实词条'
    if not isinstance(title,str) or not 1<=len(title.strip())<=120:raise ValueError('词条名须为1至120字普通文本')
    if injection_reason(title):db.execute("UPDATE knowledge_records SET status='quarantined' WHERE id=?",(mid,))
    related=value.get('related_people')
    if related is None:related=json.loads(previous['related_people_json']) if previous else [value['subject_id']] if value.get('subject_id') else []
    if not isinstance(related,list) or len(related)>100 or any(not isinstance(p,str) or not db.execute('SELECT 1 FROM people WHERE id=?',(p,)).fetchone() for p in related):raise ValueError('关联人物无效')
    visibility,groups=canonical_event_access(value,previous)
    db.execute('UPDATE knowledge_records SET title=?,related_people_json=?,access_groups_json=?,visibility=? WHERE id=?',(title.strip(),json.dumps(sorted(set(related))),json.dumps(groups,ensure_ascii=False),visibility,mid))

def knowledge_allowed(repo,mid,actor,session,scene):
    clause,args=event_access_sql(repo,actor,session,scene,'k')
    with repo._connect() as db:return bool(db.execute('SELECT 1 FROM knowledge_records k WHERE k.id=? AND ('+clause+')',[mid]+args).fetchone())


def append_extracted_knowledge(repo,value,now,db):
    """Only extend untouched machine-generated terms with exactly the same ACL."""
    protected=repo.get_setting('protected_knowledge_ids',[])
    if protected and db.execute("SELECT 1 FROM knowledge_records WHERE id IN (SELECT value FROM json_each(?)) AND title=? AND deleted_at IS NULL",(json.dumps(protected),value['title'])).fetchone():
        return None
    rows=db.execute("SELECT * FROM knowledge_records WHERE title=? AND visibility=? AND access_groups_json=? AND source='daily_memory' AND status='approved' AND deleted_at IS NULL ORDER BY created_at,id",
        (value['title'],value['visibility'],json.dumps(value['access_groups'],ensure_ascii=False))).fetchall()
    for row in rows:
        last=db.execute('SELECT actor FROM memory_revisions WHERE memory_id=? ORDER BY revision_id DESC LIMIT 1',(row['id'],)).fetchone()
        if not last or last['actor']!='daily_memory':continue
        old=repo._memory(db,row)
        if value['content'] in old['content']:return old
        combined=old['content']+'\n'+value['content']
        if len(combined)>50000:continue
        saved=repo.save_memory({'id':row['id'],'title':value['title'],'content':combined,
            'related_people':sorted(set(old['related_people']+value['related_people']))},now,actor='daily_memory',expected_version=row['version'],db=db)
        repo.audit(db,'knowledge.fact_added',{'id':row['id'],'session':value['session_id'],'fact':value['content'],'evidence':json.loads(value['evidence'])},now)
        return saved
    return repo.save_memory(value,now,actor='daily_memory',db=db)
