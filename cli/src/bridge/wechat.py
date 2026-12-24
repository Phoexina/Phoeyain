"""Outbound authenticated WeChat bridge."""
from __future__ import annotations
import argparse
import asyncio
import base64
import contextlib
import hashlib
import io
import json
import logging
from pathlib import Path
import re
import sqlite3
import time
import tomllib
from websockets.asyncio.client import connect
from .gateway import validate_url
from .wechat_transport import build_reader,find_main_pid,NativeSender,message_body,mention_targets,system_notice
from .wechat_stickers import resolve_sticker
from .wechat_voice import WeChatVoice
from .channel_history import pending_requests
from messaging.protocol import VOICE_PENDING, VOICE_PROCESSING, VOICE_UPDATE_PREFIX

LOG=logging.getLogger('phoeyain.wechat')


class Journal:
    def __init__(self,path):
        self.path=path
        with self.db() as c:
            c.execute('CREATE TABLE IF NOT EXISTS cursors (channel TEXT PRIMARY KEY, value TEXT NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS sends (seq TEXT PRIMARY KEY, digest TEXT NOT NULL, result TEXT)')
            c.execute('CREATE TABLE IF NOT EXISTS deferred_messages (target TEXT NOT NULL,eid TEXT NOT NULL,seq INTEGER NOT NULL,PRIMARY KEY(target,eid))')
            c.execute('CREATE TABLE IF NOT EXISTS deferred_voice (account TEXT, target TEXT, eid TEXT, seq INTEGER, expires INTEGER, PRIMARY KEY(account,target,eid))')
    def db(self):return sqlite3.connect(self.path)
    def cursor(self,target):
        with self.db() as c:row=c.execute('SELECT value FROM cursors WHERE channel=?',(target,)).fetchone()
        return json.loads(row[0]) if row else None
    def checkpoint(self,target,value):
        with self.db() as c:c.execute('INSERT OR REPLACE INTO cursors VALUES (?,?)',(target,json.dumps(value)))
    def defer(self,target,row,cursor):
        with self.db() as c:
            c.execute('INSERT OR IGNORE INTO deferred_messages VALUES (?,?,?)',(target,event_id(row),int(row['sort_seq'])))
            c.execute('INSERT OR REPLACE INTO cursors VALUES (?,?)',(target,json.dumps(cursor)))
    def pending(self):
        with self.db() as c:return c.execute('SELECT target,eid,seq FROM deferred_messages ORDER BY seq LIMIT 20').fetchall()
    def resolved(self,target,eid):
        with self.db() as c:c.execute('DELETE FROM deferred_messages WHERE target=? AND eid=?',(target,eid))
    def defer_voice(self,account,target,row):
        with self.db() as c:
            c.execute('INSERT OR IGNORE INTO deferred_voice VALUES (?,?,?,?,?)',
                      (account,target,event_id(row),int(row['sort_seq']),int(time.time())+300))
    def pending_voice(self,account):
        with self.db() as c:
            c.execute('DELETE FROM deferred_voice WHERE expires<=?',(int(time.time()),))
            return c.execute('SELECT target,eid,seq FROM deferred_voice WHERE account=? ORDER BY expires',
                             (account,)).fetchall()
    def resolve_voice(self,account,target,eid):
        with self.db() as c:
            c.execute('DELETE FROM deferred_voice WHERE account=? AND target=? AND eid=?',(account,target,eid))
    def reserve(self,seq,digest):
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT digest,result FROM sends WHERE seq=?',(seq,)).fetchone()
            if row:
                if row[0]!=digest:raise ValueError('sequence_payload_mismatch')
                return json.loads(row[1]) if row[1] else {'success':False,'error':'previous_attempt_unconfirmed_do_not_retry'}
            c.execute('INSERT INTO sends(seq,digest) VALUES (?,?)',(seq,digest))
        return None
    def complete(self,seq,result):
        with self.db() as c:c.execute('UPDATE sends SET result=? WHERE seq=?',(json.dumps(result),seq))


def event_id(row):return row['shard']+':'+str(row['local_id'])


def remember_member_names(member_names, group_id, members):
    member_names[group_id] = {member['username']: member.get('group_nickname', '') for member in members}


