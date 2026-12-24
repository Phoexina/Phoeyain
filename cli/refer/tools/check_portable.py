"""Copy only the EXE to an isolated folder and exercise a fake-only gateway."""
import argparse
import asyncio
import json
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'src'))
from bridge.debug import request
from ui.window import process_alive
from websockets.asyncio.server import serve


async def check(executable,directory):
    directory.mkdir(parents=True,exist_ok=True)
    target=directory/'PhoeyainCli.exe';shutil.copy2(executable,target)
    env=dict(os.environ)
    for key in ['PYTHONPATH','PYTHONHOME','VIRTUAL_ENV','QT_PLUGIN_PATH','QML2_IMPORT_PATH']:env.pop(key,None)
    env['PATH']=os.pathsep.join([str(Path(env['WINDIR'])/'System32'),env['WINDIR']])
    options={'cwd':directory,'env':env,'creationflags':getattr(subprocess,'CREATE_NO_WINDOW',0)}
    report=directory/'self-check.json'
    process=subprocess.Popen([str(target),'--self-check',str(report)],**options)
    code=await asyncio.wait_for(asyncio.to_thread(process.wait),90)
    result=json.loads(report.read_text(encoding='utf-8'))
    assert code==0 and result['ok'] and result['frozen'],result
    print('PASS: one EXE starts with no Python on PATH; dependencies available.',flush=True)
    runtime=directory/('isolated-data-'+str(time.time_ns()));runtime.mkdir(exist_ok=True)
    ui=None
    worker=None
    async def call(method,params=None):return await asyncio.to_thread(request,runtime,method,params,1)
    async def ready(predicate,timeout=90):
        start=time.monotonic()
        while time.monotonic()-start<timeout:
            try:
                value=await call('status')
                if value.get('ok') and predicate(value['result']):return value['result']
            except (RuntimeError,OSError):pass
            await asyncio.sleep(.2)
        raise AssertionError('Frozen gateway did not reach expected state')
    async def backend(socket):
        try:
            async for _ in socket:pass
        except Exception:pass
    async with serve(backend,'127.0.0.1',0) as first,serve(backend,'127.0.0.1',0) as second:
        port=first.sockets[0].getsockname()[1];replacement=second.sockets[0].getsockname()[1]
        (runtime/'desktop.local.toml').write_text(f'[server]\nurl="ws://127.0.0.1:{port}"\ntoken="isolated-test-secret"\n[qq]\nenabled=false\n[wechat_native]\nenabled=false\n',encoding='utf-8')
        try:
            ui=subprocess.Popen([str(target),'--tray','--runtime-root',str(runtime)],**options)
            state=await ready(lambda s:s['fresh'] and s['worker']['components']['server']['phase']=='online')
            worker=state['worker']['pid']
            assert (await call('ping'))['result']['ui_pid']==worker
            await asyncio.wait_for(asyncio.to_thread(ui.wait),15)
            assert ui.returncode==0 and process_alive(worker)
            assert (await call('ui.render'))['ok']
            saved=await call('configuration.save',{'configuration':{'server_url':f'ws://127.0.0.1:{replacement}','qq':None,'wechat':None}})
            assert saved['ok'],saved
            rid=saved['result']['request_id']
            state=await ready(lambda s:s['worker'].get('configuration',{}).get('request_id')==rid and s['worker']['configuration']['phase']=='done')
            assert state['worker']['pid']==worker
            print('PASS: frozen UI/helpers/worker connect and apply configuration in place.',flush=True)
            await call('ui.show')
            assert (await call('ui.close'))['result']['visible'] is False
            stamp=json.loads((runtime/'data/gateway-status.json').read_text(encoding='utf-8'))['updated_at']
            await asyncio.sleep(1.2)
            detached=json.loads((runtime/'data/gateway-status.json').read_text(encoding='utf-8'))
            assert detached['pid']==worker and detached['updated_at']>stamp
            assert detached['components']['server']['phase']=='online'
            # The delivery EXE is no longer loaded once the cached engine runs.
            renamed=target.with_name('replace-check.exe');target.rename(renamed);renamed.rename(target)
            print('PASS: window close keeps the same host online in the tray; launcher exited.',flush=True)
            ui=subprocess.Popen([str(target),'--tray','--runtime-root',str(runtime)],**options)
            state=await ready(lambda s:s['fresh'] and s['worker']['components']['server']['phase']=='online')
            assert state['worker']['pid']==worker
            await asyncio.wait_for(asyncio.to_thread(ui.wait),15)
            assert (await call('ping'))['result']['ui_pid']==worker
            await call('app.exit')
            for _ in range(200):
                if not process_alive(worker):break
                await asyncio.sleep(.2)
            assert not process_alive(worker),'Tray exit left the host alive'
            stopped=json.loads((runtime/'data/gateway-status.json').read_text(encoding='utf-8'))
            assert all(row['phase']=='stopped' for row in stopped['components'].values())
            print('PASS: duplicate launch keeps one host; tray exit stops all gateway components.',flush=True)
        finally:
            if worker and process_alive(worker):
                try:await call('app.exit')
                except (RuntimeError,OSError):pass
                for _ in range(200):
                    if not process_alive(worker):break
                    await asyncio.sleep(.2)
            # Stop only this isolated runtime if an assertion interrupted UI.
            status=runtime/'data/gateway-status.json'
            if status.exists():
                value=json.loads(status.read_text(encoding='utf-8'));commands=runtime/'data/gateway-commands'
                if value['components']['server']['phase']!='stopped':
                    commands.mkdir(exist_ok=True);(commands/'99999999999999999999-test-stop.json').write_text(json.dumps({'instance':value['instance'],'action':'stop'}))
    with executable.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
    return {'ok':True,'sha256':digest,'self_check':result,'isolated_runtime':str(runtime)}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--exe',type=Path,default=ROOT/'PhoeyainCli.exe')
    parser.add_argument('--directory',type=Path,default=ROOT/'refer/build/reports/portable-smoke/独立运行')
    args=parser.parse_args()
    (ROOT/'refer/build/reports').mkdir(parents=True,exist_ok=True)
    (ROOT/'refer/build/reports/portable-smoke-result.json').write_text('{"ok":false,"phase":"running"}',encoding='utf-8')
    result=asyncio.run(check(args.exe.resolve(),args.directory.resolve()))
    (ROOT/'refer/build/reports/portable-smoke-result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
