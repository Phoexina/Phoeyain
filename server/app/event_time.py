"""Calendar precision is explicit: month values are never expanded to a fake day."""
import re
import json
from datetime import date, datetime, timezone


def validate_event_time(value):
    if not isinstance(value,str) or not re.fullmatch(r'\d{4}-\d{2}(?:-\d{2})?',value):
        raise ValueError('事件发生时间须为 YYYY-MM 或 YYYY-MM-DD，至少精确到月')
    try:
        date.fromisoformat(value if len(value)==10 else value+'-01')
    except ValueError:
        raise ValueError('事件发生时间不是有效年月或日期') from None
    return value


def infer_event_time(content):
    # Only an unambiguous explicit calendar date in the prose can fill old records.
    values=[]
    pattern=r'(?<!\d)(\d{4})(?:年|[-/])(\d{1,2})(?:月(?:(\d{1,2})[日号])?|[-/](\d{1,2})(?!\d)|(?=$|[^\d/-]))'
    for match in re.finditer(pattern,content):
        year,month,day1,day2=match.groups()
        candidate=f'{int(year):04d}-{int(month):02d}'+(f'-{int(day1 or day2):02d}' if day1 or day2 else '')
        try:
            values.append(validate_event_time(candidate))
        except ValueError:
            continue
    # A full date also conveys its month; retain the most precise single date.
    values=set(values)
    values={v for v in values if not (len(v)==7 and any(len(d)==10 and d.startswith(v) for d in values))}
    return next(iter(values)) if len(values)==1 else None


def strip_redundant_event_time(content,occurred_at):
    if not occurred_at:
        return content.strip()
    pattern=r'(?<!\d)(\d{4})(?:年|[-/])(\d{1,2})(?:月(?:(\d{1,2})[日号])?|[-/](\d{1,2})(?!\d)|(?=$|[^\d/-]))'
    edits=[]
    for match in re.finditer(pattern,content):
        year,month,day1,day2=match.groups()
        candidate=f'{int(year):04d}-{int(month):02d}'+(f'-{int(day1 or day2):02d}' if day1 or day2 else '')
        if candidate!=occurred_at:
            continue
        start,end=match.span();prefix=content[:start];suffix=content[end:];replacement=''
        if prefix.endswith(('于','在')):
            start-=1
        if suffix.startswith('是') or prefix.endswith(('日期为','时间为','最后工作日为')):
            replacement='当天'
        elif prefix.endswith('最后工作日'):
            replacement='为当天'
        elif len(candidate)==7 and suffix.startswith(('初','中','末')) and match.group().endswith('月'):
            replacement='月'
        elif not prefix.rsplit('\n',1)[-1].strip():
            end+=len(re.match(r'[ \t]*[，,:：·]?[ \t]*',suffix).group())
        elif suffix.startswith(('，',',')):
            end+=1
        edits.append((start,end,replacement))
    for start,end,replacement in reversed(edits):
        content=content[:start]+replacement+content[end:]
    content=re.sub(r'([，,])\s*[，,]',r'\1',content)
    return content.strip()


def clean_existing_event_times(repo,now):
    backup=repo.backup(now,'before-event-body-time-cleanup')
    changed=0
    with repo._lock,repo._connect() as db:
        db.execute('BEGIN IMMEDIATE')
        for row in db.execute('SELECT * FROM event_records').fetchall():
            cleaned=strip_redundant_event_time(row['content'],row['occurred_at'])
            if not cleaned or cleaned==row['content']:
                continue
            repo.audit(db,'event.body_time_cleaned',{'id':row['id'],'original_content':row['content']},now)
            db.execute('UPDATE event_records SET content=? WHERE id=?',(cleaned,row['id']))
            repo._index(db,row['id'],now)
            repo.audit(db,'event.saved',{'id':row['id'],'manual':True,'snapshot':{
                'content':cleaned,'subject_id':json.loads(row['subject_id']),
                'visibility':row['visibility'],'session_id':row['session_id'],'occurred_at':row['occurred_at']}},now)
            changed+=1
    return {'changed':changed,'backup':backup}


def migrate_event_time(repo):
    with repo._lock,repo._connect() as db:
        columns={r['name'] for r in db.execute('PRAGMA table_info(event_records)')}
        if not columns or 'status' in columns or 'occurred_at' in columns:
            return
        if db.execute('SELECT 1 FROM event_records LIMIT 1').fetchone():
            repo.backup(datetime.now(timezone.utc),'before-event-time')
        db.execute('BEGIN IMMEDIATE')
        try:
            db.execute('''ALTER TABLE event_records ADD COLUMN occurred_at TEXT DEFAULT NULL CHECK (
                occurred_at IS NULL OR (substr(occurred_at,1,4) BETWEEN '0001' AND '9999' AND (
                (length(occurred_at)=7 AND occurred_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]' AND substr(occurred_at,6,2) BETWEEN '01' AND '12') OR
                (length(occurred_at)=10 AND occurred_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' AND date(occurred_at,'+0 days') IS NOT NULL AND date(occurred_at,'+0 days')=occurred_at)) ))''')
            for row in db.execute('SELECT id,content FROM event_records').fetchall():
                value=infer_event_time(row['content'])
                if value:
                    db.execute('UPDATE event_records SET occurred_at=? WHERE id=?',(value,row['id']))
            db.commit()
        except BaseException:
            db.rollback()
            raise
