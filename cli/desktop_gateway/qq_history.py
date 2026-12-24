"""Read SnowLuma history using the last accepted message as a per-channel anchor."""
import time


PAGE_SIZE = 50


def qq_position(event):
    raw_id, sent_at = event['message_id'], event['time']
    message_id = int(raw_id)
    if type(raw_id) not in (int, str) or str(message_id) != str(raw_id) or not -(2**31) <= message_id < 2**31 or message_id == 0:
        raise ValueError('Invalid QQ history anchor')
    if type(sent_at) not in (int, float, str) or not 0 < float(sent_at) < 253402300800:
        raise ValueError('Invalid QQ history timestamp')
    return message_id, int(float(sent_at))


async def history_page(adapter, kind, channel, anchor, *, older=False, count=PAGE_SIZE):
    group = kind == 'group'
    response = await adapter.rpc('get_group_msg_history' if group else 'get_friend_msg_history', {
        'group_id' if group else 'user_id': int(channel),
        'message_id': anchor, 'count': count, 'reverse_order': older,
    })
    rows = response.get('messages') if isinstance(response, dict) else None
    if not isinstance(rows, list) or len(rows) > count:
        raise ValueError('Invalid QQ history response')
    result = []
    for row in rows:
        if not isinstance(row, dict) or row.get('message_type') != kind:
            raise ValueError('Unexpected QQ history message kind')
        author = str(row.get('user_id', ''))
        peer = row.get('group_id') if group else row.get('target_id') if author == adapter.account else author
        if str(peer) != channel or str(row.get('self_id', adapter.account)) != adapter.account:
            raise ValueError('QQ history channel mismatch')
        qq_position(row)
        # SnowLuma strips these envelope fields from history API responses.
        result.append({**row, 'post_type': 'message', 'self_id': adapter.account})
    return result


async def since_empty_channel(adapter, kind, channel, since):
    """A previously empty channel has a time boundary until it has its first ID."""
    pages = []
    anchor = 0
    visited = set()
    while adapter.hub.allowed('qq', channel, adapter.account, kind):
        rows = await history_page(adapter, kind, channel, anchor, older=True)
        if not rows:
            break
        new_rows = [row for row in rows if qq_position(row)[0] != anchor]
        pages.append([row for row in new_rows if qq_position(row)[1] > since])
        if len(rows) < PAGE_SIZE or any(qq_position(row)[1] <= since for row in rows) or not new_rows:
            break
        anchor = qq_position(new_rows[0])[0]
        if anchor in visited:
            raise ValueError('QQ history did not advance')
        visited.add(anchor)
    for page in reversed(pages):
        for row in page:
            await adapter.accept_message(row, history=True)


async def history_window(adapter, kind, channel, since, until):
    anchor = 0
    seen = set()
    pages = []
    while adapter.hub.allowed('qq', channel, adapter.account, kind):
        rows = await history_page(adapter, kind, channel, anchor, older=True)
        if not rows:
            break
        new_rows = [row for row in rows if qq_position(row)[0] not in seen]
        pages.append([row for row in new_rows if since <= qq_position(row)[1] < until])
        if len(rows) < PAGE_SIZE or any(qq_position(row)[1] < since for row in rows):
            break
        if not new_rows:
            raise ValueError('QQ history did not advance')
        seen.update(qq_position(row)[0] for row in new_rows)
        anchor = qq_position(new_rows[0])[0]
    return [row for page in reversed(pages) for row in page]


async def sync_today(adapter, kind, channel, request_id, since):
    rows = await history_window(adapter, kind, channel, since, since+86400)
    for row in rows:
        await adapter.accept_message(row, history_sync=request_id)
    if adapter.hub.allowed('qq', channel, adapter.account, kind):
        last = qq_position(rows[-1]) if rows else (None, int(time.time()))
        adapter.hub.outbox.qq_sync_position((adapter.account, kind, channel), last)
        adapter.hub.outbox.history_ready(request_id, 'qq', adapter.account, kind, channel)


async def recover_recent(adapter, kind, channel, until):
    rows = await history_window(adapter, kind, channel, until-86400, until)
    for row in rows:
        await adapter.accept_message(row, history=True)


async def catch_up(adapter, kind, channel):
    if not adapter.hub.allowed('qq', channel, adapter.account, kind):
        return
    outbox = adapter.hub.outbox
    scope = (adapter.account, kind, channel)
    cursor = outbox.qq_cursor(scope)
    if cursor is None:
        started = int(time.time())
        try:
            latest = await history_page(adapter, kind, channel, 0, older=True, count=1)
        except (ValueError, TimeoutError):
            if adapter.hub.allowed('qq', channel, adapter.account, kind):
                outbox.qq_baseline(scope, (None, started))
            raise
        if adapter.hub.allowed('qq', channel, adapter.account, kind):
            outbox.qq_baseline(scope, qq_position(latest[-1]) if latest else (None, started))
        return
    anchor, sent_at = cursor
    if anchor is None:
        await since_empty_channel(adapter, kind, channel, sent_at)
        return
    visited = {anchor}
    while adapter.hub.allowed('qq', channel, adapter.account, kind):
        rows = await history_page(adapter, kind, channel, anchor)
        if not rows:
            raise ValueError('QQ history anchor unavailable')
        new_rows = [row for row in rows if qq_position(row)[0] != anchor]
        if not new_rows:
            return
        next_anchor = qq_position(new_rows[-1])[0]
        if any(qq_position(row)[0] in visited for row in new_rows):
            raise ValueError('QQ history did not advance')
        for row in new_rows:
            await adapter.accept_message(row, history=True)
        visited.update(qq_position(row)[0] for row in new_rows)
        anchor = next_anchor