def selected_groups(reader,config,member_names=None):
    if not config['groups']:return []
    found=[{'id':g['username'],'name':g['name'],'kind':'group'} for g in reader.get_groups() if g['username'] in config['groups'] and g['username'].endswith('@chatroom')]
    found.extend({'id':v,'name':reader.get_nickname(v),'kind':'private'} for v in config['groups'] if not v.endswith('@chatroom'))
    if {g['id'] for g in found}!=set(config['groups']):raise RuntimeError('Configured WeChat group not found in account')
    for group in found:
        if group['kind']!='group':continue
        try:
            members = reader.get_group_members(group['id'])
            group['members'] = [m['username'] for m in members]
            if member_names is not None:
                remember_member_names(member_names, group['id'], members)
        except Exception as exc:
            LOG.warning('Group member snapshot unavailable (%s); preserve previous snapshot',type(exc).__name__)
    return found


async def serve_connection(socket,reader,native,config,journal,db_lock,photos=None,videos=None,reconnect_event=None,policy=None,*,recovery_batch=False,history_outbox=None,recovery_rescan=None):
    send_lock=asyncio.Lock()
    async def emit(value):
        async with send_lock:await socket.send(json.dumps(value,ensure_ascii=False))
    async def read(fn,*args):
        async with db_lock:
            return await asyncio.to_thread(fn,*args)
    member_names = {}
    await emit({'type':'channel_sync','groups':await read(selected_groups,reader,config,member_names)})
    voice = WeChatVoice(reader)
    profile = Path(config.get('db_root', '')) / config.get('account', '')

    async def deliver_row(target,row,history_sync=None,*,voice_update=False):
        kind='group' if target.endswith('@chatroom') else 'private'
        if policy is not None and not policy.allows('wechat',config['bot_id'],target,kind):return
        sender=row['sender_username']
        eid=event_id(row)
        if history_outbox is not None and not history_sync and not voice_update and history_outbox.queued('wechat',target,eid):return
        if sender!=config['bot_id'] or history_sync:
            text,mentioned=message_body(row,row.get('source'),config['bot_id'])
            quote=await read(reader.verified_quote,target,row) if hasattr(reader,'verified_quote') else None
            images=[]
            voice_audio=None
            if row.get('type') in {'动画表情', '表情'}:
                images=await asyncio.to_thread(resolve_sticker,row,profile)
            if images:
                images = [{**image, 'native_sticker': True} for image in images]
                text='[表情包附件]'
            if row.get('type')=='语音':
                try:
                    audio=await read(voice.read_audio,target,row)
                except (ImportError,ValueError,OSError,RuntimeError,sqlite3.Error) as exc:
                    LOG.warning('Voice audio unavailable: %s',type(exc).__name__)
                    audio=None
                if audio:
                    voice_audio=base64.b64encode(audio).decode('ascii')
                    text=VOICE_PROCESSING
                elif voice_update:
                    return
                else:
                    text=VOICE_PENDING
                    if row.get('wechat_server_id') and sender!=config['bot_id']:
                        journal.defer_voice(config['bot_id'],target,row)
            if row.get('type')=='图片' and photos is not None:
                photo=None
                try:
                    for attempt in range(3):
                        if attempt:await asyncio.sleep(.5)
                        photo=await read(photos.photo,target,row)
                        if photo and photo['quality']=='cached':break
                except (ValueError,OSError,RuntimeError) as exc:
                    LOG.warning('Photo decode unavailable: %s',type(exc).__name__)
                if photo and photo['quality']=='cached':
                    images=[photo]
                    text='[图片附件]'
                else:
                    text='[图片：暂未取得标准图]'
                    LOG.warning('Standard photo unavailable for configured channel; forwarding attachment marker only')
            if row.get('type')=='视频' and videos is not None:
                try:
                    media=await read(videos.video,target,row)
                    if media:text,images=media
                except (ValueError,OSError,RuntimeError,TimeoutError) as exc:
                    LOG.warning('Video cache unavailable: %s',type(exc).__name__)
                    text='[视频附件；解析失败，未观看视频或识别音频]'
            if text:
                if target.endswith('@chatroom') and sender not in member_names.get(target, {}):
                    try:
                        members = await read(reader.get_group_members, target)
                        remember_member_names(member_names, target, members)
                    except (AttributeError, OSError, RuntimeError, sqlite3.Error, ValueError):
                        pass
                sender_name = member_names.get(target, {}).get(sender, '')
                if not sender_name:
                    try:
                        sender_name = await read(reader.get_nickname, sender)
                    except (AttributeError, OSError, RuntimeError, sqlite3.Error, ValueError):
                        pass  # The nickname may be unavailable while the message is already readable.
                await emit({'type':'message','sender_id':sender,'session_id':target,'is_group':kind=='group',
                    **({'sender_name': sender_name} if sender_name and sender_name != sender else {}),
                    **({'wechat_server_id': row['wechat_server_id']} if row.get('wechat_server_id') else {}),
                    'local_id':VOICE_UPDATE_PREFIX+eid if voice_update else eid,
                    'content':text,'mentioned':mentioned,'time':row['create_time'],
                    **({'voice_audio':voice_audio} if voice_audio else {}),
                    'mentions':mention_targets(row.get('source')),'mention_all':'notify@all' in mention_targets(row.get('source'),include_all=True),
                    'images':images,'quote':quote,**({'history_sync':history_sync} if history_sync else {})})
                if voice_audio:
                    journal.resolve_voice(config['bot_id'],target,eid)

    async def poll():
        synced=time.monotonic();retried=0;history_checked=0;voice_checked=0
        recovering=recovery_batch
        recovery_cutoff=None
        while True:
            if not native.alive:raise RuntimeError('WeChat native session detached')
            pending_today=set()
            if policy is not None:
                targets=policy.ids('wechat',config['bot_id'])
                if set(targets)!=set(config['groups']):
                    for target in targets:
                        if journal.cursor(target) is None:
                            latest=await read(reader.get_messages,target,1)
                            journal.checkpoint(target,{'seq':int(latest[0]['sort_seq']) if latest else 0,'ids':[event_id(latest[0])] if latest else []})
                    await read(native.set_targets,targets)
                    config['groups']=targets
                    await emit({'type':'channel_sync','groups':await read(selected_groups,reader,config,member_names)})
                    synced=time.monotonic()
                requests=list(pending_requests(policy,history_outbox,'wechat',config['bot_id'])) if history_outbox is not None else []
                pending_today={target for _,target,_,_ in requests}
                if requests and time.monotonic()-history_checked>=2:
                    for kind,target,request_id,since in requests:
                        try:
                            rows=await read(reader.get_messages_between,target,since,since+86400)
                            for row in rows:
                                if row.get('sender_username') and not system_notice(row):
                                    await deliver_row(target,row,request_id)
                            if policy.allows('wechat',config['bot_id'],target,kind):
                                if rows:
                                    seq=int(rows[-1]['sort_seq'])
                                    cursor=journal.cursor(target)
                                    ids=[event_id(row) for row in rows if int(row['sort_seq'])==seq]
                                    if cursor is None or seq>=cursor['seq']:
                                        journal.checkpoint(target,{'seq':seq,'ids':list(dict.fromkeys(ids+(cursor['ids'] if cursor and cursor['seq']==seq else [])))})
                                else:
                                    latest=await read(reader.get_messages,target,1)
                                    journal.checkpoint(target,{'seq':int(latest[0]['sort_seq']) if latest else 0,
                                        'ids':[event_id(latest[0])] if latest else []})
                                history_outbox.history_ready(request_id,'wechat',config['bot_id'],kind,target)
                        except (ValueError,KeyError,TypeError,OSError,RuntimeError,sqlite3.Error) as exc:
                            LOG.warning('New WeChat channel history will retry: %s',type(exc).__name__)
                    history_checked=time.monotonic()
            if recovery_rescan is not None and recovery_rescan.is_set():
                recovery_rescan.clear()
                recovering=True
                until=int(time.time())+1
                recovery_cutoff=until-86400
                for target in config['groups']:
                    if target in pending_today:continue
                    rows=await read(reader.get_messages_between,target,recovery_cutoff,until)
                    for row in rows:
                        if row.get('sender_username') and not system_notice(row):
                            await deliver_row(target,row)
            if time.monotonic()-retried>=60:
                for pending_target,pending_id,pending_seq in journal.pending():
                    if pending_target not in config['groups']:continue
                    candidates=await read(reader.get_new_messages,pending_target,max(0,pending_seq-1),500)
                    candidate=next((r for r in candidates if event_id(r)==pending_id),None)
                    if candidate and (candidate.get('sender_username') or system_notice(candidate)):
                        if not system_notice(candidate) and (recovery_cutoff is None or candidate['create_time']>=recovery_cutoff):
                            await deliver_row(pending_target,candidate)
                        journal.resolved(pending_target,pending_id)
                retried=time.monotonic()
            if time.monotonic()-voice_checked>=5:
                for target,eid,seq in journal.pending_voice(config['bot_id']):
                    if target not in config['groups'] or target in pending_today:
                        continue
                    candidates=await read(reader.get_new_messages,target,max(0,seq-1),500)
                    row=next((item for item in candidates if event_id(item)==eid and item.get('sender_username')),None)
                    if row and row.get('type')=='语音':
                        await deliver_row(target,row,voice_update=True)
                voice_checked=time.monotonic()
            caught_up=True
            for target in config['groups']:
                if target in pending_today:continue
                cursor=journal.cursor(target)
                rows=await read(reader.get_new_messages,target,max(0,cursor['seq']-1),500)
                page_start=cursor
                for row in rows:
                    seq=int(row['sort_seq']);eid=event_id(row)
                    if seq<cursor['seq'] or (seq==cursor['seq'] and eid in cursor['ids']):continue
                    sender=row.get('sender_username')
                    following={'seq':seq,'ids':(cursor['ids'] if seq==cursor['seq'] else [])+[eid]}
                    if recovering and recovery_cutoff is not None and row['create_time']<recovery_cutoff:
                        pass
                    elif system_notice(row):
                        LOG.info('Skipped native system notice; continue reading channel')
                    elif not sender:
                        journal.defer(target,row,following)
                        LOG.warning('Sender metadata unresolved; deferred without blocking channel')
                        cursor=following
                        continue
                    else:await deliver_row(target,row)
                    cursor=following
                    journal.checkpoint(target,cursor)
                if len(rows)>=500 and cursor!=page_start:caught_up=False
            if recovering and caught_up and (recovery_rescan is None or not recovery_rescan.is_set()):
                await emit({'type':'recovery_done'})
                recovering=False
                recovery_cutoff=None
            if time.monotonic()-synced>=60:
                await emit({'type':'channel_sync','groups':await read(selected_groups,reader,config,member_names)})
                synced=time.monotonic()
            await asyncio.sleep(1)

    async def commands():
        async for raw in socket:
            value=json.loads(raw)
            seq=value.get('seq')
            if not isinstance(seq,str) or not re.fullmatch(r'wechat-(?:send|sync):[0-9a-f]{32}',seq):
                continue
            if value.get('type')=='sync_channels':
                groups=await read(selected_groups,reader,config,member_names)
                await emit({'type':'send_result','seq':seq,'success':True,'groups':groups})
                continue
            if value.get('type')!='send_text':continue
            target,text=value.get('target_id'),value.get('text')
            kind='group' if str(target).endswith('@chatroom') else 'private'
            if (target not in config['groups'] or (policy is not None and not policy.allows('wechat',config['bot_id'],target,kind))
                    or not isinstance(text,str) or not text.strip() or len(text.encode('utf-8'))>3000):
                await emit({'type':'send_result','seq':seq,'success':False,'error':'invalid_parameters'})
                continue
            digest=hashlib.sha256((target+'\0'+text).encode()).hexdigest()
            try:
                result=journal.reserve(seq,digest)
                if result is None:
                    attempt=asyncio.create_task(read(native.send,target,text))
                    try:result=await asyncio.shield(attempt)
                    except asyncio.CancelledError:
                        # Refreshing the message transport must wait for the
                        # native send and persist its receipt before detaching.
                        try:result=await attempt
                        except Exception:result={'success':False,'error':'native_send_unconfirmed_do_not_retry'}
                        journal.complete(seq,result)
                        raise
                    except Exception as exc:
                        LOG.error('Native send failed: %s',type(exc).__name__)
                        result={'success':False,'error':'native_send_unconfirmed_do_not_retry'}
                    journal.complete(seq,result)
            except ValueError:
                result={'success':False,'error':'sequence_payload_mismatch'}
            await emit({'type':'send_result','seq':seq,**result})

    jobs=[asyncio.create_task(poll()),asyncio.create_task(commands())]
    if reconnect_event is not None:jobs.append(asyncio.create_task(reconnect_event.wait()))
    try:
        done,_=await asyncio.wait(jobs,return_when=asyncio.FIRST_COMPLETED)
        for job in done:job.result()
    finally:
        for job in jobs:job.cancel()
        await asyncio.gather(*jobs,return_exceptions=True)


