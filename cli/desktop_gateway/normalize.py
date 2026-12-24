"""Native QQ/WeChat formats terminate here; they never enter the runtime."""
import html
import asyncio
import json
import re
from datetime import datetime,timezone
from urllib.parse import urlsplit,urlunsplit

from messaging.protocol import SCHEMA, FORWARDED_QQ_PLACEHOLDER, display_name, validate_message

FORWARD_ID = re.compile(r'[A-Za-z0-9_+/.=:-]{1,512}')
FORWARD_LIMIT = 80
FORWARD_TEXT_LIMIT = 20000


def forward_segment(part):
    data = part.get('data', {})
    if part.get('type') == 'forward':
        ref = data.get('id')
    elif part.get('type') == 'json':
        card = data.get('data')
        try:
            if isinstance(card, str) and len(card) <= 32000:
                card = json.loads(card)
            if not isinstance(card, dict) or card.get('app') != 'com.tencent.multimsg':
                return False, ''
            ref = card['meta']['detail']['resid']
        except (KeyError, TypeError, ValueError):
            return False, ''
    else:
        return False, ''
    return True, ref if isinstance(ref, str) and FORWARD_ID.fullmatch(ref) else ''


async def read_forwarded_messages(message, fetch, face_names):
    entries, fetched = [], {}
    remaining = FORWARD_TEXT_LIMIT

    def append(content, depth, **fields):
        nonlocal remaining
        if remaining and len(entries) < FORWARD_LIMIT:
            content = content[:min(2000, remaining)]
            entries.append({'content': content, 'depth': depth, **fields})
            remaining -= len(content)

    async def expand(ref, depth, ancestors):
        if depth > 3 or ref in ancestors or (ref not in fetched and len(fetched) >= 8):
            append('[部分转发内容未展开]', min(depth, 3))
            return
        if not ref or fetch is None:
            append('[转发原文暂不可用]', depth)
            return
        if ref not in fetched:
            try:
                result = await fetch(ref)
                fetched[ref] = result.get('messages', []) if isinstance(result, dict) else []
            except (ValueError, KeyError, TypeError, TimeoutError, RuntimeError):
                fetched[ref] = []
        nodes = fetched[ref]
        if not isinstance(nodes, list) or not nodes:
            append('[转发原文暂不可用]', depth)
            return
        for row in nodes:
            if not remaining or len(entries) >= FORWARD_LIMIT:
                return
            if not isinstance(row, dict):
                continue
            sender = row.get('sender')
            sender = sender if isinstance(sender, dict) else {}
            raw_id, sender_id = str(row.get('user_id') or ''), str(sender.get('user_id') or '')
            qq = sender_id or raw_id
            fields = {}
            if (re.fullmatch(r'[1-9][0-9]{4,11}', qq) and qq != FORWARDED_QQ_PLACEHOLDER
                    and (not raw_id or not sender_id or raw_id == sender_id)):
                fields['qq_id'] = qq
            if name := display_name(sender.get('card')) or display_name(sender.get('nickname')):
                fields['name'] = name
            try:
                if row.get('time'):
                    fields['time'] = native_time(row['time'])
                parts = cq_segments(row.get('message', row.get('content', [])))
                text = qq_parts(parts, face_names)[0]
                nested = [child for part in parts for matched, child in [forward_segment(part)] if matched]
            except (TypeError, ValueError, OSError, OverflowError):
                continue
            append(text.strip() or '[消息附件]', depth, **fields)
            for child in nested:
                await expand(child, depth + 1, ancestors | {ref})

    try:
        async with asyncio.timeout(12):
            for part in cq_segments(message):
                matched, ref = forward_segment(part)
                if matched:
                    await expand(ref, 0, set())
    except TimeoutError:
        append('[部分转发内容读取超时]', 0)
    return entries


def native_time(value):
    return datetime.fromtimestamp(float(value),timezone.utc).isoformat()


def cq_segments(value):
    if isinstance(value,list):return value
    if not isinstance(value,str):raise ValueError('Invalid native QQ segments')
    result=[];position=0
    for match in re.finditer(r'\[CQ:([a-zA-Z_]+)([^\]]*)\]',value):
        if match.start()>position:result.append({'type':'text','data':{'text':html.unescape(value[position:match.start()])}})
        fields={}
        for pair in match[2].lstrip(',').split(','):
            if '=' in pair:
                key,data=pair.split('=',1);fields[key]=html.unescape(data)
        result.append({'type':match[1],'data':fields});position=match.end()
    if position<len(value):result.append({'type':'text','data':{'text':html.unescape(value[position:])}})
    return result


def share_card(value):
    if isinstance(value,str):
        if len(value)>32000:return '[分享卡片]'
        try:value=json.loads(value)
        except ValueError:return '[分享卡片]'
    news=value.get('meta',{}).get('news',{}) if isinstance(value,dict) and isinstance(value.get('meta',{}),dict) else {}
    if not isinstance(news,dict):return '[分享卡片]'
    fields=['[分享卡片]']
    for key in ('tag','title','desc'):
        item=news.get(key)
        if isinstance(item,str) and item.strip():fields.append(' '.join(item[:400].split()))
    link=news.get('jumpUrl')
    if isinstance(link,str):
        try:
            url=urlsplit(link)
            if url.scheme in {'http','https'} and url.hostname and not url.username and not url.password:fields.append(urlunsplit((url.scheme,url.netloc,url.path,'','')))
        except ValueError:pass
    return ' '.join(fields)


