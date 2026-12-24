"""Nightly extraction commits long-term facts and per-source marks together."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from copy import deepcopy
from datetime import datetime, timedelta

from app.prompts.prompt_settings import Prompt
from app.bot.behavior import current_run
from app.storage.repository import person_ref, stamp
from app.core.security import ConflictError, injection_reason, safe_output
from app.memory.event_time import validate_event_time,strip_redundant_event_time
from app.memory.event_classification import is_relationship_statement
from app.memory.person_references import TOKEN,normalize_person_references,render_person_references,validate_event_participant_mentions
from app.prompts.daily_prompt import daily_system_prompt
from app.memory.daily_diary import generate_diary
from app.memory.conversation_memory import generate_summary
from app.memory.event_prose import validate_event_prose
from app.memory.event_schema import event_etag
from app.memory.memory_policy import validate_sharing,resolved_sharing
from app.memory.knowledge import append_extracted_knowledge
from app.memory.event_access import EVENT_GROUPS
from app.core.maintenance import daily_cutoff
from app.channels.qq_groups import prompt_group_info
from app.prompts.context import quoted_message_for_prompt
from app.prompts.tool_docs import tool_description

DAILY_RETRY = Prompt('daily_retry', "格式校验未通过：{error}。请修正上一份提交，保留其他有效事实，不要为通过校验而整批清空或漏项。", template=True)

log = logging.getLogger(__name__)
TOOL = {"type": "function", "function": {"name": "remember",
    "description": tool_description("remember"),
    "parameters": {"type": "object", "additionalProperties": False, "required": ["entries"],
        "properties": {"entries": {"type": "array", "maxItems": 50, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["content", "category", "evidence_ids", "person"], "properties": {
                "content": {"type": "string", "minLength": 1, "maxLength": 2000,
                    "description":"事件正文显示最多80字，含姓名、标点和英文字符；人物引用替换为当前姓名后计数。人物简介与知识详情不受80字限制。"},
                "category": {"type": "string", "enum": ["person", "event", "knowledge"],
                    "description":"person 只存能长期描述人物本身的事实；event 存有时间依据的一次具体经历或互动；knowledge 存专有名词词条。"},
                "person": {"type": "string", "description": "人物事实必须提供人物引用；其他内容可为空"},
                "participants": {"type":"array","minItems":1,"maxItems":100,"items":{"type":"string"},"description":"至少一位。每个关联的人物引用都必须在这条事件正文中出现。"},
                "occurred_at": {"type":"string","description":"事件实际发生日期 YYYY-MM-DD，原文无法确定到日则跳过该事件，不得用提及旧事的日期代替"},
                "title":{"type":"string","maxLength":120,"description":"knowledge 必填，只写事物的专有名称"},
                "related_people":{"type":"array","maxItems":100,"items":{"type":"string"},"description":"knowledge 的关联人物引用，可为空"},
                "visibility":{"type":"string","enum":["public","private"]},
                "access_groups":{"type":"array","maxItems":4,"items":{"type":"string","enum":["亲人组","亲友组","同事组","游戏组"]}},
                "privacy_tags":{"type":"array","items":{"type":"string","enum":["circle","couple","no_parents","secret","other_person_private"]}},
                "sharing_reason":{"type":"string","maxLength":300},
                "evidence_ids": {"type": "array", "minItems": 1, "items": {"type": "string"}}}}}}}}}

TOOL['function']['parameters']['properties']['entries']['items']['required'] += ['visibility','access_groups','privacy_tags','sharing_reason']

EVENT_CONFIRM_PROMPT = Prompt('event_confirm', """复核自动整理遇到的同一天、关联人物完全相同的事件。只复核输入里的待存事件，不提交其他条目。
比较每条待存事件与同组的旧事件及其他待存事件。属于同一件事的重复、进展或结果时，保留一条精炼记录，留下有价值的变化。没有新增信息的重复项可略去。日期和人物相同、事情不同的条目应分别保留。
更新旧事件时填 update_event_id。只能更新标明可更新的旧事件，保持日期、关联人物及可见范围；其他情况按各自可见范围保留。合并本批的新条目时，使用它们真实的 evidence_ids。事件仍须符合 remember 的格式及 80 字限制。只调用一次 remember，提交复核后的待存事件。""")
EVENT_CONFIRM_TOOL = deepcopy(TOOL)
EVENT_CONFIRM_TOOL['function']['parameters']['properties']['entries']['items']['properties']['update_event_id'] = {
    'type': 'string', 'description': '更新同一件事的已有事件时填写；新增或合并本批的新事件时省略。'}


def event_key(entry, people):
    return entry['occurred_at'], tuple(sorted({people[ref] for ref in entry['participants']}))


async def confirm_same_day_events(repo, inference, now, entries, rows, people, users, sessions, existing, scrub):
    candidates, previous = {}, {}
    for entry in entries:
        if entry['category'] == 'event' and len(entry['occurred_at']) == 10:
            candidates.setdefault(event_key(entry, people), []).append(entry)
    for row in existing:
        key = row['occurred_at'], tuple(sorted(json.loads(row['subject_id'])))
        if key in candidates:
            previous.setdefault(key, []).append(row)
    collisions = {key: values for key, values in candidates.items() if len(values) > 1 or key in previous}
    if not collisions:
        return entries, {}

    groups = []
    for key, values in collisions.items():
        groups.append({
            'new': [{field: value for field, value in entry.items() if field != '_sharing'} for entry in values],
            'existing': [{'id': row['id'], 'content': scrub(render_person_references(row['content'], users)),
                          'visibility': row['visibility'], 'access_groups': json.loads(row['access_groups_json']),
                          'can_update': bool(row['can_update'])} for row in previous.get(key, [])],
        })
    repo.event('bot.model_requested', {'stage': 'same_day_event_confirmation'}, now())
    response = await inference.complete([{'role': 'system', 'content': EVENT_CONFIRM_PROMPT.read(repo)},
        {'role': 'user', 'content': json.dumps(groups, ensure_ascii=False)}],
        [EVENT_CONFIRM_TOOL], purpose='daily_memory')
    confirmed = validate(response, rows, people, users, allow_event_updates=True)
    updated = {}
    for entry in confirmed:
        key = event_key(entry, people) if entry['category'] == 'event' else None
        if key not in collisions:
            raise ValueError('同日复核只能提交待复核的事件')
        scope = resolve_entry_scope(entry, rows, sessions)
        sources = [item for item in collisions[key] if item['_sharing'] == scope]
        if not sources:
            raise ValueError('同日复核不能改变待存事件的可见范围')
        if not set(entry['evidence_ids']) <= {ref for original in sources for ref in original['evidence_ids']}:
            raise ValueError('同日复核引用了其他事件或不同可见范围的来源')
        entry['_sharing'] = scope
        if 'update_event_id' in entry:
            target_id = entry['update_event_id']
            target = next((old for old in previous.get(key, []) if old['id'] == target_id and old['can_update']), None)
            if not target or target_id in updated or scope != (target['visibility'], json.loads(target['access_groups_json'])):
                raise ValueError('同日复核的更新目标或可见范围无效')
            updated[target_id] = event_etag({k: v for k, v in target.items() if k != 'can_update'})
    untouched = [entry for entry in entries if entry['category'] != 'event' or event_key(entry, people) not in collisions]
    repo.detail('daily.same_day_event_confirmation', {'groups': len(groups), 'updates': list(updated)}, now())
    return [*untouched, *confirmed], updated


def snapshot(repo, now, *, window=None):
    end=datetime.fromisoformat(window['window_end']) if window else daily_cutoff(now)
    start=datetime.fromisoformat(window['window_start']) if window else end-timedelta(days=1)
    rows=repo.daily_sources(end,start)
    if not rows and window is None:return None
    return {'day':end.date().isoformat(),'start':stamp(start),'end':stamp(end),'rows':rows}


def daily_maintenance_once(repo, now, *, end=None):
    """Run deterministic housekeeping independently of AI extraction."""
    end = end or daily_cutoff(now)
    day = end.date().isoformat()
    key = "last_daily_maintenance"
    if repo.get_setting(key) == day:
        return None
    index_health = repo.index_health(now)
    with repo._lock, repo._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        last = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if last and json.loads(last["value"]) == day:
            return None
        removed = repo.prune_image_analysis(end, db)
        repo.set_setting(key, day, db)
    result = {"window_end": stamp(end), "image_analyses_removed": removed, "index_health": index_health}
    repo.detail("maintenance.daily", result, now)
    return result


def resolve_entry_scope(entry,rows,sessions):
    evidence=[r for r in rows if r['id'] in entry['evidence_ids']]
    explicit_private=any(r['visibility']=='private' or r.get('_source_private') for r in evidence)
    origin_groups=[]
    for row in evidence:
        group=sessions[row['session_id']]['group']
        permission=group['permission_group'] if group else None
        origin_groups.append({permission} if permission in EVENT_GROUPS else set())
    common=set.intersection(*origin_groups) if origin_groups else set()
    fallback=[g for g in EVENT_GROUPS if g in common] if not explicit_private else []
    visibility,groups=resolved_sharing(entry,fallback)
    if explicit_private and (visibility=='public' or groups):
        raise ValueError('原文明确私密，不能扩大到公开或其他权限组')
    if {'circle','other_person_private'}&set(entry.get('privacy_tags',[])) and (visibility=='public' or set(groups)-common):
        raise ValueError('圈内内容只能保留在来源圈子的共同可见范围，无共同圈子时仅管理员')
    return visibility,groups


def validate(response, rows, people, users, *, allow_event_updates=False):
    calls = response.get('tool_calls') or []
    if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict) or not isinstance(calls[0].get('function'), dict) or calls[0]['function'].get('name') != 'remember':
        raise ValueError('必须调用一次 remember')
    args = json.loads(calls[0]['function']['arguments'])
    if not isinstance(args, dict) or set(args) != {'entries'} or not isinstance(args['entries'], list) or len(args['entries']) > 50:
        raise ValueError('entries 格式无效')
    sources = {r['id']: r for r in rows}
    for item in args['entries']:
        optional_update = {'update_event_id'} if allow_event_updates else set()
        if not isinstance(item, dict) or not {'content', 'category', 'person', 'evidence_ids'} <= set(item) or set(item)-{'content','category','person','evidence_ids','participants','occurred_at','title','related_people','visibility','access_groups','privacy_tags','sharing_reason'}-optional_update:
            raise ValueError('长期记忆字段无效')
        if 'update_event_id' in item and (item['category'] != 'event' or not isinstance(item['update_event_id'], str) or not item['update_event_id']):
            raise ValueError('复核更新目标无效')
        if not isinstance(item['content'], str) or not 1 <= len(item['content'].strip()) <= 2000 or injection_reason(item['content']):
            raise ValueError('长期记忆正文无效')
        refs = item['evidence_ids']
        if not isinstance(refs, list) or not refs or any(not isinstance(r, str) or r not in sources for r in refs):
            raise ValueError('必须引用本批真实来源')
        if item['category'] not in {'person', 'event', 'knowledge'} or not isinstance(item['person'], str):
            raise ValueError('分类或人物无效')
        if item['person'] and item['person'] not in people:
            raise ValueError('人物不存在')
        if item['category'] == 'person' and not item['person']:
            raise ValueError('人物事实必须关联人物')
        validate_sharing(item)
        if item['category']=='knowledge':
            title=item.get('title')
            if not isinstance(title,str) or not 1<=len(title.strip())<=120 or injection_reason(title):
                raise ValueError('知识词条必须填写有效的专有名称')
            item['title']=title.strip()
            if 'related_people' in item and (not isinstance(item['related_people'],list) or len(item['related_people'])>100 or any(not isinstance(p,str) or p not in people for p in item['related_people'])):raise ValueError('知识关联人物无效')
        if item['category']=='event':
            if any(ref not in people for ref in TOKEN.findall(item['content'])):
                raise ValueError('事件正文只能引用已知人物')
            if is_relationship_statement(item['content']):
                raise ValueError('纯关系陈述不是事件，请不要为关系状态编造发生时间')
            if len(validate_event_time(item.get('occurred_at'))) != 10:
                raise ValueError('事件必须能确定到具体日期，无法确定时跳过该事件，不要猜测或补造日期')
            validate_event_prose(item['content'],users)
            participants=item.get('participants') or ([item['person']] if item['person'] else [])
            if not isinstance(participants,list) or not 1<=len(participants)<=100 or any(not isinstance(p,str) or p not in people for p in participants):
                raise ValueError('事件必须关联至少一个真实人物')
            normalized = normalize_person_references(strip_redundant_event_time(item['content'], item['occurred_at']), users)
            validate_event_participant_mentions(normalized, [people[ref] for ref in participants], users)
            item['participants']=participants
        # Bot claims alone must not become facts about other people.
        if not any(sources[r]['message_role'] == 'user' or sources[r]['source'] == 'conversation_summary' for r in refs):
            raise ValueError('长期记忆必须有用户原文或摘要依据')
        resolved_sharing(item,[])
    return args['entries']


async def daily_once(repo, inference, now, *, window=None):
    job = snapshot(repo, now(), window=window)
    if job is None:
        return False
    rows = job['rows']
    needs_diary = window is not None and not repo.has_diary(job['day'])
    if not rows and not needs_diary:
        return False
    source_ids = {row['id'] for row in rows}
    start, end = (datetime.fromisoformat(job[key]) for key in ('start', 'end'))
    with repo._connect() as db:
        db.execute('BEGIN')
        summary_plans = repo.daily_summary_plans(db, rows, start, end)
    session_ids=sorted({r['session_id'] for r in rows})
    session='daily:'+job['day']
    users = repo.users()
    people = {person_ref(u['id']): u['id'] for u in users}
    identifiers = [i['external_id'] for u in users for i in u['identities']]
    redact = repo.qq_group_redactor()
    def scrub(text, limit=8000):
        return safe_output(redact(text), identifiers, limit=limit)

    sessions={sid:{'ref':'conversation-'+str(i+1),'group':repo.qq_group_for_session(sid)} for i,sid in enumerate(session_ids)}
    token = current_run.set(uuid.uuid4().hex)
    repo.event('bot.run_started', {'session': session, 'session_ids':session_ids,'period_start':job['start'],'period_end':job['end'],
        'trigger_kind': 'daily_memory', 'long_term_tool': TOOL['function']['name'], 'message_count': len(rows),
        'message_ids': [r['id'] for r in rows]}, now())
    if rows:
        repo.event('bot.triggered', {'message_id': rows[0]['id'], 'message_version': rows[0]['version']}, now())
    phase = 'remember' if rows else 'write_diary'
    try:
        # This is internal maintenance across every source. Sharing is resolved
        # separately for each extracted entry; no messages are sent to a channel.
        with repo._connect() as db:
            db.execute('BEGIN')
            existing=[dict(r) for r in db.execute("""SELECT m.id,m.content,m.category,m.visibility,m.session_id,
                e.occurred_at,k.title,e.access_groups_json event_groups,k.access_groups_json knowledge_groups
                FROM memories m LEFT JOIN event_records e ON e.id=m.id LEFT JOIN knowledge_records k ON k.id=m.id
                WHERE m.kind='long' AND m.status='approved' AND m.deleted_at IS NULL""")] if rows else []
            existing_events = [dict(row) for row in db.execute("""SELECT e.*,
                (m.source='daily_memory' AND NOT EXISTS (
                    SELECT 1 FROM events a WHERE a.type='event.saved'
                    AND json_extract(a.content_json,'$.id')=e.id
                    AND json_extract(a.content_json,'$.manual')=1)) AS can_update
                FROM event_records e JOIN memory_ids m ON m.id=e.id
                WHERE length(e.occurred_at)=10""")] if rows else []
        protected=set(repo.get_setting('protected_knowledge_ids',[]))
        payload = {'date':job['day'],'period':{'start':job['start'],'end':job['end']},
            'sessions':[{'ref':info['ref'],'channel':sid.split(':')[0],'kind':'group' if ':group:' in sid else 'private',
                **prompt_group_info(info['group'] or {}, scrub)} for sid,info in sessions.items()],
            'people':[{'ref':person_ref(u['id']),'names':[scrub(n) for n in u['names']],
                'summary':scrub(render_person_references(u['summary'],users)),
                'groups':u.get('groups',[]),'is_self':u['id']==repo.get_setting('bot_id')} for u in users],
            'existing_long_term':[{'category':m['category'],'content':scrub(render_person_references(m['content'],users),limit=None),
                'title':scrub(m['title']) if m['title'] else m['title'],'occurred_at':m['occurred_at'],'visibility':m['visibility'],
                'access_groups':json.loads(m['event_groups'] or m['knowledge_groups'] or '[]'),
                'protected':m['id'] in protected} for m in existing],
            'current_summaries':[{'session':sessions[sid]['ref'],'time':summary['created_at'],
                'content':scrub(summary['content'],limit=None)} for sid,plan in summary_plans.items() for summary in plan['previous']
                if summary['id'] not in source_ids],
            'records':[{'id':r['id'],'session':sessions[r['session_id']]['ref'],'author':person_ref(r['subject_id'] or 'unknown'),
                'role':r['message_role'],'source':r['source'],'visibility':r['visibility'],
                'source_start_id':r.get('source_start_id'),'source_end_id':r.get('source_end_id'),
                'time':r['created_at'],'content':scrub(r['content'],limit=None),
                'mentions': [{'author_ref':person_ref(uid)} for uid in r.get('mentions',[])],
                  **({'quoted_message': quoted_message_for_prompt(r['quoted_message'], users, repo.get_setting('bot_id'), scrub, now())}
                   if r.get('quoted_message') else {})} for r in rows]}
        entries = []
        event_updates = {}
        if rows:
            messages = [{'role':'system','content':daily_system_prompt(repo)},
                        {'role':'user','content':json.dumps(payload,ensure_ascii=False)}]
            if len(messages[1]['content']) > 200000:
                raise ValueError('长期记忆整理上下文过大，保留任务等待处理')
            for attempt in range(3):
                repo.event('bot.model_requested', {'turn': attempt + 1}, now())
                response = await inference.complete(messages, [TOOL], purpose='daily_memory')
                repo.detail('tool.request',{'tool':'remember','calls':response.get('tool_calls') or []},now())
                try:
                    entries = validate(response, rows, people, users)
                    for entry in entries:
                        entry['_sharing']=resolve_entry_scope(entry,rows,sessions)
                    break
                except (ValueError, KeyError, TypeError) as exc:
                    repo.detail('tool.result',{'tool':'remember','success':False,'error':str(exc)[:300]},now())
                    repo.event('bot.tool_used', {'tool': 'remember', 'success': False}, now())
                    messages.append({'role':'assistant','content':json.dumps({'previous_submission':response.get('tool_calls') or []},ensure_ascii=False)})
                    messages.append({'role':'user','content':DAILY_RETRY.render(repo, error=str(exc)[:300])})
            else:
                raise ValueError('每日长期整理输出无效，未写入')
            entries, event_updates = await confirm_same_day_events(
                repo, inference, now, entries, rows, people, users, sessions, existing_events, scrub)
        paragraphs = {}
        for sid,plan in summary_plans.items():
            phase = 'summarize_conversation'
            # Summaries are fed back to their own channel, so only give each
            # summary call that channel's data, separately from extraction.
            group=sid.startswith(('onebot:group:', 'wechat:group:'))
            visible=lambda records:[r for r in records if not group or r['visibility']!='private']
            scoped={key:visible(records) for key,records in plan.items()}
            paragraphs[sid] = await generate_summary(repo,inference,now,scoped['older'],daily=scoped)
        diary = None
        if needs_diary:
            phase = 'write_diary'
            diary = await generate_diary(repo,inference,now,payload,start,end,scrub)
        with repo._lock, repo._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            saved_items = []
            saved_people = []
            repo.validate_daily_sources(db,rows)
            if repo.daily_summary_plans(db,rows,start,end)!=summary_plans:
                raise ConflictError('每日整理期间频道上下文已变化')
            for entry in entries:
                if any(not db.execute("SELECT 1 FROM memories WHERE id=? AND version=? AND deleted_at IS NULL AND status='approved'", (ref,next(r['version'] for r in rows if r['id']==ref))).fetchone() for ref in entry['evidence_ids']):
                    continue
                content = safe_output(entry['content'].strip(), identifiers)
                if entry['category']=='event':
                    content=normalize_person_references(strip_redundant_event_time(entry['content'].strip(),entry['occurred_at']),users)
                origins=sorted({r['session_id'] for r in rows if r['id'] in entry['evidence_ids']})
                origin=origins[0] if len(origins)==1 else session
                subject = people.get(entry['person'])
                entry_visibility,entry_event_groups=entry['_sharing']
                if entry['category']=='person' and repo.get_setting('unified_person_profiles',False):
                    from app.memory.person_profiles import append_profile_fact
                    saved=append_profile_fact(repo,subject,content,now(),db)
                    if saved:
                        saved_people.append(saved)
                        repo.audit(db,'person.fact_added',{'id':subject,'day':job['day'],'session':origin,'source_sessions':origins,
                            'fact':content,'evidence':[{'id':r['id'],'version':r['version']} for r in rows if r['id'] in entry['evidence_ids']]},now())
                    continue
                # Also deduplicate exact matches independently of model judgment.
                event_people=json.dumps(sorted({people[p] for p in entry.get('participants',[])}))
                if entry['category']=='event':
                    duplicate=db.execute("SELECT 1 FROM event_records WHERE content=? AND occurred_at=? AND subject_id=? AND visibility=? AND access_groups_json=?",
                        (content,entry['occurred_at'],event_people,entry_visibility,json.dumps(entry_event_groups,ensure_ascii=False))).fetchone()
                elif entry['category']=='knowledge':
                    duplicate=db.execute('SELECT 1 FROM knowledge_records WHERE title=? AND content=? AND visibility=? AND access_groups_json=?',
                        (entry['title'],content,entry_visibility,json.dumps(entry_event_groups,ensure_ascii=False))).fetchone()
                else:
                    duplicate=db.execute("SELECT 1 FROM memories WHERE kind='long' AND category=? AND content=? AND subject_id=?",(entry['category'],content,subject)).fetchone()
                if duplicate:
                    continue
                if entry['category']=='event' and db.execute("SELECT 1 FROM events WHERE type='event.deleted' AND json_extract(content_json,'$.snapshot.content')=? AND json_extract(content_json,'$.snapshot.occurred_at')=?",(content,entry['occurred_at'])).fetchone():
                    continue
                source_identity=sorted((r['id'],r['version']) for r in rows if r['id'] in entry['evidence_ids'])
                source_key = hashlib.sha256(json.dumps([origin,source_identity,entry['category'],content,entry.get('occurred_at',''),event_people],ensure_ascii=False).encode()).hexdigest()
                evidence = json.dumps([{'id': r['id'], 'version': r['version']} for r in rows if r['id'] in entry['evidence_ids']])
                value = {'kind': 'long', 'category': entry['category'], 'content': content,
                    'subject_id': subject, 'session_id': origin, 'visibility': entry_visibility if entry['category'] in {'event','knowledge'} else 'session' if len(origins)==1 and all(r['visibility'] != 'private' for r in rows if r['id'] in entry['evidence_ids']) else 'private',
                    'in_profile': entry['category'] == 'person',
                    'source': 'daily_memory', 'source_key': source_key, 'evidence': evidence,
                    'participant_ids': [people[p] for p in entry['participants']] if entry['category']=='event' else None,
                    **({'occurred_at':entry['occurred_at'],'access_groups':entry_event_groups} if entry['category']=='event' else {'title':entry['title'],'related_people':[people[p] for p in entry.get('related_people',[])],'access_groups':entry_event_groups} if entry['category']=='knowledge' else {})}
                if target_id := entry.get('update_event_id'):
                    target = db.execute('SELECT * FROM event_records WHERE id=?', (target_id,)).fetchone()
                    if target is None or event_etag(target) != event_updates[target_id]:
                        raise ConflictError('同日复核期间已有事件已修改')
                    value.update(id=target_id, session_id=target['session_id'])
                    repo.audit(db, 'event.progress_confirmed', {'id':target_id,'previous':dict(target),
                        'evidence':json.loads(evidence)}, now())
                saved=append_extracted_knowledge(repo,value,now(),db) if entry['category']=='knowledge' else repo.save_memory(value,now(),actor='daily_memory',db=db)
                if saved:saved_items.append({'id': saved['id'], 'version': saved['version']})
            if rows:
                repo.mark_daily_sources(db,rows,now())
            saved_summaries = [repo.publish_daily_summary(db,sid,summary_plans[sid],paragraph,end,now())
                               for sid,paragraph in paragraphs.items()]
            image_digest = repo.retain_image(diary.image, diary.image_description, diary.image_kind) if diary and diary.image else None
            diary_saved = bool(diary and repo.save_diary(db,job['day'],payload['period'],diary.content,now(),
                image_digest=image_digest,image_kind=diary.image_kind))
            if rows:
                repo.release_checkpointed_images(db)
        if saved_summaries:
            repo.detail('tool.result',{'tool':'summarize_conversation','success':True,'summary_ids':saved_summaries},now())
            repo.event('bot.tool_used', {'tool':'summarize_conversation','success':True}, now())
        if rows:
            repo.detail('tool.result',{'tool':'remember','success':True,'saved_memories':saved_items,
                'saved_people':saved_people,'processed_sources':[r['id'] for r in rows],'saved_summaries':saved_summaries},now())
            repo.event('bot.tool_used', {'tool': 'remember', 'success': True}, now())
        if diary_saved:
            repo.detail('tool.result',{'tool':'write_diary','success':True,'day':job['day'],
                'characters':len(diary.content),'image_kind':diary.image_kind},now())
            repo.event('bot.tool_used', {'tool':'write_diary','success':True}, now())
        repo.event('bot.run_finished', {'session': session, 'status': 'completed', 'decision': 'long_term', 'saved_memories': saved_items, 'saved_people':saved_people}, now())
    except BaseException as exc:
        repo.detail('tool.result',{'tool':phase,'success':False,'error_type':type(exc).__name__},now())
        repo.event('bot.run_finished', {'session': session, 'status': 'failed', 'reason': type(exc).__name__}, now())
        raise
    finally:
        current_run.reset(token)
    return True


async def nightly_once(repo, inference, now, *, busy=False):
    window = repo.reserve_night(now(), busy=busy)
    if window is None:
        return False
    maintenance_ok = True
    try:
        await asyncio.to_thread(daily_maintenance_once, repo, now(), end=datetime.fromisoformat(window['window_end']))
    except Exception:
        maintenance_ok = False
        log.exception('每日清理和检查失败，稍后重试')
    await daily_once(repo, inference, now, window=window)
    if maintenance_ok:
        repo.complete_night(window['window_end'], now())
    return True


async def daily_loop(repo, inference, now, *, busy):
    while True:
        try:
            await nightly_once(repo, inference, now, busy=busy())
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('每日长期记忆整理失败，保留本次窗口检查点稍后重试')
        await asyncio.sleep(60)
