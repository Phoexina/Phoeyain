import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from messaging.protocol import FORWARDED_QQ_PLACEHOLDER

from desktop_gateway.normalize import from_onebot,from_wechat,load_qq_faces,qq_parts
from desktop_gateway.unified import Outbox
from desktop_gateway.unified import Gateway
from desktop_gateway.qq_history import catch_up, sync_today
from desktop_gateway.channel_history import SHANGHAI, update_requests
from websockets.asyncio.server import serve
from messaging.protocol import SCHEMA


def message(now,platform='qq',**changes):
    return {'schema':SCHEMA,'type':'message','platform':platform,
        'account_id':'456789012' if platform=='qq' else 'wxid_bird',
        'author_id':'123456789' if platform=='qq' else 'wxid_mom',
        'channel_id':'567890123' if platform=='qq' else '123456789@chatroom','channel_kind':'group',
        'message_id':'100','time':now.isoformat(),'content':'正常消息','mentions':[],
        'mention_all':False,'images':[],'quote':None,**changes}


def test_new_qq_channel_sync_uses_the_previous_24_hours_and_waits_for_message_acks(tmp_path, now):
    peer='888888888'
    before={'qq_id':'456789012','qq_channels':['567890123'],'qq_contacts':[]}
    after={**before,'qq_contacts':[peer]}
    requests=update_requests(before,after,'qq',now)
    scope,=requests
    assert scope=='qq:456789012:private:'+peer
    assert update_requests({**after,'channel_history_requests':requests}, after, 'qq', now)==requests
    ticket=requests[scope]['id']
    since=requests[scope]['since']
    assert since == int(now.timestamp()) - 86400
    outbox=Outbox(tmp_path/'outbox.db')
    class Adapter:
        account='456789012'
        hub=SimpleNamespace(outbox=outbox,allowed=lambda platform,channel,account,kind: channel==peer)
        async def rpc(self, action, params):
            assert action=='get_friend_msg_history' and str(params['user_id'])==peer
            assert params['reverse_order'] and params['message_id']==0
            return {'messages':[{'message_type':'private','user_id':peer,'message_id':index+1,'time':sent}
                                for index,sent in enumerate([since-1,since,since+86399,since+86400])]}
        async def accept_message(self, row, history_sync):
            outbox.put(message(now, channel_kind='private',channel_id=peer,author_id=peer,
                               message_id=str(row['message_id']),history_sync=history_sync))
    asyncio.run(sync_today(Adapter(),'private',peer,ticket,since))
    queued=outbox.pending()
    assert [message['message_id'] for message in queued]==['2','3']
    assert outbox.completed_history()==[]
    for value in queued:
        outbox.ack({**value,'accepted':True})
    assert outbox.completed_history()==[(ticket,'qq','456789012','private',peer)]
    outbox.history_ack(ticket)
    assert outbox.completed_history()==[]


def test_forwarded_nodes_keep_verified_candidates_and_original_nicknames(now):
    def text(content):
        return {'type':'text','data':{'text':content}}

    params = []
    async def read(ref):
        params.append(ref)
        if ref=='bundle':
            return {'messages':[
                {'sender':{'user_id':234567890},'time':now.timestamp(),'message':[text('原始消息')]},
                {'user_id':int(FORWARDED_QQ_PLACEHOLDER),'sender':{'user_id':int(FORWARDED_QQ_PLACEHOLDER),'nickname':'原署名'},
                 'message':[{'type':'at','data':{'qq':'456789012'}},{'type':'forward','data':{'id':'nested'}}]},
            ]}
        return {'messages':[{'sender':{'nickname':'另一位'},'message':[text('嵌套消息')]}]}
    async def no_quote(*args):
        pytest.fail('Forward nodes must not request quote access')
    card={'app':'com.tencent.multimsg','meta':{'detail':{'resid':'bundle'}}}
    event={'post_type':'message','message_type':'group','message_id':25,'self_id':456789012,
           'user_id':123456789,'group_id':567890123,'time':now.timestamp(),
           'message':[{'type':'json','data':{'data':json.dumps(card)}}]}
    value=asyncio.run(from_onebot(event,'456789012',no_quote,read_forward=read))
    assert value['content']=='[QQ 合并转发]' and value['mentions']==[]
    assert value['author_id']=='123456789' and params==['bundle','nested']
    first,second,third=value['forwarded_messages']
    assert first['qq_id']=='234567890' and first['content']=='原始消息' and first['time']
    assert second['name']=='原署名' and 'qq_id' not in second
    assert third=={'name':'另一位','content':'嵌套消息','depth':1}


