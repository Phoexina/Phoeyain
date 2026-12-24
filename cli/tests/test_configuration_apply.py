"""Configuration transactions and reconnects with fake clients only."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from desktop_gateway.configuration import ConfigurationController,validate_configuration
from desktop_gateway.connection_preferences import ConnectionPreferences


def fake_configuration(tmp_path,monkeypatch):
    root=tmp_path/'profiles'
    for account in ('wxid_test','wxid_other'):(root/account/'db_storage').mkdir(parents=True)
    config=tmp_path/'desktop.local.toml'
    config.write_text('[server]\nurl="ws://127.0.0.1:18710"\ntoken="test-secret"\n'
        '[qq]\nenabled=true\nbot_id="123456789"\n[qq.snowluma]\ndirectory="fake-snow"\n'
        '[wechat_native]\nenabled=true\nconfig="wechat.local.json"\n',encoding='utf-8')
    native={'db_root':str(root),'account':'wxid_test','bot_id':'wxid_test','process_id':22,
            'exe_path':'unused.exe','desktop_config':'desktop.local.toml'}
    (tmp_path/'wechat.local.json').write_text(json.dumps(native),encoding='utf-8')
    monkeypatch.setattr('desktop_gateway.wechat_accounts.instances',lambda _: [22,23])
    monkeypatch.setattr('desktop_gateway.snowluma.SnowLuma.request',lambda *a,**kw:{'list':[{'pid':11,'account':{'uin':'123456789'}}]})
    draft={'server_url':'ws://127.0.0.1:18710','qq':{'uin':'123456789','pid':11},'wechat':{'account':'wxid_test','pid':22}}
    return config,draft


def test_preflight_reuses_current_wechat_session_without_new_attach_check(tmp_path,monkeypatch):
    config,draft=fake_configuration(tmp_path,monkeypatch)
    plan=validate_configuration(config,draft)
    assert plan['wechat']=={'account':'wxid_test','pid':22,'bot_id':'wxid_test'}
    assert not (tmp_path/'data/gateway-configuration.json').exists()


def test_preflight_checks_account_identity_without_consulting_alert_history(tmp_path,monkeypatch):
    config,draft=fake_configuration(tmp_path,monkeypatch)
    monkeypatch.setattr('desktop_gateway.security_health.defender_frida_alerts',lambda: (_ for _ in ()).throw(AssertionError('history must not gate connection')))
    draft['wechat']={'account':'wxid_other','pid':23}
    assert validate_configuration(config,draft)['wechat']['account']=='wxid_other'
    draft['wechat']['pid']=999
    with pytest.raises(ValueError,match='进程已变化'):validate_configuration(config,draft)
    assert not (tmp_path/'data/gateway-configuration.json').exists()


def test_save_keeps_disabled_platform_selections_without_starting_them(tmp_path,monkeypatch):
    from desktop_gateway.configuration import persist_configuration
    config,draft=fake_configuration(tmp_path,monkeypatch)
    previous={**draft,'wechat':{**draft['wechat'],'bot_id':'wxid_test'}}
    persist_configuration(tmp_path,previous)
    def unexpected(*args):raise AssertionError('Disabled platforms must remain untouched')
    monkeypatch.setattr('desktop_gateway.snowluma.SnowLuma.request',unexpected)
    monkeypatch.setattr('desktop_gateway.wechat_accounts.instances',unexpected)
    plan=validate_configuration(config,{'server_url':'wss://example.test','qq':None,'wechat':None},enabled={'qq':False,'wechat':False})
    assert plan['qq']==previous['qq'] and plan['wechat']==previous['wechat']


def test_uniform_save_persists_all_settings_then_refreshes_all_enabled_connections(tmp_path,monkeypatch):
    config,draft=fake_configuration(tmp_path,monkeypatch)
    async def run():
        calls=[];state=SimpleNamespace(value={'components':{k:{'phase':'online'} for k in ('server','qq','wechat')}})
        def persisted():assert (tmp_path/'data/gateway-configuration.json').exists()
        async def server(address):persisted();calls.append('server')
        async def qq_close():persisted();calls.append('qq-close')
        async def wechat_refresh():persisted();calls.append('wechat-refresh')
        async def select(*args):persisted();calls.append('qq-select')
        def request(name):state.value['components'][name]['phase']='online'
        preferences=ConnectionPreferences(tmp_path,dict.fromkeys(('server','qq','snow','wechat'),True))
        hub=SimpleNamespace(root=tmp_path,path=config,preferences=preferences,
            adapters={'qq':SimpleNamespace(socket=SimpleNamespace(close=qq_close),snow=object()),
                      'wechat':SimpleNamespace(account='wxid_test',process_id=22,queue=object(),reconnect_messages=wechat_refresh)},
            reconnect_server=server,request_connection=request,report=lambda name,phase,*args:state.value['components'][name].update(phase=phase))
        desktop=SimpleNamespace(lock=asyncio.Lock(),select_account=select)
        await ConfigurationController(hub,state,desktop).execute({'request_id':'a'*32,'configuration':draft})
        assert state.value['configuration']['phase']=='done'
        assert calls==['server','qq-select','qq-close','wechat-refresh']
        stored=json.loads((tmp_path/'data/gateway-configuration.json').read_text())
        assert stored['qq']==draft['qq'] and stored['wechat']['account']==draft['wechat']['account']
        assert 'test-secret' not in json.dumps(stored)
    asyncio.run(run())


def test_same_account_transport_refresh_keeps_native_sender_and_reader_alive(tmp_path,monkeypatch):
    from desktop_gateway import wechat
    from desktop_gateway.unified import WeChatAdapter
    config=tmp_path/'wechat.local.json';group='123456789@chatroom'
    (tmp_path/'PhoeyainCli.json').write_text(json.dumps({'settings':{'wechat_id':'wxid_test','wechat_groups':group}}),encoding='utf-8')
    config.write_text(json.dumps({'account':'wxid_test','bot_id':'wxid_test','process_id':22,'groups':[group],
        'desktop_config':'desktop.local.toml','exe_path':'unused.exe'}),encoding='utf-8')
    (tmp_path/'desktop.local.toml').write_text('[server]\nurl="ws://127.0.0.1:18710"\ntoken="test"\n',encoding='utf-8')
    calls=[]
    reader=SimpleNamespace(get_self_info=lambda:{'username':'wxid_test','nick_name':'Test Bot'},get_groups=lambda:[{'username':group,'name':'test'}],
        get_messages=lambda *a,**kw:[],get_new_messages=lambda *a,**kw:[])
    class Native:
        def __init__(self,*args):self.alive=True;calls.append('native-open')
        def close(self):self.alive=False;calls.append('native-close')
    monkeypatch.setattr(wechat,'build_reader',lambda *args:reader)
    monkeypatch.setattr(wechat,'NativeSender',Native)
    monkeypatch.setattr('desktop_gateway.wechat_accounts.instances',lambda _: [22])
    monkeypatch.setattr('desktop_gateway.wechat_images.WeChatImages',lambda *a,**kw:None)
    monkeypatch.setattr('desktop_gateway.wechat_originals.WeChatOriginals',lambda *a,**kw:None)
    monkeypatch.setattr('desktop_gateway.wechat_video.WeChatVideos',lambda *a,**kw:None)
    async def run():
        async def status(*args):pass
        async def send(*args):pass
        adapter=WeChatAdapter(SimpleNamespace(status=status,send=send,recovery_ready=set()),config)
        task=asyncio.create_task(wechat.run(config,socket_factory=adapter.connection,
            reconnect_event=adapter.reconnect_event,on_ready=adapter.native_ready,on_metadata=adapter.display_ready))
        try:
            for _ in range(100):
                if adapter.connection_revision==1:break
                await asyncio.sleep(.01)
            assert adapter.connection_revision==1
            assert adapter.display_name=='Test Bot' and adapter.channel_names=={group:'test'}
            await adapter.reconnect_messages()
            assert adapter.connection_revision==2 and adapter.process_id==22
            assert calls==['native-open']
        finally:
            task.cancel();await asyncio.gather(task,return_exceptions=True)
        assert calls==['native-open','native-close']
    asyncio.run(run())


def test_refresh_waits_for_native_send_and_saves_receipt_before_closing_transport(tmp_path):
    import hashlib
    import threading
    from desktop_gateway.wechat import Journal,serve_connection
    group='123456789@chatroom';entered=threading.Event();release=threading.Event();calls=[]
    seq='wechat-send:'+'a'*32;text='isolated fake message'
    class Native:
        alive=True
        def send(self,*args):
            calls.append('send');entered.set();assert release.wait(2)
            return {'success':True,'server_id':'fake-receipt'}
    class Socket:
        delivered=False
        async def send(self,*args):pass
        def __aiter__(self):return self
        async def __anext__(self):
            if self.delivered:await asyncio.Event().wait()
            self.delivered=True
            return json.dumps({'seq':seq,'type':'send_text','target_id':group,'text':text})
    reader=SimpleNamespace(get_groups=lambda:[{'username':group,'name':'test'}],get_new_messages=lambda *a,**kw:[])
    journal=Journal(tmp_path/'send.db');journal.checkpoint(group,{'seq':0,'ids':[]})
    async def run():
        refresh=asyncio.Event()
        task=asyncio.create_task(serve_connection(Socket(),reader,Native(),{'groups':[group],'bot_id':'wxid_test'},
            journal,asyncio.Lock(),reconnect_event=refresh))
        try:
            assert await asyncio.to_thread(entered.wait,1)
            refresh.set();await asyncio.sleep(.02)
            assert not task.done()
            release.set();await asyncio.wait_for(task,2)
        finally:
            release.set();task.cancel();await asyncio.gather(task,return_exceptions=True)
        digest=hashlib.sha256((group+'\0'+text).encode()).hexdigest()
        assert journal.reserve(seq,digest)=={'success':True,'server_id':'fake-receipt'}
        assert calls==['send']
    asyncio.run(run())
def test_scoped_server_reload_does_not_touch_desktop_adapters(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from desktop_gateway.configuration import ConfigurationController

    path=tmp_path/'desktop.local.toml'
    path.write_text('[server]\nurl="ws://127.0.0.1:18710"\ntoken="new-test-token"\n',encoding='utf-8')
    calls=[]
    async def reconnect(address):calls.append(address)
    untouched={'qq':object(),'wechat':object()}
    hub=SimpleNamespace(path=path,config={},token='old-test-token',reconnect_server=reconnect,adapters=dict(untouched))
    status=SimpleNamespace(value={})
    async def run():
        controller=ConfigurationController(hub,status,SimpleNamespace(lock=asyncio.Lock()))
        await controller.apply_section({'section':'server','request_id':'a'*32})
    asyncio.run(run())
    assert status.value['configuration']['phase']=='done'
    assert hub.token=='new-test-token' and calls==['ws://127.0.0.1:18710']
    assert hub.adapters==untouched
