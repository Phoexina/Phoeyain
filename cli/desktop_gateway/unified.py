"""One local gateway process and authenticated uplink for all desktop adapters."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
import sqlite3
import time
import tomllib
import uuid

from websockets.asyncio.client import connect
from messaging.commands import qq_native_command
from messaging.protocol import validate_message,MAX_FRAME
from .gateway import Link,inbound,outbound,validate_url
from .normalize import from_onebot,from_wechat,load_qq_faces,qq_parts,qq_message_channel
from .qq_history import qq_position, recover_recent, sync_today
from .channel_history import pending_requests, include_live_message
from .connection_preferences import ConnectionPreferences

LOG=logging.getLogger('phoeyain.gateway')


class Outbox:
    def __init__(self,path):
        self.path=path;path.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS inbound (platform TEXT,channel_id TEXT,message_id TEXT,payload TEXT,state TEXT DEFAULT \'pending\',PRIMARY KEY(platform,channel_id,message_id))')
            db.execute('''CREATE TABLE IF NOT EXISTS qq_cursor (account TEXT, kind TEXT, channel TEXT,
                message_id INTEGER, sent_at INTEGER NOT NULL, PRIMARY KEY(account,kind,channel))''')
            db.execute('''CREATE TABLE IF NOT EXISTS channel_history_sync (
                id TEXT PRIMARY KEY, platform TEXT, account TEXT, kind TEXT, channel TEXT, acknowledged INTEGER DEFAULT 0)''')
            db.execute('DROP TABLE IF EXISTS qq_received')
            db.execute('DROP TABLE IF EXISTS inbound_delivered')
            db.execute("DELETE FROM inbound WHERE state='rejected'")
    def db(self):return sqlite3.connect(self.path)
    def put(self,message):
        validate_message(message)
        with self.db() as db:self.enqueue(db,message)
    @staticmethod
    def enqueue(db,message):
        db.execute("""INSERT INTO inbound(platform,channel_id,message_id,payload) VALUES (?,?,?,?)
            ON CONFLICT(platform,channel_id,message_id) DO UPDATE SET payload=excluded.payload
            WHERE inbound.state='pending' AND json_extract(excluded.payload,'$.history_sync') IS NOT NULL""",
            (message['platform'],message['channel_id'],message['message_id'],json.dumps(message)))
    def history_state(self, request_id):
        with self.db() as db:
            return db.execute('SELECT 1 FROM channel_history_sync WHERE id=?',(request_id,)).fetchone()
    def history_ready(self, request_id, platform, account, kind, channel):
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO channel_history_sync(id,platform,account,kind,channel) VALUES (?,?,?,?,?)',
                       (request_id,platform,account,kind,channel))
    def completed_history(self):
        with self.db() as db:
            return db.execute("""SELECT id,platform,account,kind,channel FROM channel_history_sync h
                WHERE acknowledged=0 AND NOT EXISTS
                (SELECT 1 FROM inbound i WHERE i.platform=h.platform AND i.channel_id=h.channel
                 AND i.state='pending' AND json_extract(i.payload,'$.history_sync')=h.id)""").fetchall()
    def history_ack(self, request_id):
        with self.db() as db:
            db.execute('UPDATE channel_history_sync SET acknowledged=1 WHERE id=?',(request_id,))
    def qq_cursor(self,scope):
        with self.db() as db:
            return db.execute('SELECT message_id,sent_at FROM qq_cursor WHERE account=? AND kind=? AND channel=?',scope).fetchone()
    def qq_baseline(self,scope,position):
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO qq_cursor VALUES (?,?,?,?,?)',(*scope,*position))
    def qq_sync_position(self,scope,position):
        with self.db() as db:
            db.execute("""INSERT INTO qq_cursor VALUES (?,?,?,?,?) ON CONFLICT(account,kind,channel)
                DO UPDATE SET message_id=excluded.message_id,sent_at=excluded.sent_at
                WHERE excluded.sent_at>=qq_cursor.sent_at""",(*scope,*position))
    def put_qq(self,scope,position,message,*,advance,history):
        with self.db() as db:
            if message is not None:
                validate_message(message)
                self.enqueue(db,message)
            if advance and (message is not None or history):
                db.execute('''INSERT INTO qq_cursor VALUES (?,?,?,?,?) ON CONFLICT(account,kind,channel)
                    DO UPDATE SET message_id=excluded.message_id,sent_at=excluded.sent_at
                    WHERE ? OR excluded.sent_at>=qq_cursor.sent_at''',(*scope,*position,history))
    def pending(self,platforms=('qq','wechat')):
        with self.db() as db:return [json.loads(r[0]) for r in db.execute(
            "SELECT payload FROM inbound WHERE state='pending' AND platform IN (SELECT value FROM json_each(?)) ORDER BY rowid LIMIT 50",
            (json.dumps(list(platforms)),))]

    def pending_platforms(self):
        with self.db() as db:return {row[0] for row in db.execute("SELECT DISTINCT platform FROM inbound WHERE state='pending'")}
    def queued(self, platform, channel, message_id):
        with self.db() as db:
            return db.execute('SELECT 1 FROM inbound WHERE platform=? AND channel_id=? AND message_id=?',
                              (platform,channel,message_id)).fetchone() is not None
    def ack(self,value):
        key=(value['platform'],value['channel_id'],value['message_id'])
        with self.db() as db:
            db.execute('DELETE FROM inbound WHERE platform=? AND channel_id=? AND message_id=?',key)


class Gateway:
    def __init__(self,config_path):
        self.path=config_path;self.root=config_path.parent
        self.config=tomllib.loads(config_path.read_text(encoding='utf-8-sig'))
        from .channel_policy import ChannelPolicy
        self.policy=ChannelPolicy(self.root,self.config.get('privacy',{}).get('settings_file'))
        selection=self.root/'data'/'qq-account.json'
        if selection.exists():
            import re
            selected=json.loads(selection.read_text(encoding='utf-8'))
            if not isinstance(selected,dict) or not isinstance(selected.get('uin'),str) or not re.fullmatch(r'[1-9][0-9]{4,11}',selected['uin']):raise ValueError('Invalid saved QQ selection')
            self.config.setdefault('qq',{})['bot_id']=selected['uin']
            if type(selected.get('pid')) is int and selected['pid']>0:self.config['qq']['selected_pid']=selected['pid']
        from .configuration import saved_configuration
        configured=saved_configuration(self.root).get('qq')
        if configured:
            import re
            if (not isinstance(configured,dict) or not re.fullmatch(r'[1-9][0-9]{4,11}',str(configured.get('uin','')))
                    or type(configured.get('pid')) is not int or configured['pid']<=0):raise ValueError('Invalid saved QQ configuration')
            self.config.setdefault('qq',{}).update(bot_id=configured['uin'],selected_pid=configured['pid'])
        from .server_settings import configured_address
        self.url=configured_address(config_path)+'/channels/desktop'
        self.token=self.config['server']['token']
        if not isinstance(self.token,str) or not self.token.strip() or any(c in self.token for c in '\r\n'):raise ValueError('Invalid gateway token')
        self.outbox=Outbox(self.root/'data'/'wechat-bridge'/'unified-outbox.db')
        self.socket=None;self.send_lock=asyncio.Lock();self.adapters={};self.accounts={};self.jobs=set()
        self.recovering=set();self.recovery_ready=set()
        self.recovery_rescan={platform:asyncio.Event() for platform in ('qq','wechat')}
        self.status_reporter=None;self.qq_accounts=[];self.snow_managed=False
        self.preferences=ConnectionPreferences(self.root,{'server':True,'snow':bool(self.config.get('qq',{}).get('enabled') and self.config.get('qq',{}).get('snowluma')),'qq':self.config.get('qq',{}).get('enabled'),
                                                        'wechat':self.config.get('wechat_native',{}).get('enabled')})
        if self.preferences.available['snow'] and self.preferences.enabled['snow']!=self.preferences.enabled['qq']:
            value=self.preferences.snapshot()
            self.preferences.update({'retry_seconds':value['retry_seconds'],'enabled':{**value['enabled'],'snow':value['enabled']['qq']}})
        self.retry_events=self.preferences.retries
    def request_connection(self,component):
        return self.preferences.request(component)
    async def reconnect_server(self,address):
        self.url=validate_url(address).rstrip('/')+'/channels/desktop'
        if not self.preferences.enabled['server']:return
        self.report('server','connecting','正在应用连接配置')
        if self.socket is not None:await self.socket.close()
        self.request_connection('server')
    def report(self,component,phase,error=None):
        if phase=='online':self.preferences.manual.discard(component);self.preferences.retries[component].clear()
        if self.status_reporter:self.status_reporter(component,phase,error)
    async def retry_delay(self,component,seconds):
        if hasattr(self,'preferences'):
            await self.preferences.delay(component);return
        event=self.retry_events[component]
        try:await asyncio.wait_for(event.wait(),seconds)
        except TimeoutError:pass
        event.clear()
    async def send(self,value):
        async with self.send_lock:
            if self.socket is None:return False
            if value.get('type')=='message' and not self.allowed(value['platform'],value['channel_id'],value.get('account_id'),value['channel_kind']):return False
            if value.get('type')=='channels':
                value={**value,'items':[v for v in value.get('items',[]) if self.allowed(value['platform'],v['id'],kind=v.get('kind','group'))]}
            if value.get('_operation')=='list_channels':
                value={**value,'data':{'items':[v for v in value.get('data',{}).get('items',[]) if self.allowed(value['platform'],v['id'],kind=v.get('kind','group'))]}}
            if '_channel_id' in value and not self.allowed(value['platform'],value['_channel_id'],kind=value.get('_channel_kind','group')):
                value={**value,'success':False,'error':'Channel not selected','data':{}}
            if value.get('_operation')=='get_image':
                adapter=self.adapters.get('qq');file=value.get('_image_file')
                if not adapter or not any(self.allowed('qq',c,kind=k) for k,c in adapter.image_channels.get(file,set())):
                    value={**value,'success':False,'error':'Channel not selected','data':{}}
            value={k:v for k,v in value.items() if not k.startswith('_')}
            await self.socket.send(json.dumps(value));return True
    def allowed(self,platform,channel,account=None,kind='group'):return self.policy.allows(platform,account or self.accounts.get(platform),channel,kind)
    async def message(self,value):
        if self.allowed(value['platform'],value['channel_id'],value.get('account_id'),value['channel_kind']):
            self.outbox.put(include_live_message(self.policy,self.outbox,value))
    def begin_recovery(self, platform):
        self.recovery_ready.discard(platform)
        self.recovering.add(platform)
        self.recovery_rescan[platform].set()
    async def status(self,platform,connected,account=None):
        previous=self.accounts.get(platform)
        self.accounts[platform]=account if connected else None
        self.report(platform,'online' if connected else 'offline','' if connected else None)
        if self.accounts[platform]==previous:return
        self.recovery_ready.discard(platform)
        if connected:self.begin_recovery(platform)
        else:self.recovering.discard(platform)
        try:await self.send({'type':'adapter_status','platform':platform,'connected':connected,'recovery_batch':True})
        except Exception:pass  # Uplink reconnect will resend the current adapter state.
    def dispatch(self,coro):
        task=asyncio.create_task(coro);self.jobs.add(task)
        def done(finished):
            self.jobs.discard(finished)
            if not finished.cancelled() and finished.exception():LOG.warning('Gateway command result unavailable: %s',type(finished.exception()).__name__)
        task.add_done_callback(done)
    async def command(self,value):
        platform=value.get('platform');rid=value.get('request_id');adapter=self.adapters.get(platform)
        if not isinstance(rid,str) or len(rid)>100:return
        try:
            if not adapter or not self.accounts.get(platform):raise ValueError('Adapter offline')
            if value.get('operation') in {'send_text','list_members'}:
                params=value.get('params',{});channel=params.get('channel_id',params.get('group_id'))
                kind=params.get('channel_kind','group') if platform=='qq' else ('group' if str(channel).endswith('@chatroom') else 'private')
                if value['operation']=='list_members':kind='group'
                if not self.allowed(platform,channel,kind=kind):raise ValueError('Channel not selected')
            await adapter.command(value)
        except Exception as exc:
            await self.send({'type':'result','platform':platform,'request_id':rid,'success':False,'error':type(exc).__name__})
    async def uplink(self):
        while True:
            try:
                self.report('server','connecting')
                async with connect(self.url,additional_headers={'Authorization':'Bearer '+self.token},
                    max_size=MAX_FRAME,ping_interval=20,ping_timeout=20,proxy=None) as socket:
                    self.socket=socket
                    self.recovering={platform for platform,account in self.accounts.items() if account}
                    self.report('server','online','')
                    for platform,account in list(self.accounts.items()):
                        await self.send({'type':'adapter_status','platform':platform,'connected':bool(account),'recovery_batch':True})
                        if account:self.begin_recovery(platform)
                    LOG.info('Unified gateway connected; adapters=%s',','.join(self.adapters))
                    async def sender():
                        sent={}
                        while True:
                            connected={platform for platform,account in self.accounts.items() if account}
                            for message in self.outbox.pending(connected):
                                if not self.allowed(message['platform'],message['channel_id'],message.get('account_id'),message['channel_kind']):
                                    self.outbox.ack({**message,'accepted':True});continue
                                key=(message['platform'],message['channel_id'],message['message_id'])
                                if not self.accounts.get(message['platform']) or time.monotonic()-sent.get(key,0)<15:continue
                                await self.send(message);sent[key]=time.monotonic()
                            for request_id,platform,account,kind,channel in self.outbox.completed_history():
                                if platform not in connected or self.accounts[platform]!=account:continue
                                if not self.allowed(platform,channel,account,kind):
                                    self.outbox.history_ack(request_id);continue
                                if time.monotonic()-sent.get(request_id,0)<15:continue
                                if await self.send({'type':'history_done','platform':platform,'account_id':account,
                                                    'channel_id':channel,'channel_kind':kind,'history_sync':request_id}):
                                    sent[request_id]=time.monotonic()
                            for platform in self.recovering & self.recovery_ready - self.outbox.pending_platforms():
                                if await self.send({'type':'recovery_done','platform':platform}):self.recovering.discard(platform)
                            if len(sent)>2000:sent.clear()
                            await asyncio.sleep(.25)
                    worker=asyncio.create_task(sender())
                    try:
                        async for raw in socket:
                            value=json.loads(raw)
                            if value.get('type')=='ack':self.outbox.ack(value)
                            elif value.get('type')=='history_ack':self.outbox.history_ack(value.get('history_sync'))
                            elif value.get('type')=='command':self.dispatch(self.command(value))
                    finally:
                        worker.cancel();await asyncio.gather(worker,return_exceptions=True)
            except Exception as exc:
                LOG.warning('Unified uplink reconnecting: %s',type(exc).__name__)
                self.report('server','offline','服务端暂未连接，请检查服务端运行状态')
            finally:self.socket=None
            await self.retry_delay('server',30)
    async def managed_connection(self,name,run):
        while True:
            if not self.preferences.enabled[name]:self.report(name,'disabled','连接已关闭')
            await self.preferences.wait_enabled(name)
            active=asyncio.create_task(run());disabled=asyncio.create_task(self.preferences.wait_disabled(name))
            failed=False
            try:
                done,_=await asyncio.wait([active,disabled],return_when=asyncio.FIRST_COMPLETED)
                if active in done:active.result();failed=True
            except asyncio.CancelledError:raise
            except Exception as exc:
                LOG.warning('Connection worker stopped: %s %s',name,type(exc).__name__);failed=True
            finally:
                for task in (active,disabled):task.cancel()
                await asyncio.gather(active,disabled,return_exceptions=True)
            if failed:await self.preferences.delay(name)
    async def snow_monitor(self):
        snow=self.adapters['qq'].snow
        self.snow_managed=True
        while True:
            try:
                value=await snow.ensure_service(lambda phase,message:self.report('snow',phase,message))
                from .desktop_controls import accounts
                self.qq_accounts=accounts(value)
                while True:
                    await asyncio.sleep(15)
                    self.qq_accounts=accounts(await asyncio.to_thread(snow.request,'/api/processes'))
                    self.report('snow','online','')
            except Exception as exc:
                import traceback
                location=' > '.join(f'{frame.name}:{frame.lineno}' for frame in traceback.extract_tb(exc.__traceback__))
                LOG.warning('Snow management probe failed: %s (%s)',type(exc).__name__,location)
                self.report('snow','offline','SnowLuma 管理服务暂未连接')
            await self.retry_delay('snow',30)

    async def run(self):
        qq=self.config.get('qq',{})
        if qq.get('enabled'):
            self.adapters['qq']=QQAdapter(self,qq)
        native=self.config.get('wechat_native',{})
        if native.get('enabled'):
            self.adapters['wechat']=WeChatAdapter(self,(self.root/native['config']).resolve())
        runners={'server':self.uplink,'snow':self.snow_monitor,
                 'qq':lambda:self.adapters['qq'].run(),'wechat':lambda:self.adapters['wechat'].run()}
        tasks=[asyncio.create_task(self.managed_connection(name,run)) for name,run in runners.items()]
        try:
            # wait() doesn't propagate cancellation into children. Cancel each
            # managed transport once in finally, so a second cancellation cannot
            # interrupt its native teardown while it is already draining.
            done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
            for task in done:task.result()
        finally:
            for task in tasks+list(self.jobs):task.cancel()
            await asyncio.gather(*tasks,*self.jobs,return_exceptions=True)
            adapter=self.adapters.get('qq')
            if adapter and adapter.snow and self.snow_managed and self.preferences.enabled['qq']:
                # Native attach/send tasks have drained. Stop only Snow's exact
                # configured node tree, leaving the QQ/WeChat clients running.
                from .snow_process import stop_tree
                try:await asyncio.to_thread(stop_tree,adapter.snow.directory)
                except Exception:LOG.warning('Snow shutdown did not finish; inspect its local process state')


class QQAdapter:
    def __init__(self,hub,config):
        self.hub=hub;self.config=config;self.account=str(config['bot_id']);self.socket=None
        self.pending={};self.lock=asyncio.Lock();self.image_files=set();self.image_channels={};self.quote_ids=set()
        self.history_failed=set();self.face_names={}
        self.link=Link('onebot',hub.url,config['url'],hub.token,config['token'],self.account)
        self.snow=None
        if config.get('snowluma'):
            from .snowluma import SnowLuma
            self.snow=SnowLuma(config['snowluma'],self.account)
            self.snow.preferred_pid=config.get('selected_pid')
    async def attach_snow(self):
        task=asyncio.create_task(self.snow.ensure(lambda phase,message:self.hub.report('qq',phase,message),
            allow_start=self.hub.preferences.enabled.get('snow',False)))
        try:await asyncio.shield(task)
        except asyncio.CancelledError as cancelled:
            # A pending native load must finish before stop/switch is reported
            # drained. It must not attach after the operator has stopped Snow.
            try:await task
            except Exception:pass
            raise cancelled

    async def health(self):
        login=await self.rpc('get_login_info',{})
        state=await self.rpc('get_status',{})
        if str(login.get('user_id'))!=self.account:raise ValueError('QQ account mismatch')
        if state.get('online') is not True:raise ValueError('QQ not online')
        await self.hub.status('qq',True,self.account)
    async def monitor(self):
        while True:
            await self.health()
            await asyncio.sleep(15)
    async def rpc(self,action,params,request_id=None,*,forward_scope=None):
        if not self.socket:raise ValueError('QQ adapter offline')
        namespace={'get_status':'health','get_login_info':'health','get_group_list':'groups','get_group_member_list':'members',
            'get_group_msg_history':'history','get_friend_msg_history':'history',
            'get_image':'image','get_msg':'quote','get_forward_msg':'forward','send_group_msg':'send','send_private_msg':'send'}[action]
        rid=request_id or 'qq-'+namespace+':'+uuid.uuid4().hex
        request={'action':action,'params':params,'echo':rid}
        if not outbound(self.link,request,allow_history=namespace=='history',
                        allow_forward=forward_scope is not None):raise ValueError('Unsupported QQ command')
        if action=='get_image' and params['file'] not in self.image_files:raise ValueError('Unobserved QQ image')
        if action=='get_image' and not any(self.hub.allowed('qq',c,self.account,k) for k,c in self.image_channels.get(params['file'],set())):raise ValueError('Channel not selected')
        if action=='get_msg' and params['message_id'] not in self.quote_ids:raise ValueError('Unobserved QQ quote')
        future=asyncio.get_running_loop().create_future();self.pending[rid]=future
        try:
            async with self.lock:
                if namespace=='forward':
                    account,kind,channel=forward_scope
                    if account!=self.account or not self.hub.allowed('qq',channel,account,kind):
                        raise ValueError('Forward channel not selected')
                if namespace=='history':
                    kind = 'group' if action=='get_group_msg_history' else 'private'
                    if not self.hub.allowed('qq',params['group_id' if kind=='group' else 'user_id'],self.account,kind):
                        raise ValueError('Channel not selected')
                await self.socket.send(json.dumps(request))
            response=await asyncio.wait_for(future,12)
            if response.get('status')!='ok' or response.get('retcode',0)!=0:raise ValueError('QQ operation failed')
            return response.get('data') or {}
        finally:self.pending.pop(rid,None)
    async def accept_message(self,value,*,history=False,history_sync=None):
        kind = value['message_type']
        channel = qq_message_channel(value,self.account)
        if not self.hub.allowed('qq',channel,self.account,kind):return
        position = qq_position(value)
        _,_,_,images,quote = qq_parts(value.get('message',[]))
        for item in images:
            key=item.get('file') or item.get('file_id')
            self.image_channels.setdefault(key,set()).add((kind,channel))
        self.image_files.update(v.get('file') or v.get('file_id') for v in images)
        if quote is not None:self.quote_ids.add(quote)
        if len(self.image_files)>4096:self.image_files=set(v.get('file') or v.get('file_id') for v in images)
        if len(self.image_channels)>4096:self.image_channels={k:v for k,v in self.image_channels.items() if k in self.image_files}
        if len(self.quote_ids)>4096:self.quote_ids={quote} if quote is not None else set()
        account = self.account
        async def read_forward(ref):
            return await self.rpc('get_forward_msg',{'id':ref},forward_scope=(account,kind,channel))
        message = await from_onebot(value,account,self.rpc,self.face_names,include_self=bool(history_sync),
                                    read_forward=read_forward)
        if self.hub.allowed('qq',channel,self.account,kind):
            if history_sync:
                if message and (message['content'].strip() or message.get('quote')):
                    self.hub.outbox.put({**message,'history_sync':history_sync})
            else:
                if message:
                    message=include_live_message(self.hub.policy,self.hub.outbox,message)
                self.hub.outbox.put_qq((self.account,kind,channel),position,message,
                                      advance=history or (kind,channel) not in self.history_failed,history=history)

    async def recover_history(self):
        self.history_failed.clear()
        until=int(time.time())+1
        selected_today={(kind,target) for kind,target,_,_ in pending_requests(self.hub.policy,self.hub.outbox,'qq',self.account)} if hasattr(self.hub.policy,'settings') else set()
        for kind in ('group','private'):
            for channel in self.hub.policy.ids('qq',self.account,kind):
                if (kind,channel) in selected_today:continue
                try:
                    await recover_recent(self,kind,channel,until)
                except (ValueError,KeyError,TypeError,TimeoutError) as exc:
                    self.history_failed.add((kind,channel))
                    LOG.warning('QQ history recovery deferred for an authorized %s channel: %s',kind,type(exc).__name__)
    async def command(self,value):
        native=qq_native_command(value)
        data=await self.rpc(native['action'],native['params'],native['echo']);op=value['operation']
        if op=='account':data={'id':str(data.get('user_id',''))}
        elif op=='list_channels':data={'items':[{'id':str(v['group_id']),'name':v['group_name'],'kind':'group'} for v in data if self.hub.allowed('qq',v['group_id'],self.account)]+[
            {'id':v,'name':v,'kind':'private'} for v in self.hub.policy.ids('qq',self.account,'private')]}
        elif op=='list_members':data={'items':[{'id':str(v['user_id'])} for v in data]}
        elif op=='get_quote':
            kind=data.get('message_type');channel=qq_message_channel(data,self.account)
            if not self.hub.allowed('qq',channel,self.account,kind):raise ValueError('Channel not selected')
        context={'_operation':op}
        if op in {'send_text','list_members'}:
            params=value.get('params',{});context.update(_channel_id=params.get('channel_id',params.get('group_id')),_channel_kind=params.get('channel_kind','group'))
        elif op=='get_quote':context.update(_channel_id=channel,_channel_kind=kind)
        elif op=='get_image':context['_image_file']=value.get('params',{}).get('file')
        await self.hub.send({'type':'result','platform':'qq','request_id':value['request_id'],'success':True,'data':data,**context})
    async def run(self):
        while True:
            read_task=None;worker=None;health_task=None
            try:
                # A selection saved while QQ was disabled becomes active as
                # soon as its transport is enabled, without touching a client.
                from .configuration import saved_configuration
                choice=saved_configuration(self.hub.root).get('qq')
                if choice and self.snow and (choice['uin']!=self.account or choice['pid']!=self.snow.preferred_pid):
                    from dataclasses import replace
                    import re
                    if (not re.fullmatch(r'[1-9][0-9]{4,11}',str(choice.get('uin',''))) or type(choice.get('pid')) is not int or choice['pid']<=0):raise ValueError('Invalid QQ selection')
                    self.account=choice['uin'];self.config['bot_id']=self.account;self.hub.config['qq']['bot_id']=self.account
                    self.link=replace(self.link,bot_id=self.account);self.snow.account=self.account;self.snow.preferred_pid=choice['pid']
                    self.image_files.clear();self.quote_ids.clear()
                self.hub.report('qq','connecting')
                if self.snow:
                    await self.attach_snow()
                self.face_names=await asyncio.to_thread(load_qq_faces,self.snow.directory) if self.snow else {}
                async with connect(self.link.local_url,additional_headers={'Authorization':'Bearer '+self.link.local_token},
                    max_size=1_000_000,ping_interval=20,ping_timeout=20,proxy=None) as socket:
                    self.socket=socket;queue=asyncio.Queue(2048)
                    async def reader():
                        async for raw in socket:
                            value=json.loads(raw);future=self.pending.get(value.get('echo'))
                            if future is not None:
                                if not future.done():future.set_result(value)
                            elif inbound(self.link,value):queue.put_nowait(value)
                    read_task=asyncio.create_task(reader())
                    await self.health()
                    health_task=asyncio.create_task(self.monitor())
                    async def normalize():
                        rescan=self.hub.recovery_rescan['qq']
                        next_sync=0
                        while True:
                            if rescan.is_set():
                                rescan.clear()
                                await self.recover_history()
                                if not rescan.is_set():self.hub.recovery_ready.add('qq')
                            if time.monotonic()>=next_sync and hasattr(self.hub.policy,'settings'):
                                for kind,target,request_id,since in pending_requests(self.hub.policy,self.hub.outbox,'qq',self.account):
                                    try:
                                        await sync_today(self,kind,target,request_id,since)
                                    except (ValueError,KeyError,TypeError,TimeoutError) as exc:
                                        LOG.warning('New QQ channel history will retry: %s',type(exc).__name__)
                                next_sync=time.monotonic()+2
                            try:value=await asyncio.wait_for(queue.get(),timeout=1)
                            except TimeoutError:continue
                            try:
                                await self.accept_message(value)
                            except (ValueError,KeyError,TypeError):LOG.warning('Rejected malformed QQ native message')
                    worker=asyncio.create_task(normalize())
                    try:
                        done,_=await asyncio.wait([read_task,worker,health_task],return_when=asyncio.FIRST_COMPLETED)
                        for task in done:task.result()
                    finally:
                        read_task.cancel();worker.cancel();await asyncio.gather(read_task,worker,return_exceptions=True)
            except Exception as exc:
                from .snowluma import SnowError
                LOG.warning('QQ adapter reconnecting: %s',type(exc).__name__)
                self.hub.report('qq','offline',str(exc) if isinstance(exc,SnowError) else 'QQ 暂未连接，请检查 SnowLuma 和登录状态')
            finally:
                for task in (read_task,worker,health_task):
                    if task is not None:task.cancel()
                await asyncio.gather(*(task for task in (read_task,worker,health_task) if task is not None),return_exceptions=True)
                self.socket=None
                for future in self.pending.values():
                    if not future.done():future.set_exception(ValueError('QQ disconnected; send result unknown'))
                await self.hub.status('qq',False)
            await self.hub.retry_delay('qq',30)


class WeChatAdapter:
    def __init__(self,hub,path):
        self.hub=hub;self.path=path;self.queue=None
        from .wechat_accounts import selected
        self.config=selected(path);self.account=self.config['bot_id'];self.operations={}
        self.display_name='';self.channel_names={}
        self.process_id=self.config.get('process_id');self.reconnect_event=asyncio.Event();self.connection_revision=0
    def native_ready(self,pid):self.process_id=pid
    def display_ready(self,identity,groups):
        self.display_name=str(identity.get('nick_name') or '')[:100]
        self.channel_names={row['id']:row['name'] for row in groups}
    async def reconnect_messages(self):
        revision=self.connection_revision
        await self.hub.status('wechat',False)
        self.reconnect_event.set()
        for _ in range(200):
            if self.connection_revision>revision and self.queue is not None:return
            await asyncio.sleep(.1)
        raise TimeoutError('WeChat message connection did not reconnect')
    async def command(self,value):
        if self.queue is None:raise ValueError('WeChat adapter offline')
        op=value['operation'];rid=value['request_id'];params=value.get('params',{})
        if op not in {'list_channels','send_text'}:raise ValueError('Unsupported WeChat command')
        self.operations[rid]=op
        await self.queue.put({'type':'sync_channels' if op=='list_channels' else 'send_text','seq':rid,
            **({'target_id':params['channel_id'],'text':params['text']} if op=='send_text' else {})})
    async def send(self,raw):
        value=json.loads(raw);kind=value.get('type')
        if kind=='message':
            message=from_wechat(value,self.account)
            if value.get('history_sync'):message['history_sync']=value['history_sync']
            await self.hub.message(message)
        elif kind=='recovery_done':self.hub.recovery_ready.add('wechat')
        elif kind=='channel_sync':
            self.channel_names={v['id']:v['name'] for v in value['groups']}
            await self.hub.send({'type':'channels','platform':'wechat','items':[{'id':v['id'],'name':v['name'],'kind':v.get('kind','group'),**({'members':v['members']} if 'members' in v else {})} for v in value['groups']]})
        elif kind=='send_result':
            op=self.operations.pop(value['seq'],None)
            data={'message_id':value.get('server_id')}
            if op=='list_channels':data={'items':[{'id':v['id'],'name':v['name'],'kind':v.get('kind','group'),**({'members':v['members']} if 'members' in v else {})} for v in value.get('groups',[]) if self.hub.allowed('wechat',v['id'],self.account,v.get('kind','group'))]}
            await self.hub.send({'type':'result','platform':'wechat','request_id':value['seq'],
                'success':value.get('success') is True,'error':value.get('error',''),'data':data,'_operation':op})
    def __aiter__(self):return self
    async def __anext__(self):return json.dumps(await self.queue.get())
    @asynccontextmanager
    async def connection(self):
        self.queue=asyncio.Queue(64)
        self.connection_revision+=1
        await self.hub.status('wechat',True,self.account)
        try:yield self
        finally:
            self.queue=None;await self.hub.status('wechat',False)
    async def run(self):
        from .wechat import run
        while True:
            try:
                from .wechat_accounts import selected
                self.config=selected(self.path);self.account=self.config['bot_id']
                self.display_name='';self.channel_names={}
                self.hub.report('wechat','connecting','正在检查微信登录、消息读取和后台发送接口')
                await run(self.path,socket_factory=self.connection,reconnect_event=self.reconnect_event,on_ready=self.native_ready,
                          on_metadata=self.display_ready,history_outbox=self.hub.outbox,
                          recovery_rescan=self.hub.recovery_rescan['wechat'])
            except Exception as exc:
                import traceback
                location=' > '.join(f'{f.name}:{f.lineno}' for f in traceback.extract_tb(exc.__traceback__))
                LOG.warning('WeChat adapter restarting: %s (%s)',type(exc).__name__,location)
                self.hub.report('wechat','offline',f'{type(exc).__name__}: '+str(exc).replace('\r',' ').replace('\n',' ')[:240])
            await self.hub.retry_delay('wechat',30)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',type=Path,default=Path('desktop.local.toml'));parser.add_argument('--check',action='store_true')
    args=parser.parse_args();hub=Gateway(args.config.resolve())
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    if args.check:
        print(json.dumps({'unified':True,'qq':bool(hub.config.get('qq',{}).get('enabled')),
            'wechat':bool(hub.config.get('wechat_native',{}).get('enabled'))}));return
    asyncio.run(hub.run())


if __name__=='__main__':main()
