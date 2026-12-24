"""Bootstrap history only for channels newly approved by the operator."""
from datetime import datetime, timedelta, timezone
import re
import uuid

from .channel_policy import channel_ids

SHANGHAI = timezone(timedelta(hours=8))


def selections(settings, platform):
    fields = ('qq_channels', 'qq_contacts') if platform == 'qq' else ('wechat_groups', 'wechat_contacts')
    return {(kind, target) for kind, field in zip(('group', 'private'), fields)
            for target in channel_ids(settings.get(field, []), platform, kind)}


def update_requests(before, after, platform, now=None):
    now = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    account = after.get(platform + '_id')
    previous = selections(before, platform) if before.get(platform + '_id') == account else set()
    current = selections(after, platform)
    requests = dict(before.get('channel_history_requests', {}))
    prefix = f'{platform}:{account}:'
    for key in list(requests):
        if key.startswith(prefix) and tuple(key[len(prefix):].split(':', 1)) not in current:
            del requests[key]
    for kind, target in sorted(current - previous):
        requests[prefix + f'{kind}:{target}'] = {
            'id': uuid.uuid4().hex,
            'since': int((now - timedelta(hours=24)).timestamp()),
        }
    return requests


def pending_requests(policy, outbox, platform, account):
    values = policy.settings().get('channel_history_requests', {})
    if not isinstance(values, dict):
        return
    for kind in ('group', 'private'):
        for target in policy.ids(platform, account, kind):
            value = values.get(f'{platform}:{account}:{kind}:{target}')
            if (isinstance(value, dict) and isinstance(value.get('id'), str)
                    and re.fullmatch(r'[0-9a-f]{32}', value['id']) and type(value.get('since')) is int
                    and value['since'] > 0 and not outbox.history_state(value['id'])):
                yield kind, target, value['id'], value['since']


def include_live_message(policy, outbox, message):
    if message.get('history_sync') or not hasattr(policy,'settings'):
        return message
    scope=f"{message['platform']}:{message['account_id']}:{message['channel_kind']}:{message['channel_id']}"
    requests=policy.settings().get('channel_history_requests', {})
    request=requests.get(scope) if isinstance(requests,dict) else None
    if isinstance(request,dict) and type(request.get('since')) is int:
        sent=datetime.fromisoformat(message['time']).timestamp()
        request_id=request.get('id')
        if (isinstance(request_id,str) and re.fullmatch(r'[0-9a-f]{32}',request_id)
                and request['since'] <= sent < request['since']+86400 and not outbox.history_state(request_id)):
            return {**message,'history_sync':request_id}
    return message
