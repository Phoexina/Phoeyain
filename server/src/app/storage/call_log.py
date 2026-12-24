"""Behavior runs in local JSONL, with a bounded summary index for the web list."""
import json,logging,re,threading
from collections import defaultdict
from datetime import datetime,timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit
from app.bot.behavior import current_run

_lock=threading.RLock()
_writers={}
DELIVERY={'qqofficial.sent','qqofficial.send_failed','bot.reply_submitted'}
PRIVATE_KEYS={'authorization','api_key','token','access_token','refresh_token','password','clientsecret','client_secret','appsecret','app_secret','admin_token','channel_token'}
REASONING_KEYS={'reasoning_content','reasoning_details','thinking','reasoning'}
LOG_FILENAME = re.compile(r'ai-(\d{4}-\d{2}-\d{2})\.jsonl(?:\.(\d+))?')
TOOL_SUMMARY_FIELDS = {
    'write_today_note': {'person': 64, 'kind': 30, 'content': 200, 'note_id': 80},
    'express_emotion': {'emotion': 30, 'target': 64, 'reason': 200},
    'recall': {'query': 500},
    'recall_all': {'query': 500},
    'web_search': {'query': 250},
    'find_images': {'query': 120},
    'notify_owner': {'text': 80},
    'choose_qq_group': {'group_ref': 24},
    'choose_channel': {'channel_ref': 24},
    'view_image': {},
}
TOOL_EVENTS = {'tool.request', 'tool.result', 'bot.tool_used'}


def sanitized(value, *, keep_reasoning=False):
    if isinstance(value, dict) and value.get('type') == 'image_url':
        return {'type': 'image_url', 'image_url': {'url': '[图片附件内容已省略]'}}
    if isinstance(value,dict):
        return {k: ('[凭据已隐藏]' if k.lower() in PRIVATE_KEYS else sanitized(v, keep_reasoning=keep_reasoning))
                for k,v in value.items() if keep_reasoning or k not in REASONING_KEYS}
    if isinstance(value,(list,tuple)):return [sanitized(v, keep_reasoning=keep_reasoning) for v in value]
    if isinstance(value,str):return re.sub(r'sk-[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9_.-]{12,}','[凭据已隐藏]',value)
    return value


def write(folder,event,value,now=None):
    now=now or datetime.now(timezone.utc)
    folder=Path(folder);path=folder/('ai-'+now.date().isoformat()+'.jsonl')
    with _lock:
        key=str(path.resolve())
        handler=_writers.get(key)
        if handler is None:
            for previous in list(_writers):
                if Path(previous).parent==path.resolve().parent and previous!=key:_writers.pop(previous).close()
            folder.mkdir(parents=True,exist_ok=True)
            handler=RotatingFileHandler(path,maxBytes=10_000_000,backupCount=9,encoding='utf-8',delay=True)
            handler.setFormatter(logging.Formatter('%(message)s'));_writers[key]=handler
        payload={'time':now.isoformat(),'run_id':current_run.get(), 'event':event,**value}
        payload = sanitized(payload, keep_reasoning=event == 'model.response')
        record=logging.LogRecord('phoeyain.ai',logging.INFO,__file__,0,json.dumps(payload,ensure_ascii=False,default=str),(),None)
        handler.handle(record)


def close(folder):
    with _lock:
        for key in list(_writers):
            if Path(key).parent==Path(folder).resolve():_writers.pop(key).close()


def snapshot_message(db,mid,version=None):
    if not isinstance(mid,str) or not mid:return None
    row=db.execute('SELECT id,content,subject_id,source,deleted_at FROM memories WHERE id=?',(mid,)).fetchone()
    if not row:return None
    content=row['content']
    if version and version>0:
        old=db.execute('SELECT snapshot_json FROM memory_revisions WHERE memory_id=? AND version=? ORDER BY revision_id LIMIT 1',(mid,version)).fetchone()
        if old:content=json.loads(old[0])['content']
    return {'id':mid,'content':'[原记录已删除]' if row['deleted_at'] else content,'subject_id':row['subject_id'],'source':row['source']}


