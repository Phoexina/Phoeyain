import asyncio

import pytest

from desktop_gateway.connection_preferences import ConnectionPreferences
from desktop_gateway.unified import Gateway


def setting(seconds=30,**enabled):
    return {'retry_seconds':seconds,'enabled':{'server':True,'snow':True,'qq':True,'wechat':True,**enabled}}


def test_fixed_options_persist_and_reject_invalid_settings(tmp_path):
    available={'server':True,'snow':True,'qq':True,'wechat':True}
    preferences=ConnectionPreferences(tmp_path,available)
    assert preferences.retry_seconds==30
    for seconds in (30,60,300,1800,3600,0):preferences.update(setting(seconds,qq=False))
    restored=ConnectionPreferences(tmp_path,available)
    assert restored.retry_seconds==0 and not restored.enabled['qq'] and restored.enabled['wechat']
    for seconds in (1,5,True,-1,31):
        with pytest.raises(ValueError):preferences.update(setting(seconds))
    with pytest.raises(ValueError):preferences.update({'retry_seconds':30,'enabled':{'qq':True}})


def test_no_automatic_retry_manual_and_interval_change_wake_wait(tmp_path):
    async def run():
        p=ConnectionPreferences(tmp_path,{'server':True,'snow':True,'qq':True,'wechat':True})
        p.update(setting(0))
        waiting=asyncio.create_task(p.delay('qq'))
        await asyncio.sleep(.03)
        assert not waiting.done()
        p.update(setting(3600))
        await asyncio.sleep(.03)
        assert not waiting.done()  # Changing settings isn't a manual retry.
        p.request('qq')
        await asyncio.wait_for(waiting,.3)
        p.update(setting(0,qq=False))
        assert not p.request('qq')
    asyncio.run(run())


def test_all_components_use_exact_same_fixed_interval(tmp_path,monkeypatch):
    async def run():
        p=ConnectionPreferences(tmp_path,{'server':True,'snow':True,'qq':True,'wechat':True});p.update(setting(300))
        observed=[]
        async def timeout(awaitable,seconds):
            observed.append(seconds);awaitable.close();raise TimeoutError()
        monkeypatch.setattr('desktop_gateway.connection_preferences.asyncio.wait_for',timeout)
        for name in p.enabled:await p.delay(name)
        assert observed==[300,300,300,300]
    asyncio.run(run())


def test_disable_one_connection_keeps_other_worker_and_reenable_starts_once(tmp_path):
    async def run():
        p=ConnectionPreferences(tmp_path,{'server':True,'snow':True,'qq':True,'wechat':True});p.update(setting(0))
        counts={'qq':0,'wechat':0};closed=asyncio.Event()
        class Hub:
            preferences=p
            def report(self,*args):pass
        hub=Hub()
        async def qq():
            counts['qq']+=1
            try:await asyncio.Event().wait()
            finally:closed.set()
        async def wechat():
            counts['wechat']+=1;await asyncio.Event().wait()
        tasks=[asyncio.create_task(Gateway.managed_connection(hub,'qq',qq)),asyncio.create_task(Gateway.managed_connection(hub,'wechat',wechat))]
        try:
            await asyncio.sleep(.02);assert counts=={'qq':1,'wechat':1}
            p.update(setting(0,qq=False));await asyncio.wait_for(closed.wait(),.3)
            await asyncio.sleep(.02);assert counts=={'qq':1,'wechat':1}
            p.update(setting(0));await asyncio.sleep(.02);assert counts=={'qq':2,'wechat':1}
        finally:
            for t in tasks:t.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
    asyncio.run(run())


def test_gateway_shutdown_waits_for_native_cleanup_without_second_cancel(tmp_path,monkeypatch):
    import desktop_gateway.unified as unified
    config=tmp_path/'desktop.local.toml'
    config.write_text('[server]\nurl="ws://127.0.0.1:8710"\ntoken="test"\n[qq]\nenabled=true\nurl="ws://127.0.0.1:3001"\ntoken="test"\nbot_id="123456789"\n',encoding='utf-8')
    async def run():
        started=asyncio.Event();drained=asyncio.Event()
        class Adapter:
            def __init__(self,*args):self.snow=None
            async def run(self):
                try:started.set();await asyncio.Event().wait()
                finally:await asyncio.sleep(.03);drained.set()
        monkeypatch.setattr(unified,'QQAdapter',Adapter)
        hub=Gateway(config)
        async def uplink():await asyncio.Event().wait()
        hub.uplink=uplink
        task=asyncio.create_task(hub.run());await asyncio.wait_for(started.wait(),.3)
        task.cancel();await asyncio.gather(task,return_exceptions=True)
        assert drained.is_set()
    asyncio.run(run())