def test_native_adapters_produce_identical_contract_and_verified_quote(now):
    async def rpc(action,params):
        return {'message_type':'group','group_id':567890123,'message_id':99,'user_id':234567890,
            'time':now.timestamp(),'message':[{'type':'text','data':{'text':'原文'}}]}
    qq={'post_type':'message','self_id':456789012,'message_type':'group','group_id':567890123,
        'message_id':100,'user_id':123456789,'time':now.timestamp(),'sender':{'card':'群里的名字','nickname':'QQ昵称'},'message':[
            {'type':'reply','data':{'id':'99'}},{'type':'at','data':{'qq':'234567890'}},
            {'type':'image','data':{'url':'https://gchat.qpic.cn/photo'}}]}
    a=asyncio.run(from_onebot(qq,'456789012',rpc))
    b=from_wechat({'is_group':True,'session_id':'123456789@chatroom','local_id':'shard:1',
        'sender_id':'wxid_mom','sender_name':'微信昵称','time':now.timestamp(),'content':'hi','mentions':['wxid_dad'],'images':[]},'wxid_bird')
    assert set(a)==set(b)
    assert a['author_name']=='群里的名字' and b['author_name']=='微信昵称'
    assert a['quote']['verified'] and a['quote']['author_id']=='234567890'
    assert a['mentions']==['234567890'] and a['images'][0]['url'].endswith('/photo')
    assert qq_parts([{'type':'text','data':{'text':'[CQ:at,qq=234567890]'}}])[1]==[]
    assert qq_parts('&#91;CQ:at,qq=234567890&#93;')[1]==[]




@pytest.mark.parametrize("target", [123456789, 234567890, None])
def test_private_reply_verifies_quoted_own_message_by_recipient(now,target):
    async def rpc(action,params):
        assert action=='get_msg' and params=={'message_id':99}
        return {'message_type':'private','user_id':456789012,'target_id':target,'message_id':99,
                'time':now.timestamp(),'message':[{'type':'text','data':{'text':'示例先前说的话'}}]}
    incoming={'post_type':'message','self_id':456789012,'message_type':'private','user_id':123456789,
              'message_id':100,'time':now.timestamp(),'message':[{'type':'reply','data':{'id':'99'}},
              {'type':'text','data':{'text':'比如呢？'}}]}
    quote=asyncio.run(from_onebot(incoming,'456789012',rpc))['quote']
    assert quote['verified']==(target==123456789)
    if quote['verified']:
        assert quote['author_id']=='456789012' and quote['content']=='示例先前说的话'


def test_outbox_survives_restart_and_acks_only_exact_message(tmp_path,now):
    path=tmp_path/'spool.db';a=message(now);b=message(now,'wechat')
    outbox=Outbox(path);outbox.put(a);outbox.put(a);outbox.put(b)
    assert len(Outbox(path).pending())==2
    outbox.ack({'platform':'qq','channel_id':a['channel_id'],'message_id':a['message_id'],'accepted':True})
    assert outbox.pending()==[b]
    outbox.ack({'platform':'wechat','channel_id':b['channel_id'],'message_id':b['message_id'],'accepted':False})
    assert not outbox.pending()
    with outbox.db() as db:assert db.execute("SELECT 1 FROM inbound").fetchone() is None


def test_qq_system_face_uses_snow_catalog_and_keeps_market_attachments(tmp_path):
    data=tmp_path/'data'
    data.mkdir()
    (data/'sys-face-catalog.json').write_text(json.dumps({'packs':[{'emojis':[
        {'qSid':'317','qDes':'/菜汪'},{'qSid':7,'qDes':'/其他表情'}]}]},ensure_ascii=False),encoding='utf-8')
    faces=load_qq_faces(tmp_path)
    text,_,_,images,_=qq_parts([
        {'type':'face','data':{'id':'317'}}, {'type':'face','data':{'id':12345}},
        {'type':'mface','data':{'url':'https://gchat.qpic.cn/sticker'}},
        {'type':'text','data':{'text':'短期内没希望了'}},
    ],faces)
    assert text=='[QQ 表情：菜汪][QQ 表情 #12345][表情包附件]短期内没希望了'
    assert images==[{'url':'https://gchat.qpic.cn/sticker'}]




