import asyncio
from dataclasses import dataclass
import json
from types import SimpleNamespace
import pytest
from desktop_gateway.connection_preferences import ConnectionPreferences
from desktop_gateway.desktop_controls import DesktopControls,accounts


def test_accounts_only_expose_verified_uins_and_pids():
    assert accounts({'list':[{'pid':1,'uin':'0'},{'pid':2,'account':{'uin':'123456789','nickname':'Bird'}},
                             {'pid':True,'uin':'123456788'},{'pid':3,'uin':'bad'}]})==[
        {'uin':'','pid':1,'nickname':'','status':''},{'uin':'123456789','pid':2,'nickname':'Bird','status':''},{'uin':'','pid':3,'nickname':'','status':''}]


@dataclass(frozen=True)
class Link:
    bot_id:str


def fixture(tmp_path):
    status=SimpleNamespace(value={'components':{name:{'phase':'online'} for name in ['server','snow','qq','wechat']}})
    preferences=ConnectionPreferences(tmp_path,dict(server=True,snow=True,qq=True,wechat=True))
    update=preferences.update
    def apply(value):
        update(value)
        for name,enabled in value['enabled'].items():status.value['components'][name]['phase']='online' if enabled else 'disabled'
    preferences.update=apply
    calls=[]
    old={'pid':10,'account':{'uin':'123456789'},'connected':True}
    new={'pid':20,'account':{'uin':'987654321'},'connected':False}
    def request(path,method='GET'):
        calls.append((path,method));return {'list':[old,new]}
    async def service(report):report('online','');return {'list':[]}
    snow=SimpleNamespace(directory=tmp_path,preferred_pid=10,account='123456789',request=request,
                         bot=lambda value:old,ensure_service=service,_token='test')
    adapter=SimpleNamespace(snow=snow,account='123456789',config={},link=Link('123456789'),image_files={'a'},quote_ids={'1'})
    hub=SimpleNamespace(root=tmp_path,preferences=preferences,adapters={'qq':adapter},config={'qq':{}},qq_accounts=[],
                        request_connection=lambda name:None,report=lambda *args:None)
    return DesktopControls(hub,status),hub,status,calls


def test_invalid_account_never_disconnects_any_transport(tmp_path):
    controller,hub,status,calls=fixture(tmp_path)
    asyncio.run(controller.execute({'action':'qq.select','uin':'00000000','pid':20}))
    assert status.value['control']['phase']=='failed'
    assert all(hub.preferences.enabled.values()) and all(method=='GET' for _,method in calls)


def test_selection_switches_only_qq_and_persists(tmp_path):
    controller,hub,status,calls=fixture(tmp_path)
    asyncio.run(controller.execute({'action':'qq.select','uin':'987654321','pid':20}))
    assert status.value['control']['phase']=='done'
    assert hub.adapters['qq'].account=='987654321' and hub.adapters['qq'].link.bot_id=='987654321'
    assert json.loads((tmp_path/'data/qq-account.json').read_text())=={'uin':'987654321','pid':20}
    assert calls==[('/api/processes','GET'),('/api/processes/10/unload','POST')]
    assert all(hub.preferences.enabled.values()) and not hub.adapters['qq'].image_files


def test_stop_snow_disables_qq_then_start_restores_previous_qq_without_touching_wechat(tmp_path,monkeypatch):
    controller,hub,status,calls=fixture(tmp_path);stops=[]
    monkeypatch.setattr('desktop_gateway.snow_process.stop_tree',lambda directory:stops.append(directory))
    asyncio.run(controller.execute({'action':'snow.stop'}))
    assert stops==[tmp_path] and status.value['control']['phase']=='done'
    assert hub.preferences.enabled==dict(server=True,snow=False,qq=False,wechat=True)
    asyncio.run(controller.execute({'action':'snow.start'}))
    assert all(hub.preferences.enabled.values()) and status.value['control']['phase']=='done'


def test_explicit_unknown_instance_is_identified_without_loading_any_other_qq(tmp_path):
    controller,hub,status,calls=fixture(tmp_path)
    snow=hub.adapters['qq'].snow
    old={'pid':10,'account':{'uin':'123456789'},'connected':True}
    target={'pid':20,'account':{'uin':'0'},'connected':False}
    def request(path,method='GET'):
        calls.append((path,method))
        if path=='/api/processes/20/load':target['account']['uin']='987654321'
        return {'list':[old,target]}
    snow.request=request
    asyncio.run(controller.execute({'action':'qq.select','uin':'','pid':20}))
    assert status.value['control']['phase']=='done' and hub.adapters['qq'].account=='987654321'
    assert [(path,method) for path,method in calls if method=='POST']==[
        ('/api/processes/10/unload','POST'),('/api/processes/20/load','POST')]


def test_unresolved_selection_rolls_back_to_original_account(tmp_path,monkeypatch):
    controller,hub,status,calls=fixture(tmp_path)
    snow=hub.adapters['qq'].snow
    async def no_delay(*args):pass
    monkeypatch.setattr('desktop_gateway.desktop_controls.asyncio.sleep',no_delay)
    def request(path,method='GET'):
        calls.append((path,method))
        return {'list':[{'pid':10,'account':{'uin':'123456789'},'connected':True},
                        {'pid':20,'account':{'uin':'0'},'connected':False}]}
    snow.request=request
    asyncio.run(controller.execute({'action':'qq.select','uin':'','pid':20}))
    assert status.value['control']['phase']=='failed'
    assert hub.adapters['qq'].account=='123456789' and hub.preferences.enabled['qq']
    assert ('/api/processes/20/unload','POST') in calls
    assert not (tmp_path/'data/qq-account.json').exists()
