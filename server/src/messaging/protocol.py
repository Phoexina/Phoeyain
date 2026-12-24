"""Trusted transport envelopes are separate from untrusted message text."""
from datetime import datetime
import base64
import re

SCHEMA='phoeyain.message.v1'
PLATFORMS={'qq':'onebot','wechat':'wechat'}
MAX_FRAME=14_000_000
FORWARDED_QQ_PLACEHOLDER = '1094950020'
VOICE_PENDING = '[语音：等待音频]'
VOICE_PROCESSING = '[语音：转写中]'
VOICE_UPDATE_PREFIX = 'voice:'
MAX_VOICE_BYTES = 2 * 1024 * 1024
SILK_HEADERS = (b'#!SILK_V3', b'\x02#!SILK_V3')


def decode_voice_audio(encoded):
    if not isinstance(encoded, str) or not 0 < len(encoded) <= 4 * ((MAX_VOICE_BYTES + 2) // 3):
        raise ValueError('Invalid voice attachment size')
    audio = base64.b64decode(encoded, validate=True)
    if not 10 <= len(audio) <= MAX_VOICE_BYTES or not audio.startswith(SILK_HEADERS):
        raise ValueError('Invalid SILK voice attachment')
    return audio


def validate_forwarded_messages(entries):
    if not isinstance(entries, list) or len(entries)>80:
        raise ValueError('Invalid forwarded messages')
    total = 0
    for row in entries:
        if not isinstance(row, dict) or set(row)-{'qq_id','name','time','content','depth'}:
            raise ValueError('Invalid forwarded message')
        content, depth = row.get('content'), row.get('depth')
        if not isinstance(content,str) or not 0<len(content)<=2000 or type(depth) is not int or not 0<=depth<=3:
            raise ValueError('Invalid forwarded message body')
        total += len(content)
        if 'name' in row and not display_name(row['name']):
            raise ValueError('Invalid forwarded name')
        if 'qq_id' in row and (not isinstance(row['qq_id'],str) or not re.fullmatch(r'[1-9][0-9]{4,11}',row['qq_id'])
                               or row['qq_id']==FORWARDED_QQ_PLACEHOLDER):
            raise ValueError('Invalid forwarded QQ number')
        if 'time' in row and datetime.fromisoformat(row['time']).tzinfo is None:
            raise ValueError('Invalid forwarded time')
    if total>20000:
        raise ValueError('Forwarded messages too long')


def display_name(value):
    if not isinstance(value, str) or not 0 < len(value) <= 80:
        return ''
    if any(ord(char) < 32 or 127 <= ord(char) <= 159 or char in '\u2028\u2029' for char in value):
        return ''
    return value.strip()


def validate_message(value):
    if not isinstance(value,dict) or value.get('schema')!=SCHEMA or value.get('type')!='message':raise ValueError('Invalid message contract')
    if value.get('platform') not in PLATFORMS:raise ValueError('Unknown messaging platform')
    for field in ('account_id','author_id','channel_id','message_id'):
        item=value.get(field)
        if not isinstance(item,str) or not item or len(item)>200 or any(ord(c)<32 for c in item):raise ValueError('Invalid message identity')
    if value.get('channel_kind') not in {'group','private'}:raise ValueError('Invalid channel kind')
    if value['platform']=='qq':
        if any(not re.fullmatch(r'\d{5,12}',value[k]) for k in ('account_id','author_id','channel_id')):raise ValueError('Invalid QQ identity')
    else:
        if any(not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',value[k]) for k in ('account_id','author_id')):raise ValueError('Invalid WeChat identity')
        if value['channel_kind']=='group' and not re.fullmatch(r'[1-9][0-9]{3,30}@chatroom',value['channel_id']):raise ValueError('Invalid WeChat room')
    when=datetime.fromisoformat(value.get('time',''))
    if when.tzinfo is None:raise ValueError('Message time must include timezone')
    if not isinstance(value.get('content'),str) or len(value['content'])>8000:raise ValueError('Invalid message body')
    mentions=value.get('mentions',[])
    if not isinstance(mentions,list) or len(mentions)>100 or any(not isinstance(v,str) or not v or len(v)>128 for v in mentions):raise ValueError('Invalid mentions')
    if value['platform']=='qq' and any(not re.fullmatch(r'\d{5,12}',v) for v in mentions):raise ValueError('Invalid QQ mention')
    if value['platform']=='wechat' and any(not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',v) for v in mentions):raise ValueError('Invalid WeChat mention')
    if type(value.get('mention_all',False)) is not bool:raise ValueError('Invalid mention-all metadata')
    if 'wechat_server_id' in value:
        server_id = value['wechat_server_id']
        if (value['platform'] != 'wechat' or not isinstance(server_id, str)
                or not re.fullmatch(r'[1-9][0-9]{0,19}', server_id) or int(server_id) >= 2**64):
            raise ValueError('Invalid WeChat server message ID')
    if 'voice_audio' in value:
        if (value['platform'] != 'wechat' or 'wechat_server_id' not in value
                or value['content'] != VOICE_PROCESSING or value.get('images')):
            raise ValueError('Invalid voice message')
        decode_voice_audio(value['voice_audio'])
    if value['message_id'].startswith(VOICE_UPDATE_PREFIX) and (
        'voice_audio' not in value or len(value['message_id']) <= len(VOICE_UPDATE_PREFIX)
    ):
        raise ValueError('Invalid voice update')
    images=value.get('images',[])
    if not isinstance(images,list) or len(images)>10 or any(not isinstance(v,dict) for v in images):raise ValueError('Invalid images')
    quote=value.get('quote')
    if 'forwarded_messages' in value:
        if value['platform']!='qq':raise ValueError('Invalid forwarded platform')
        validate_forwarded_messages(value['forwarded_messages'])
    if quote is not None:
        if not isinstance(quote,dict) or type(quote.get('verified')) is not bool:raise ValueError('Invalid quote')
        if quote['verified']:
            if not isinstance(quote.get('author_id'),str) or not quote['author_id']:raise ValueError('Invalid quote author')
            pattern=r'\d{5,12}' if value['platform']=='qq' else r'[A-Za-z0-9_-]{1,128}'
            if not re.fullmatch(pattern,quote['author_id']):raise ValueError('Invalid quote author identity')
            if not isinstance(quote.get('content'),str) or len(quote['content'])>2000:raise ValueError('Invalid quote body')
            if datetime.fromisoformat(quote.get('time','')).tzinfo is None:raise ValueError('Invalid quote time')
    return value