def project(db,event,value,now):
    rid=value.get('run_id')
    if not rid:return
    row=db.execute('SELECT * FROM behavior_records WHERE run_id=?',(rid,)).fetchone()
    if event=='bot.run_started' and row is None:
        allowed={'session','trigger_kind','message_count','message_ids','session_ids','period_start','period_end','long_term_tool'}
        details={k:v for k,v in value.items() if k in allowed}
        run={'trigger':None,'triggers':[],'tools':[],'status':'running','decision':None,'model_requests':0,
             'saved_memories':[],'saved_people':[],'reply':None,'reason':'','deliveries':[]}
        db.execute('INSERT INTO behavior_records(run_id,created_at,updated_at,details_json,run_json,has_model) VALUES(?,?,?,?,?,0)',
            (rid,now.isoformat(),now.isoformat(),json.dumps(details,ensure_ascii=False),json.dumps(run,ensure_ascii=False)))
        return
    if row is None:return
    details=json.loads(row['details_json']);run=json.loads(row['run_json']);has_model=row['has_model']
    if event=='bot.triggered':
        run['trigger']=snapshot_message(db,value.get('message_id'),value.get('message_version'))
        mids=list(dict.fromkeys(details.get('message_ids',[])+[value.get('message_id')]))
        run['triggers']=[m for mid in mids if (m:=snapshot_message(db,mid))]
    elif event=='bot.model_requested':run['model_requests']+=1;has_model=1
    elif event=='bot.tool_used':run['tools'].append({'name':value.get('tool','invalid'),'success':value.get('success',False)})
    elif event=='bot.group_participation':run['group_participation']=value['group_participation']
    elif event=='bot.run_group_selected':
        details['session']=value['session']
        db.execute('UPDATE behavior_records SET details_json=?,updated_at=? WHERE run_id=?',
                   (json.dumps(details,ensure_ascii=False),now.isoformat(),rid))
        return
    elif event=='bot.run_finished':
        if not has_model:
            db.execute('DELETE FROM behavior_records WHERE run_id=?',(rid,));return
        reply=snapshot_message(db,value.get('reply_id'),value.get('reply_version'))
        submitted=[item['message'] for item in run['deliveries'] if item['type']=='bot.reply_submitted' and item['message']]
        if submitted and (len(submitted)>1 or reply is None):
            reply={**submitted[-1],'content':'\n'.join(item['content'] for item in submitted)}
        run.update(status=value.get('status','completed'),decision=value.get('decision'),reason=value.get('reason',''),
            reply=reply,
            saved_memories=[m for ref in value.get('saved_memories',[]) if (m:=snapshot_message(db,ref.get('id'),ref.get('version')))],saved_people=value.get('saved_people',[]))
        run['finished_at']=now.isoformat()
    elif event in DELIVERY:run['deliveries'].append({'type':event,'kind':value.get('kind',''),'message':snapshot_message(db,value.get('message_id'))})
    db.execute('UPDATE behavior_records SET updated_at=?,run_json=?,has_model=? WHERE run_id=?',
        (now.isoformat(),json.dumps(run,ensure_ascii=False),has_model,rid))
    db.execute('DELETE FROM behavior_records WHERE has_model=1 AND id NOT IN (SELECT id FROM behavior_records WHERE has_model=1 ORDER BY id DESC LIMIT 100)')
    if event == 'bot.run_finished':
        return {'details':details,'run':run}


def record(repo, db, event, value, now):
    summary = project(db,event,value,now)
    if summary is not None:
        value = {**value,'summary':summary}
    write(repo.log_dir,event,value,now)