def test_live_adapter_normalizes_before_single_uplink_and_routes_commands(tmp_path,now):
    async def run():
        completed=asyncio.Event();observed=[]
        async def qq(socket):
            async for raw in socket:
                value=json.loads(raw);action=value['action']
                if action=='get_login_info':
                    await socket.send(json.dumps({'echo':value['echo'],'status':'ok','retcode':0,'data':{'user_id':456789012}}))
                    await socket.send(json.dumps({'post_type':'message','self_id':456789012,'message_type':'group',
                        'group_id':567890123,'message_id':100,'user_id':123456789,'time':now.timestamp(),
                        'message':[{'type':'at','data':{'qq':'234567890'}},{'type':'reply','data':{'id':'99'}},
                                   {'type':'text','data':{'text':'你好'}}]}))
                elif action=='get_msg':
                    await socket.send(json.dumps({'echo':value['echo'],'status':'ok','retcode':0,'data':{
                        'message_type':'group','group_id':567890123,'message_id':99,'user_id':234567890,
                        'time':now.timestamp(),'message':[{'type':'text','data':{'text':'引用原文'}}]}}))
                elif action=='get_status':
                    await socket.send(json.dumps({'echo':value['echo'],'status':'ok','retcode':0,'data':{'online':True,'good':True}}))
                elif action=='get_group_msg_history':
                    assert value['params']=={'group_id':567890123,'message_id':0,'count':50,'reverse_order':True}
                    await socket.send(json.dumps({'echo':value['echo'],'status':'ok','data':{'messages':[]}}))
        async def remote(socket):
            assert socket.request.path=='/channels/desktop'
            assert socket.request.headers['Authorization']=='Bearer remote-secret'
            async for raw in socket:
                value=json.loads(raw);observed.append(value)
                if value['type']=='message':
                    await socket.send(json.dumps({'type':'ack','platform':'qq','channel_id':value['channel_id'],
                        'message_id':value['message_id'],'accepted':True}))
                    await socket.send(json.dumps({'type':'command','platform':'qq','request_id':'qq-health:'+'a'*32,
                        'operation':'health','params':{}}))
                elif value['type']=='result':
                    assert value['success'] and value['data']['online'];completed.set()
        async with serve(qq,'127.0.0.1',0) as qq_server,serve(remote,'127.0.0.1',0) as remote_server:
            path=tmp_path/'desktop.toml'
            path.write_text(f'[server]\nurl="ws://127.0.0.1:{remote_server.sockets[0].getsockname()[1]}"\ntoken="remote-secret"\n'
                f'[qq]\nenabled=true\nurl="ws://127.0.0.1:{qq_server.sockets[0].getsockname()[1]}"\ntoken="local-secret"\nbot_id="456789012"\n')
            (tmp_path/'PhoeyainCli.json').write_text(json.dumps({'version':1,'settings':{'qq_id':'456789012','qq_channels':['567890123']}}))
            hub=Gateway(path);task=asyncio.create_task(hub.run())
            try:
                await asyncio.wait_for(completed.wait(),5)
                delivered=next(v for v in observed if v['type']=='message')
                assert delivered['mentions']==['234567890'] and delivered['quote']['author_id']=='234567890'
                assert not hub.outbox.pending()
            finally:
                task.cancel();await asyncio.gather(task,return_exceptions=True)
    asyncio.run(run())


