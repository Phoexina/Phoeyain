"""Exercises the Qt UI through its pipe; never touches a real desktop client."""
import asyncio
import os
import json
from pathlib import Path
import subprocess
import sys
import pytest
from websockets.asyncio.server import serve
from desktop_gateway.debug import request
from phoeyain_cli.ui import process_alive

ROOT=Path(__file__).resolve().parents[1]
UI_EXE=Path(os.environ.get('PHOEYAIN_UI_EXE',ROOT/'PhoeyainCli.exe'))


@pytest.mark.skipif(sys.platform!='win32' or not (ROOT/'PhoeyainCli.exe').exists(),reason='requires built Windows UI')
def test_native_ui_debug_and_lifecycle_with_isolated_fake_server(tmp_path):
    async def run():
        async def backend(socket):
            async for _ in socket:pass
        async with serve(backend,'127.0.0.1',0) as server,serve(backend,'127.0.0.1',0) as replacement:
            port=server.sockets[0].getsockname()[1]
            replacement_port=replacement.sockets[0].getsockname()[1]
            config=tmp_path/'desktop.local.toml'
            config.write_text(f'[server]\nurl="ws://127.0.0.1:{port}"\ntoken="isolated-test-secret"\n[qq]\nenabled=false\n[wechat_native]\nenabled=false\n',encoding='utf-8')
            process=subprocess.Popen([str(UI_EXE),'--runtime-root',str(tmp_path),'--tray'],cwd=ROOT,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            async def call(method,params=None):return await asyncio.to_thread(request,tmp_path,method,params,1)
            async def ready(predicate):
                for _ in range(80):
                    try:
                        value=await call('status')
                        if predicate(value):return value
                    except (OSError,RuntimeError):pass
                    await asyncio.sleep(.1)
                raise AssertionError('Isolated UI did not reach expected state')
            try:
                state=await ready(lambda v:v['ok'] and v['result']['fresh'] and v['result']['worker']['components']['server']['phase']=='online')
                assert not state['result']['attach_only']
                assert state['result']['worker']['root']==str(tmp_path)
                assert 'isolated-test-secret' not in json.dumps(state)
                ping=await call('ping');assert ping['result']['app']=='PhoeyainCli';assert ping['result']['framework']=='PySide6 / Qt'
                assert ping['result']['ui_pid']==state['result']['worker']['pid']
                duplicate=subprocess.Popen([str(UI_EXE),'--runtime-root',str(tmp_path),'--tray'],cwd=ROOT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                await asyncio.wait_for(asyncio.to_thread(duplicate.wait),5)
                assert duplicate.returncode==0
                assert (await call('ping'))['result']['ui_pid']==ping['result']['ui_pid']
                original_pid=state['result']['worker']['pid']
                duplicate_worker=subprocess.Popen([str(ROOT/'.venv/Scripts/pythonw.exe'),'-m','desktop_gateway.tray_worker','--config',str(config)],cwd=ROOT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                await asyncio.wait_for(asyncio.to_thread(duplicate_worker.wait),5)
                assert duplicate_worker.returncode==1
                assert (await call('status'))['result']['worker']['pid']==original_pid
                tree=await call('ui.snapshot')
                def flatten(value):
                    yield value
                    for child in value.get('children',[]):yield from flatten(child)
                controls={v['name']:v for v in flatten(tree['result']) if v.get('name')}
                assert all(name in controls for name in ['snow.open','snow.phase','qq.connect','wechat.enabled','wechat.account','server.apply','snow.apply','settings.retry_seconds'])
                assert (await call('theme.reload'))['ok']
                assert controls['wechat.enabled']['enabled']
                invalid=await call('settings.set',{'retry_seconds':5,'enabled':{'server':True,'snow':False,'qq':False,'wechat':False}})
                assert invalid['ok'] is False
                assert (await call('connection.connect',{'target':'wechat'}))['ok'] is False
                assert (await call('arbitrary.send',{'text':'forbidden'}))['ok'] is False
                settings={'retry_seconds':0,'enabled':{'server':False,'snow':False,'qq':False,'wechat':False}}
                assert (await call('settings.set',settings))['ok']
                state=await ready(lambda v:v['ok'] and v['result']['worker']['components']['server']['phase']=='disabled')
                assert state['result']['worker']['preferences']['retry_seconds']==0
                assert json.loads((tmp_path/'data/gateway-preferences.json').read_text())==settings
                settings['enabled']['server']=True
                assert (await call('settings.set',settings))['ok']
                await ready(lambda v:v['ok'] and v['result']['worker']['components']['server']['phase']=='online')
                # Saving the account page refreshes the uplink in the same
                # worker, without restarting a client or allocating a new UI.
                saved=await call('configuration.save',{'configuration':{'server_url':f'ws://127.0.0.1:{replacement_port}','qq':None,'wechat':None}})
                assert saved['ok']
                rid=saved['result']['request_id']
                state=await ready(lambda v:v['ok'] and v['result']['worker'].get('configuration',{}).get('request_id')==rid and v['result']['worker']['configuration']['phase']=='done')
                assert state['result']['worker']['pid']==original_pid
                assert state['result']['worker']['server_url']==f'ws://127.0.0.1:{replacement_port}'
                assert 'isolated-test-secret' not in json.dumps(state)
                assert (await call('ui.render'))['ok']
                assert (await call('app.exit'))['ok']
                await asyncio.wait_for(asyncio.to_thread(process.wait),15)
                for _ in range(200):
                    if not process_alive(original_pid):break
                    await asyncio.sleep(.1)
                assert not process_alive(original_pid)
                state=json.loads((tmp_path/'data/gateway-status.json').read_text(encoding='utf-8'))
                assert all(row['phase']=='stopped' for row in state['components'].values())
            finally:
                if 'original_pid' in locals() and process_alive(original_pid):
                    try:await call('app.exit')
                    except (OSError,RuntimeError):pass
                    try:await asyncio.wait_for(asyncio.to_thread(process.wait),15)
                    except TimeoutError:process.terminate()
    asyncio.run(run())