def load_qq_faces(snow_directory):
    catalog = snow_directory / 'data' / 'sys-face-catalog.json'
    try:
        if catalog.stat().st_size > 2_000_000:
            return {}
        packs = json.loads(catalog.read_text(encoding='utf-8-sig'))['packs']
        names = {}
        for pack in packs:
            for emoji in pack['emojis']:
                face_id = str(emoji['qSid'])
                label = emoji['qDes'].strip().lstrip('/').strip()
                if re.fullmatch(r'[0-9]{1,6}',face_id) and 1 <= len(label) <= 32 and not re.search(r'[\x00-\x1f\[\]]',label):
                    names.setdefault(face_id,label)
        return names
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def qq_parts(message, face_names=None):
    text=[];mentions=[];images=[];quote_id=None;all_members=False
    for part in cq_segments(message):
        if not isinstance(part,dict) or not isinstance(part.get('data',{}),dict):raise ValueError('Invalid QQ segment')
        data=part.get('data',{});kind=part.get('type')
        if kind=='text':text.append(str(data.get('text','')))
        elif kind=='at':
            uid=str(data.get('qq',''))
            if uid=='all':all_members=True
            elif re.fullmatch(r'\d{5,12}',uid):mentions.append(uid)
            text.append('[@提及]')
        elif kind=='reply':
            if quote_id is None and re.fullmatch(r'-?\d{1,19}',str(data.get('id',''))):quote_id=int(data['id'])
        elif kind=='image':
            images.append({k:v for k,v in data.items() if k in {'url','file','file_id'} and isinstance(v,str)})
            text.append('[图片附件]')
        elif kind in {'forward','json'}:
            text.append('[QQ 合并转发]' if forward_segment(part)[0] else share_card(data.get('data')))
        elif kind=='face':
            face_id = str(data.get('id',''))
            name = (face_names or {}).get(face_id)
            if name:text.append(f'[QQ 表情：{name}]')
            elif re.fullmatch(r'[0-9]{1,6}',face_id):text.append(f'[QQ 表情 #{face_id}]')
            else:text.append('[QQ 表情]')
        elif kind=='mface':
            text.append('[表情包附件]')
            if isinstance(data.get('url'),str):images.append({'url':data['url']})
        else:text.append('[消息附件]')
    return ''.join(text),list(dict.fromkeys(mentions)),all_members,images,quote_id


def qq_message_channel(value, account):
    kind = value.get('message_type')
    if kind == 'group':
        return str(value.get('group_id', ''))
    if kind == 'private':
        if str(value.get('user_id', '')) == account:
            return str(value.get('target_id') or '')
        recipient = value.get('target_id')
        if recipient is None or str(recipient) == account:
            return str(value.get('user_id', ''))
    return ''


async def from_onebot(value,account,rpc,face_names=None,*,include_self=False,read_forward=None):
    if value.get('post_type')!='message' or value.get('message_type') not in {'group','private'}:return None
    if str(value.get('self_id'))!=account:raise ValueError('QQ account mismatch')
    sender=str(value.get('user_id',''))
    sender_info = value.get('sender', {})
    if str(sender_info.get('user_id',sender))!=sender:raise ValueError('QQ sender mismatch')
    author_name = display_name(sender_info.get('card')) or display_name(sender_info.get('nickname'))
    if sender==account and not include_self:return None
    private=value['message_type']=='private'
    channel=qq_message_channel(value,account)
    text,mentions,all_members,images,quote_id=qq_parts(value.get('message',[]),face_names)
    forwards = await read_forwarded_messages(value.get('message', []), read_forward, face_names)
    quote=None
    if quote_id is not None:
        quote={'verified':False,'error':'unavailable'}
        try:
            original=await rpc('get_msg',{'message_id':quote_id})
            if (original.get('message_type')==value['message_type'] and qq_message_channel(original,account)==channel
                    and (original.get('self_id') is None or str(original['self_id']) == account)
                    and str(original.get('message_id'))==str(quote_id)):
                author=str(original.get('user_id',''))
                if re.fullmatch(r'\d{5,12}',author):
                    quote={'verified':True,'author_id':author,'time':native_time(original['time']),
                           'content':qq_parts(original.get('message',[]),face_names)[0][:2000]}
        except (ValueError,KeyError,TimeoutError,RuntimeError):pass
    return validate_message({'schema':SCHEMA,'type':'message','platform':'qq','account_id':account,
        'channel_kind':'private' if private else 'group','channel_id':channel,'message_id':str(value['message_id']),
        'author_id':sender,'time':native_time(value['time']),'content':text,'mentions':mentions,
        **({'author_name': author_name} if author_name else {}),
        'mention_all':all_members,'images':images,'quote':quote,
        **({'forwarded_messages': forwards} if forwards else {})})


def from_wechat(value,account):
    author_name = display_name(value.get('sender_name'))
    return validate_message({'schema':SCHEMA,'type':'message','platform':'wechat','account_id':account,
        'channel_kind':'group' if value['is_group'] else 'private','channel_id':value['session_id'],
        'message_id':value['local_id'],'author_id':value['sender_id'],'time':native_time(value['time']),
        'content':value['content'],'mentions':value.get('mentions',[]),'mention_all':value.get('mention_all',False),
        **({'author_name': author_name} if author_name else {}),
        'images':value.get('images',[]),'quote':value.get('quote'),
        **{field: value[field] for field in ('wechat_server_id','voice_audio') if field in value}})
