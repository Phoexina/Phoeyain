import asyncio
import json
from types import SimpleNamespace

from desktop_gateway.channel_policy import ChannelPolicy
from desktop_gateway.unified import Gateway
from desktop_gateway.normalize import from_onebot
from messaging.commands import qq_native_command
from messaging.protocol import SCHEMA
from websockets.asyncio.server import serve


def setup(tmp_path):
    config=tmp_path/'desktop.local.toml';config.write_text('[server]\nurl="ws://127.0.0.1:18710"\ntoken="test"\n[qq]\nenabled=false\n[wechat_native]\nenabled=false\n')
    path=tmp_path/'PhoeyainCli.json'
    values={'qq_id':'123456789','qq_channels':['111111111'],'qq_contacts':['222222222'],'wechat_id':'wxid_bot',
            'wechat_groups':'123456789@chatroom','wechat_contacts':['wxid_friend']}
    path.write_text(json.dumps({'version':1,'settings':values}))
    return config,path,values


def message(kind,channel):
    return {'schema':SCHEMA,'type':'message','platform':'qq','account_id':'123456789','author_id':'999999999',
            'channel_kind':kind,'channel_id':channel,'message_id':channel+kind,'time':'2026-11-16T08:00:00+00:00',
            'content':'test','mentions':[],'images':[],'quote':None,'mention_all':False}


def test_policy_is_bound_to_account_kind_and_explicit_selection(tmp_path):
    _,path,_=setup(tmp_path);p=ChannelPolicy(tmp_path)
    assert p.allows('qq','123456789','111111111','group')
    assert p.allows('qq','123456789','222222222','private')
    assert not p.allows('qq','123456789','222222222','group')
    assert not p.allows('qq','123456789','222222222','forged')
    assert not p.allows('qq','123456789','222222222',None)
    assert not p.allows('qq','987654321','111111111','group')
    assert p.allows('wechat','wxid_bot','wxid_friend','private')
    path.write_text('invalid')
    assert not p.ids('qq','123456789')


def test_server_cannot_enumerate_unselected_metadata_or_use_revoked_attachments(tmp_path):
    config,path,values=setup(tmp_path);hub=Gateway(config);sent=[]
    async def send(raw):sent.append(json.loads(raw))
    hub.socket=SimpleNamespace(send=send);hub.accounts={'qq':'123456789','wechat':'wxid_bot'}
    hub.adapters['qq']=SimpleNamespace(image_channels={'old-image':{('group','111111111')}})
    async def run():
        await hub.send({'type':'channels','platform':'wechat','items':[{'id':'123456789@chatroom','name':'visible','kind':'group'},
            {'id':'999999999@chatroom','name':'secret-room','kind':'group'}]})
        await hub.send({'type':'result','platform':'qq','request_id':'x','success':True,'_operation':'list_channels','data':{'items':[
            {'id':'111111111','name':'visible','kind':'group'},{'id':'333333333','name':'secret-room','kind':'group'}]}})
        values['qq_channels']=[];path.write_text(json.dumps({'settings':values}))
        await hub.send({'type':'result','platform':'qq','request_id':'image','success':True,'_operation':'get_image',
            '_image_file':'old-image','data':{'url':'https://secret-image.invalid'}})
        await hub.send({'type':'result','platform':'qq','request_id':'quote','success':True,'_operation':'get_quote',
            '_channel_id':'111111111','data':{'message':'secret-quote'}})
        calls=[]
        async def command(value):calls.append(value)
        hub.adapters['qq'].command=command
        await hub.command({'platform':'qq','request_id':'blocked','operation':'send_text','params':{'channel_id':'222222222','text':'must not send'}})
        await hub.command({'platform':'qq','request_id':'blocked-members','operation':'list_members',
            'params':{'group_id':222222222,'channel_kind':'private'}})
        assert not calls
    asyncio.run(run())
    assert 'secret-' not in json.dumps(sent)
    assert all(not key.startswith('_') for value in sent for key in value)
    assert sent[2]['success'] is False and sent[3]['success'] is False


def test_unselected_messages_never_reach_uplink_even_from_old_outbox(tmp_path):
    config,path,_=setup(tmp_path)
    async def run():
        frames=[];ready=asyncio.Event()
        async def remote(socket):
            async for raw in socket:
                value=json.loads(raw);frames.append(value)
                if value.get('type')=='message':
                    await socket.send(json.dumps({'type':'ack',**{k:value[k] for k in ('platform','channel_id','message_id')},'accepted':True}))
                    if len([v for v in frames if v.get('type')=='message'])==2:ready.set()
        async with serve(remote,'127.0.0.1',0) as server:
            port=server.sockets[0].getsockname()[1]
            config.write_text(config.read_text().replace('18710',str(port)))
            hub=Gateway(config);hub.accounts['qq']='123456789'
            await hub.message(message('group','333333333'))
            assert not hub.outbox.pending()
            hub.outbox.put(message('group','333333333'))  # queued by an earlier unrestricted runtime
            await hub.message(message('group','111111111'));await hub.message(message('private','222222222'))
            task=asyncio.create_task(hub.uplink())
            try:
                await asyncio.wait_for(ready.wait(),4)
                assert {v['channel_id'] for v in frames if v.get('type')=='message'}=={'111111111','222222222'}
            finally:task.cancel();await asyncio.gather(task,return_exceptions=True)
    asyncio.run(run())


def test_qq_private_envelope_and_command_keep_peer_kind_separate():
    raw={'post_type':'message','message_type':'private','self_id':123456789,'user_id':222222222,'message_id':10,
         'time':1794816000,'message':[{'type':'text','data':{'text':'hello'}}]}
    value=asyncio.run(from_onebot(raw,'123456789',None))
    assert value['channel_kind']=='private' and value['channel_id']=='222222222'
    command=qq_native_command({'operation':'send_text','request_id':'qq-send:'+'a'*32,
        'params':{'channel_id':'222222222','channel_kind':'private','text':'test'}})
    assert command['action']=='send_private_msg' and command['params']['user_id']==222222222
