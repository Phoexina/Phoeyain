"""Durable acceptance while normalized messages wait in the batching queue."""
import json
from datetime import datetime


def initialize(repo):
    with repo._connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS desktop_inbox (event_key TEXT PRIMARY KEY,platform TEXT NOT NULL,payload TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'new')")
        db.execute("CREATE TABLE IF NOT EXISTS desktop_history_markers (request_id TEXT PRIMARY KEY)")
        db.execute("""CREATE TABLE IF NOT EXISTS wechat_message_references (
            channel_id TEXT NOT NULL, server_id TEXT NOT NULL, local_id TEXT NOT NULL,
            sent_at INTEGER NOT NULL, resolved_id TEXT NOT NULL,
            PRIMARY KEY(channel_id,server_id,local_id,sent_at))""")
        db.execute("""CREATE INDEX IF NOT EXISTS wechat_message_references_local
            ON wechat_message_references(channel_id,local_id,sent_at)""")
        db.execute("""CREATE INDEX IF NOT EXISTS wechat_message_references_resolved
            ON wechat_message_references(channel_id,resolved_id)""")


def key(value):return 'desktop-v1:'+value['platform']+':'+value['channel_id']+':'+value['message_id']


def legacy_wechat_id(db, value, sent):
    message_id = value['message_id']
    shard, _, local_id = message_id.rpartition(':')
    if not shard.endswith('.db') or not local_id.isdecimal():
        return message_id
    event_key = key(value)
    existing = db.execute("""SELECT created_at FROM short_term_records WHERE source='conversation' AND source_key=?
        UNION ALL SELECT json_extract(payload,'$.time') FROM desktop_inbox WHERE event_key=? LIMIT 1""",
        (event_key, event_key)).fetchone()
    if existing:
        reused = sent != int(datetime.fromisoformat(existing[0]).timestamp())
    else:
        receipt = db.execute("SELECT created_at FROM channel_receipts WHERE channel='wechat' AND event_id=?",
                             (value['channel_id']+':'+message_id,)).fetchone()
        # An old receipt cannot belong to a message sent well after it was recorded.
        reused = bool(receipt and sent > int(datetime.fromisoformat(receipt[0]).timestamp()) + 60)
    # WeChat allocates its local row IDs independently in each desktop database.
    return f'{message_id}:sent:{sent}' if reused else message_id


def resolve_wechat_id(db, value):
    if value['platform'] != 'wechat':
        return value
    channel, local_id = value['channel_id'], value['message_id']
    sent = int(datetime.fromisoformat(value['time']).timestamp())
    server_id = value.get('wechat_server_id')
    if not server_id:
        refs = db.execute("""SELECT DISTINCT resolved_id FROM wechat_message_references
            WHERE channel_id=? AND local_id=? AND sent_at=? LIMIT 2""", (channel, local_id, sent)).fetchall()
        resolved = refs[0][0] if len(refs) == 1 else legacy_wechat_id(db, value, sent)
        return {**value, 'message_id': resolved}
    ref = db.execute("""SELECT resolved_id FROM wechat_message_references
        WHERE channel_id=? AND server_id=? LIMIT 1""", (channel, server_id)).fetchone()
    if ref:
        resolved = ref[0]
    else:
        legacy = legacy_wechat_id(db, value, sent)
        legacy_key = key({**value, 'message_id': legacy})
        known = db.execute("""SELECT 1 FROM short_term_records WHERE source='conversation' AND source_key=?
            UNION ALL SELECT 1 FROM desktop_inbox WHERE event_key=?
            UNION ALL SELECT 1 FROM channel_receipts WHERE channel='wechat' AND event_id=? LIMIT 1""",
            (legacy_key, legacy_key, channel+':'+legacy)).fetchone()
        bound = db.execute("""SELECT 1 FROM wechat_message_references
            WHERE channel_id=? AND resolved_id=? LIMIT 1""", (channel, legacy)).fetchone()
        resolved = legacy if known and not bound else f'server:{server_id}'
    db.execute('INSERT OR IGNORE INTO wechat_message_references VALUES (?,?,?,?,?)',
               (channel, server_id, local_id, sent, resolved))
    return {**value, 'message_id': resolved}


def stage(repo,value,channel,now):
    with repo._connect() as db:
        db.execute('BEGIN IMMEDIATE')
        value = resolve_wechat_id(db, value)
        event_key = key(value)
        ticket = value.get('history_sync')
        existing = db.execute('SELECT state, payload FROM desktop_inbox WHERE event_key=?', (event_key,)).fetchone()
        if existing is not None:
            if json.loads(existing['payload']).get('history_sync') != ticket:
                return event_key,'duplicate'
            return event_key,existing['state']
        if ticket and db.execute('SELECT 1 FROM desktop_history_markers WHERE request_id=?', (ticket,)).fetchone():
            return event_key,'duplicate'
        fresh = db.execute('INSERT OR IGNORE INTO channel_receipts VALUES (?,?,?)',
            (channel,value['channel_id']+':'+value['message_id'],now.isoformat())).rowcount
        if not fresh:
            return event_key,'duplicate'
        db.execute("INSERT INTO desktop_inbox(event_key,platform,payload,state) VALUES (?,?,?,'claimed')",
            (event_key,value['platform'],json.dumps(value)))
    return event_key,'claimed'


def complete_history_batch(repo, scope):
    request_id, account, kind, channel = scope
    with repo._connect() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('INSERT OR IGNORE INTO desktop_history_markers VALUES (?)', (request_id,))
        db.execute("""UPDATE desktop_inbox SET state='recovery_ready'
            WHERE json_extract(payload,'$.history_sync')=? AND json_extract(payload,'$.account_id')=?
            AND json_extract(payload,'$.channel_kind')=? AND json_extract(payload,'$.channel_id')=?""",
            (request_id, account, kind, channel))


def claimed(repo,event_key):
    with repo._connect() as db:db.execute("UPDATE desktop_inbox SET state='claimed' WHERE event_key=?",(event_key,))


def finish(repo,keys):
    with repo._connect() as db:db.executemany('DELETE FROM desktop_inbox WHERE event_key=?',[(k,) for k in keys if k])


def mark_recovery_ready(repo, values, disconnected_at, recovered_at):
    with repo._connect() as db:
        db.executemany("""UPDATE desktop_inbox SET state='recovery_ready',
            payload=json_set(payload,'$._disconnected_at',?,'$._recovered_at',?) WHERE event_key=? AND state='claimed'""",
            [(disconnected_at, recovered_at, key(value)) for value in values])


def pending(repo,platform,*,ready_only=False):
    sql = 'SELECT payload FROM desktop_inbox WHERE platform=?'
    if ready_only:
        sql += " AND state='recovery_ready'"
    with repo._connect() as db:
        return [json.loads(row[0]) for row in db.execute(sql+' ORDER BY rowid',(platform,))]