async def run(config_path,check=False,socket_factory=None,reconnect_event=None,on_ready=None,on_metadata=None,history_outbox=None,recovery_rescan=None):
    from .wechat_accounts import selected
    config=selected(config_path)
    if not isinstance(config.get('groups'),list) or any(not re.fullmatch(r'(?:[1-9][0-9]{3,30}@chatroom|[A-Za-z0-9_-]{1,128})',g) for g in config['groups']):
        raise ValueError('Explicit allowed group IDs are required')
    root=config_path.parent
    desktop=tomllib.loads((root/config['desktop_config']).read_text(encoding='utf-8-sig'))
    from .channel_policy import ChannelPolicy
    policy=ChannelPolicy(root,desktop.get('privacy',{}).get('settings_file'))
    config['groups']=policy.ids('wechat',config['bot_id'])
    url=validate_url(desktop['server']['url']).rstrip('/')+'/channels/wechat'
    token=desktop['server']['token']
    if not isinstance(token,str) or not token.strip() or any(ch in token for ch in '\r\n'):raise ValueError('Invalid channel token')
    work=root/'data'/'wechat-bridge'
    original=json.loads(config_path.read_text(encoding='utf-8'))
    if config['account']!=original['account']:work=work/'accounts'/hashlib.sha256(config['bot_id'].encode()).hexdigest()[:16]
    work.mkdir(parents=True,exist_ok=True)
    from .wechat_accounts import instances
    pids=await asyncio.to_thread(instances,config['exe_path'])
    selected_pid=config.get('process_id')
    if selected_pid not in pids:
        if len(pids)!=1:raise RuntimeError('请在账号页面选择唯一的已登录微信进程')
        selected_pid=pids[0]
    pid=selected_pid
    # Third-party diagnostics are local only and never include secret key values.
    reader=await asyncio.to_thread(build_reader,config,pid,work)
    identity=await asyncio.to_thread(reader.get_self_info)
    if identity.get('username')!=config['bot_id']:raise RuntimeError('Selected WeChat account identity mismatch')
    groups=await asyncio.to_thread(selected_groups,reader,config)
    if on_metadata is not None:on_metadata(identity,groups)
    startup=asyncio.create_task(asyncio.to_thread(NativeSender,config,pid,reader))
    try:
        native=await asyncio.shield(startup)
    except asyncio.CancelledError as cancelled:
        # Never abandon a half-attached native session on a UI restart.
        try:
            native=await startup
            await asyncio.to_thread(native.close)
        except Exception:pass
        raise cancelled
    if on_ready is not None:on_ready(pid)
    native.policy=policy
    from .wechat_images import WeChatImages
    from .wechat_originals import WeChatOriginals
    originals=WeChatOriginals(reader,config,pid,work)
    photos=WeChatImages(reader,config,work,downloader=originals)
    from .wechat_video import WeChatVideos
    videos=WeChatVideos(reader,config)
    try:
        journal=Journal(work/'state.db')
        for target in config['groups']:
            if journal.cursor(target) is None:
                latest=await asyncio.to_thread(reader.get_messages,target,1)
                journal.checkpoint(target,{'seq':int(latest[0]['sort_seq']) if latest else 0,
                    'ids':[event_id(latest[0])] if latest else []})
        if check:
            print(json.dumps({'ready':True,'pid':pid,'groups':groups,'database_keys':len(reader._keys)},ensure_ascii=True));return
        lock=asyncio.Lock();delay=1
        while native.alive:
            try:
                connection=socket_factory() if socket_factory else connect(url,additional_headers={'Authorization':'Bearer '+token},
                    max_size=1_000_000,ping_interval=20,ping_timeout=20)
                async with connection as socket:
                    LOG.info('WeChat bridge connected; %d configured groups',len(groups))
                    delay=1
                    await serve_connection(socket,reader,native,config,journal,lock,photos,videos,reconnect_event,policy,
                                           recovery_batch=socket_factory is not None,history_outbox=history_outbox,
                                           recovery_rescan=recovery_rescan)
                if reconnect_event is not None and reconnect_event.is_set():
                    reconnect_event.clear();continue
            except Exception as exc:
                LOG.warning('Bridge reconnecting: %s',type(exc).__name__)
                if socket_factory is not None:raise
            if not native.alive:break
            await asyncio.sleep(delay);delay=min(delay*2,30)
        raise RuntimeError('WeChat client exited; rebuild native connection')
    finally:
        # Wait for an in-flight native send/receipt to finalize without blocking
        # the event loop or abandoning the native session during teardown.
        await asyncio.to_thread(native.close)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,required=True);parser.add_argument('--check',action='store_true')
    args=parser.parse_args()
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    asyncio.run(run(args.config.resolve(),args.check))

if __name__=='__main__':main()