def initialize(repo):
    with repo._lock,repo._connect() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS behavior_records(
            id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,updated_at TEXT NOT NULL,details_json TEXT NOT NULL,run_json TEXT NOT NULL,has_model INTEGER NOT NULL DEFAULT 0)''')
        if repo.get_setting('behavior_projection_migrated',False):return
        roots=db.execute("SELECT * FROM events r WHERE r.type='bot.run_started' AND EXISTS(SELECT 1 FROM events e WHERE e.type='bot.model_requested' AND json_extract(e.content_json,'$.run_id')=json_extract(r.content_json,'$.run_id')) ORDER BY id DESC LIMIT 100").fetchall()
        for root in reversed(roots):
            rid=json.loads(root['content_json'])['run_id']
            for row in db.execute("SELECT * FROM events WHERE json_extract(content_json,'$.run_id')=? ORDER BY id",(rid,)).fetchall():
                value=json.loads(row['content_json']);now=datetime.fromisoformat(row['created_at'])
                record(repo,db,row['type'],{**value,'legacy_event':True},now)
        repo.set_setting('behavior_projection_migrated',True,db)


def summary_row(db, row):
    details=json.loads(row['details_json']);run=json.loads(row['run_json'])

    def mask(message):
        if not message:return
        record=db.execute('SELECT deleted_at FROM memories WHERE id=?',(message['id'],)).fetchone()
        if not record or record['deleted_at']:message['content']='[原记录已删除]'

    mask(run['trigger']);mask(run['reply'])
    for key in ('triggers','saved_memories'):
        for message in run[key]:mask(message)
    for delivery in run['deliveries']:mask(delivery.get('message'))
    return {'id':row['id'],'run_id':row['run_id'],'log_file':'ai-'+row['created_at'][:10]+'.jsonl',
            'type':'bot.run_started','created_at':row['created_at'],'details':details,'run':run}


def listing(repo,limit=100,before=0):
    limit=min(max(limit,1),100)
    with repo._connect() as db:
        rows=db.execute('SELECT * FROM behavior_records WHERE has_model=1 AND (?=0 OR id<?) ORDER BY id DESC LIMIT ?',(before,before,limit+1)).fetchall()
        items=[summary_row(db,row) for row in rows[:limit]]
    detailed_rows = [row for row,item in zip(rows,items)
                     if any(tool['name'] in TOOL_SUMMARY_FIELDS for tool in item['run']['tools'])]
    add_tool_details(items, read_run_events(repo.log_dir, detailed_rows, TOOL_EVENTS))
    return {'items':items,'next_before':items[-1]['id'] if len(rows)>limit and items else None,'limit':100}


def full_run(repo, run_id):
    with repo._connect() as db:
        row = db.execute('SELECT * FROM behavior_records WHERE run_id=? AND has_model=1',(run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        result = summary_row(db,row)
    events = [sanitized(event, keep_reasoning=event.get('event') == 'model.response')
              for event in read_run_events(repo.log_dir, [row])]
    add_tool_details([result], events)
    return {**result,'events':events}


def read_run_events(folder, rows, kinds=None):
    if not rows:
        return
    periods = {row['run_id']: (row['created_at'][:10], row['updated_at'][:10]) for row in rows}
    markers = [json.dumps(kind).encode('utf-8') for kind in kinds] if kinds else []
    needle = rows[0]['run_id'].encode('utf-8') if len(rows) == 1 else None
    with _lock:
        files = []
        for path in folder.glob('ai-*.jsonl*'):
            match = LOG_FILENAME.fullmatch(path.name)
            if match and any(start <= match[1] <= end for start,end in periods.values()):
                files.append((match[1], -int(match[2] or 0), path))
        for day, _, path in sorted(files):
            with path.open('rb') as stream:
                for line in stream:
                    if (needle and needle not in line) or (markers and not any(marker in line for marker in markers)):
                        continue
                    try:
                        event = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    if not isinstance(event,dict) or (kinds and event.get('event') not in kinds):
                        continue
                    run_id = event.get('run_id')
                    period = periods.get(run_id) if isinstance(run_id,str) else None
                    if period and period[0] <= day <= period[1]:
                        yield event


def tool_arguments(event, name):
    args = event.get('arguments')
    if name in {'choose_qq_group', 'choose_channel'}:
        calls = event.get('calls')
        if isinstance(calls, list) and len(calls) == 1:
            try:
                function = calls[0]['function']
                args = json.loads(function['arguments']) if function['name'] == name else None
            except (KeyError, TypeError, ValueError):
                return {}
    if not isinstance(args, dict):
        return {}
    detail = {key: sanitized(args[key])[:limit] for key, limit in TOOL_SUMMARY_FIELDS[name].items()
              if isinstance(args.get(key), str)}
    if name == 'web_search' and isinstance(args.get('url'), str):
        try:
            url = urlsplit(args['url'])
            if url.scheme in {'http', 'https'} and url.hostname and '@' not in url.netloc:
                detail['url'] = sanitized(url._replace(query='', fragment='').geturl())[:160]
        except ValueError:
            pass
    if name == 'view_image':
        ids = args.get('image_ids', [args.get('image_id')])
        if isinstance(ids, list):
            detail['image_ids'] = [str(value) for value in ids[:12] if type(value) is int and 0 < value < 2**63]
    return detail


def tool_result(event, name):
    result = event.get('result')
    if name in {'recall', 'recall_all', 'find_images'} and isinstance(result, list):
        return {'result_count': len(result)}
    if name == 'web_search' and isinstance(result, dict) and isinstance(result.get('title'), str):
        return {'title': sanitized(result['title'])[:80]}
    return {}


def add_tool_details(items, events):
    recorded = defaultdict(list)
    pending = {}
    for event in events:
        kind = event.get('event')
        if kind not in TOOL_EVENTS:
            continue
        run_id, name = event['run_id'], event.get('tool', 'invalid')
        if not isinstance(name, str):
            continue
        key = (run_id, name)
        if kind == 'bot.tool_used':
            recorded[run_id].append((name, event.get('success', False), pending.pop(key, {})))
        elif name in TOOL_SUMMARY_FIELDS:
            if kind == 'tool.request':
                pending[key] = tool_arguments(event, name)
            else:
                pending.setdefault(key, {}).update(tool_result(event, name))
    for item in items:
        tools = item['run']['tools']
        calls = recorded.get(item['run_id'], [])[:len(tools)]
        if [(t['name'], t['success']) for t in tools] == [(name, success) for name, success, _ in calls]:
            for tool, (_, _, detail) in zip(tools, calls):
                tool.update(detail)