def test_qq_resends_history_to_the_server_for_deduplication(tmp_path,now):
    async def run():
        stamp=int(datetime.now(timezone.utc).timestamp())-10
        account, group, peer = 456789012, 567890123, 123456789
        received = []
        repeated = []
        history_requests = []
        notifications = asyncio.Queue()
        recovery_batches = asyncio.Queue()
        reconnecting = False

        def row(ident, kind='group'):
            return {'message_type':kind,'group_id':group if kind=='group' else 0,'message_id':ident,
                    'user_id':peer,'time':stamp-(86400 if ident in (99,199) else 0),
                    'message':[{'type':'text','data':{'text':str(ident)}}]}

        async def live(socket,value):
            await socket.send(json.dumps({**value,'post_type':'message','self_id':account}))

        async def qq(socket):
            async for raw in socket:
                request = json.loads(raw)
                action, params = request['action'], request['params']
                if action == 'get_login_info':
                    data = {'user_id':account}
                    if reconnecting:
                        await live(socket,row(100))  # acknowledged before the restart
                        await live(socket,row(102))  # overlaps with history
                        await live(socket,row(888) | {'group_id':999999999})
                    else:
                        await live(socket,row(100))
                        await live(socket,row(200,'private'))
                elif action == 'get_status':
                    data = {'online':True}
                else:
                    history_requests.append((action,params))
                    anchor, count = params['message_id'], params['count']
                    assert params['reverse_order']
                    if action == 'get_group_msg_history':
                        assert params['group_id']==group
                        high = (153 if reconnecting else 99) if anchor==0 else anchor
                        ids = list(range(max(99,high-count+1),high+1))
                        data = {'messages':[row(ident) for ident in ids]}
                    else:
                        assert action=='get_friend_msg_history' and params['user_id']==peer
                        high = (201 if reconnecting else 199) if anchor==0 else anchor
                        ids = list(range(max(199,high-count+1),high+1))
                        data = {'messages':[row(ident,'private') for ident in ids]}
                await socket.send(json.dumps({'echo':request['echo'],'status':'ok','data':data}))

        async def server(socket):
            async for raw in socket:
                value = json.loads(raw)
                if value['type']=='message':
                    ident = value['message_id']
                    if ident in received:
                        repeated.append(ident)
                    else:
                        received.append(ident)
                    await socket.send(json.dumps({**value,'type':'ack','accepted':True}))
                    notifications.put_nowait(None)
                elif value['type']=='recovery_done':
                    recovery_batches.put_nowait(len(received))

        async def wait_for_ack(hub, total):
            while len(received)<total:
                await notifications.get()
            while hub.outbox.pending():
                await asyncio.sleep(.01)

        async with serve(qq,'127.0.0.1',0) as qq_server, serve(server,'127.0.0.1',0) as uplink:
            path = tmp_path/'desktop.toml'
            path.write_text(f'[server]\nurl="ws://127.0.0.1:{uplink.sockets[0].getsockname()[1]}"\ntoken="remote-secret"\n'
                f'[qq]\nenabled=true\nurl="ws://127.0.0.1:{qq_server.sockets[0].getsockname()[1]}"\ntoken="local-secret"\nbot_id="{account}"\n')
            (tmp_path/'PhoeyainCli.json').write_text(json.dumps({'version':1,'settings':{
                'qq_id':str(account),'qq_channels':[str(group)],'qq_contacts':[str(peer)]}}))
            for total in (2,56):
                hub = Gateway(path)
                task = asyncio.create_task(hub.run())
                try:
                    await asyncio.wait_for(wait_for_ack(hub,total),6)
                    batch_total=await asyncio.wait_for(recovery_batches.get(),3)
                    if reconnecting:assert batch_total==total
                    await asyncio.sleep(.3)
                finally:
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
                reconnecting = True
        assert received==['100','200',*(str(ident) for ident in range(101,154)),'201']
        assert {'100','200'} <= set(repeated)
        group_anchors = [params['message_id'] for action,params in history_requests if action=='get_group_msg_history']
        private_anchors = [params['message_id'] for action,params in history_requests if action=='get_friend_msg_history']
        assert 104 in group_anchors and all(anchor in (0,104) for anchor in group_anchors)
        assert private_anchors and all(anchor==0 for anchor in private_anchors)

    asyncio.run(run())


def test_qq_empty_channel_recovers_only_after_its_saved_time_boundary(tmp_path,now):
    outbox = Outbox(tmp_path/'spool.db')
    account, channel = '456789012', '567890123'
    boundary = int(now.timestamp())
    outbox.qq_baseline((account,'group',channel),(None,boundary))
    delivered = []

    async def rpc(action,params):
        assert action=='get_group_msg_history' and params['reverse_order']
        return {'messages':[{'message_type':'group','group_id':int(channel),'user_id':123456789,
            'time':boundary+offset,'message_id':ident} for ident,offset in ((100,-2),(101,0),(102,3))]}

    async def accept(event,*,history):
        assert history and event['post_type']=='message' and event['self_id']==account
        delivered.append(event['message_id'])

    adapter = SimpleNamespace(account=account,rpc=rpc,accept_message=accept,
        hub=SimpleNamespace(outbox=outbox,allowed=lambda *args:True))
    asyncio.run(catch_up(adapter,'group',channel))
    assert delivered==[102]
