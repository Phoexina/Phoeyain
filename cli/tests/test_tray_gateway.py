import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from desktop_gateway.snowluma import SnowLuma, SnowError
from desktop_gateway.tray_worker import DesktopStatus
from desktop_gateway.unified import Gateway


def test_desktop_commands_are_instance_scoped_and_status_has_no_credentials(tmp_path):
    status=DesktopStatus(tmp_path)
    status.report('qq','offline','请先登录 Bot QQ')
    status.save()
    for name,value in [('old',{'instance':'stale','action':'stop'}),('new',{'instance':status.value['instance'],'action':'qq'}),
                       ('bad',{'instance':status.value['instance'],'action':'send_text','text':'不应发送'})]:
        (status.commands/(name+'.json')).write_text(json.dumps(value),encoding='utf-8')
    assert list(status.requests())==['qq']
    assert not list(status.commands.glob('*.json'))
    data=json.loads(status.path.read_text(encoding='utf-8'))
    assert data['components']['qq']['phase']=='offline'
    assert 'token' not in json.dumps(data) and 'password' not in json.dumps(data)


def test_snow_matches_only_verified_account_and_never_attaches_other_qq(tmp_path):
    snow=SnowLuma({'directory':str(tmp_path)},'123456789')
    other={'pid':12,'uin':'987654321','connected':False}
    with pytest.raises(SnowError,match='尚未确认'):snow.bot({'list':[other]})
    bot={'pid':13,'account':{'uin':'123456789'},'uin':'123456789','connected':True,'status':'online'}
    calls=[]
    def request(path,method='GET'):
        calls.append((path,method));return {'list':[other,bot]}
    snow.request=request
    asyncio.run(snow.ensure(lambda *args:None))
    assert all(method=='GET' for _,method in calls)
    with pytest.raises(SnowError):snow.bot({'list':[bot,bot]})


def test_snow_attaches_exact_bot_pid(tmp_path,monkeypatch):
    snow=SnowLuma({'directory':str(tmp_path)},'123456789');calls=[]
    bot={'pid':13,'account':{'uin':'123456789'},'uin':'0','connected':False,'status':'available'}
    conflicting={'pid':14,'account':{'uin':'123456789'},'uin':'987654321','connected':False,'status':'available'}
    def request(path,method='GET'):
        calls.append((path,method))
        if method=='POST':bot.update(connected=True,uin='123456789',status='online');return {}
        return {'list':[bot,conflicting]}
    snow.request=request
    asyncio.run(snow.ensure(lambda *args:None))
    assert [path for path,method in calls if method=='POST']==['/api/processes/13/load']
    with pytest.raises(ValueError):SnowLuma({'directory':str(tmp_path),'api_url':'https://example.com'},'1')


@pytest.mark.parametrize('verified', [{21}, set(), {21, 22}])
def test_snow_reconnects_after_pid_changes_only_with_unique_local_identity(tmp_path, monkeypatch, verified):
    snow = SnowLuma({'directory': str(tmp_path)}, '123456789')
    snow.preferred_pid = 13
    bot = {'pid': 21, 'account': None, 'uin': '', 'status': 'available'}
    unknown = {'pid': 22, 'status': 'available'}
    other = {'pid': 23, 'account': {'uin': '987654321'}}
    posts = []

    def locate(account, candidates):
        assert account == '123456789'
        assert candidates == {21, 22}
        return verified

    def request(path, method='GET'):
        if method == 'POST':
            posts.append(path)
            bot.update(connected=True, uin='123456789', status='online')
        return {'list': [bot, unknown, other]}

    monkeypatch.setattr('desktop_gateway.snowluma.locate_account_processes', locate)
    snow.request = request
    if verified == {21}:
        asyncio.run(snow.ensure(lambda *args: None))
        assert snow.preferred_pid == 21
        assert posts == ['/api/processes/21/load']
    else:
        with pytest.raises(SnowError, match='尚未确认'):
            asyncio.run(snow.ensure(lambda *args: None))
        assert posts == []


def test_local_qq_identity_excludes_shared_account_holder(tmp_path, monkeypatch):
    from desktop_gateway import qq_identity

    for account in ('123456789', '987654321'):
        database = tmp_path / account / 'nt_qq/nt_db/nt_msg.db'
        database.parent.mkdir(parents=True)
        database.touch()
    monkeypatch.setattr(qq_identity.sys, 'platform', 'win32')
    monkeypatch.setattr(qq_identity, 'qq_data_root', lambda: tmp_path)
    monkeypatch.setattr(qq_identity, 'database_holders',
                        lambda path: {21, 22} if path.parts[-4] == '123456789' else {22, 23})
    assert qq_identity.locate_account_processes('123456789', {21, 22, 23}) == {21}


def test_manual_retry_interrupts_backoff_without_replaying_messages():
    async def run():
        stub=SimpleNamespace(retry_events={'qq':asyncio.Event()})
        stub.retry_events['qq'].set()
        await asyncio.wait_for(Gateway.retry_delay(stub,'qq',30),.2)
        assert not stub.retry_events['qq'].is_set()
    asyncio.run(run())


def test_native_sender_close_keeps_code_resident_before_detach():
    import threading
    from desktop_gateway.wechat_transport import NativeSender
    calls=[]
    sender=NativeSender.__new__(NativeSender)
    sender.lock=threading.Lock();sender.alive=True
    sender.agent=SimpleNamespace(eternalize=lambda:calls.append('resident'))
    sender.session=SimpleNamespace(detach=lambda:calls.append('detach'))
    sender.close();sender.close()
    assert calls==['resident','detach']


def test_native_close_waits_until_current_send_has_finished():
    import threading
    from desktop_gateway.wechat_transport import NativeSender
    calls=[];entered=threading.Event();finished=threading.Event()
    sender=NativeSender.__new__(NativeSender)
    sender.lock=threading.Lock();sender.alive=True
    sender.agent=SimpleNamespace(eternalize=lambda:calls.append('resident'))
    sender.session=SimpleNamespace(detach=lambda:calls.append('detach'))
    sender.lock.acquire()
    def close():
        entered.set();sender.close();finished.set()
    thread=threading.Thread(target=close);thread.start()
    assert entered.wait(1)
    assert not finished.wait(.05)
    assert calls==[]
    sender.lock.release();thread.join(1)
    assert finished.is_set() and calls==['resident','detach']


def test_status_reader_file_lock_does_not_stop_native_connections(tmp_path,monkeypatch):
    from desktop_gateway import tray_worker
    status=DesktopStatus(tmp_path);replace=tray_worker.os.replace;calls=[]
    def transient(source,target):
        calls.append(1)
        if len(calls)==1:raise PermissionError('brief reader lock')
        return replace(source,target)
    monkeypatch.setattr(tray_worker.os,'replace',transient)
    assert status.save() is True
    assert len(calls)==2
    def locked(*args):raise PermissionError('held by a reader')
    monkeypatch.setattr(tray_worker.os,'replace',locked)
    assert status.save() is False
