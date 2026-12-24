"""Local server host for Windows Task Scheduler, independent of an app terminal."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

ROOT=Path(__file__).resolve().parents[1]
FIELDS={name:'PHOEYAIN_'+suffix for name,suffix in {
    'channel_token':'CHANNEL_TOKEN','admin_token':'ADMIN_TOKEN',
    'qqbot_app_id':'QQBOT_APP_ID','qqbot_app_secret':'QQBOT_APP_SECRET',
    'llm_url':'LLM_BASE_URL','llm_key':'LLM_API_KEY','llm_model':'LLM_MODEL',
    'v1_path':'V1_PATH'}.items()}


def environment(root,base):
    env=dict(base)
    path=root/'data'/'local-server.json'
    if path.exists():
        value=json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(value,dict):raise ValueError('Invalid local server configuration')
        for key,target in FIELDS.items():
            item=value.get(key)
            if item is not None:
                if not isinstance(item,str) or '\0' in item:raise ValueError('Invalid local server configuration')
                if not env.get(target):env[target]=item
    env.setdefault('PHOEYAIN_DATA_DIR',str(root/'data'))
    env.setdefault('PHOEYAIN_TIMEZONE','Asia/Shanghai')
    legacy=root.parent/'phoeyain-v1'
    if not env.get('PHOEYAIN_V1_PATH') and (legacy/'config.yaml').is_file():
        env['PHOEYAIN_V1_PATH']=str(legacy)
    return env


def atomic_json(path,value):
    temporary=path.with_suffix('.tmp');temporary.write_text(json.dumps(value),encoding='utf-8');temporary.replace(path)


def command(path,instance):
    try:
        value=json.loads(path.read_text(encoding='utf-8'))
        if value.get('instance')==instance and value.get('action') in {'stop','restart'}:return value['action']
    except (OSError,ValueError,AttributeError):pass
    return None


async def worker():
    import uvicorn
    instance=os.environ['PHOEYAIN_RUNTIME_INSTANCE']
    control=ROOT/'data'/'runtime-control.json'
    server=uvicorn.Server(uvicorn.Config('app.main:app',host='127.0.0.1',port=8710,
        timeout_graceful_shutdown=20))
    async def watch():
        while not server.should_exit:
            if command(control,instance):server.should_exit=True;return
            await asyncio.sleep(.5)
    monitor=asyncio.create_task(watch())
    try:await server.serve()
    finally:
        monitor.cancel();await asyncio.gather(monitor,return_exceptions=True)


def supervise():
    # The named mutex also covers manual launches, preventing duplicate workers.
    mutex=None
    if sys.platform=='win32':
        import ctypes,hashlib
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_wchar_p]
        kernel.CreateMutexW.restype=ctypes.c_void_p
        mutex=kernel.CreateMutexW(None,False,'Local\\PhoeyainServer-'+hashlib.sha256(str(ROOT).casefold().encode()).hexdigest())
        if not mutex:raise OSError('Cannot acquire runtime mutex')
        if ctypes.get_last_error()==183:return
    data=ROOT/'data';data.mkdir(exist_ok=True)
    control=data/'runtime-control.json';status=data/'runtime-host.json';instance=uuid.uuid4().hex
    started=datetime.now(timezone.utc).isoformat();delay=2
    with (data/'server.log').open('ab') as out,(data/'server-error.log').open('ab') as err:
        try:
            while True:
                env=environment(ROOT,os.environ);env['PHOEYAIN_RUNTIME_INSTANCE']=instance
                process=subprocess.Popen([sys.executable,'-m','app.runtime_host','--worker'],cwd=ROOT,env=env,
                    stdin=subprocess.DEVNULL,stdout=out,stderr=err,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                atomic_json(status,{'instance':instance,'host_pid':os.getpid(),'worker_pid':process.pid,
                    'started_at':started,'root':str(ROOT)})
                before=time.monotonic();result=process.wait();action=command(control,instance)
                if action:
                    control.unlink(missing_ok=True)
                    if action=='stop':return
                    delay=2
                else:
                    if time.monotonic()-before>60:delay=2
                    err.write(f'{datetime.now(timezone.utc).isoformat()} Server worker exited ({result}); restart in {delay}s.\n'.encode())
                    err.flush()
                # Poll during backoff so Stop works even if startup is failing.
                until=time.monotonic()+delay
                while time.monotonic()<until:
                    if command(control,instance)=='stop':control.unlink(missing_ok=True);return
                    time.sleep(.25)
                delay=min(60,delay*2)
        finally:
            try:
                if json.loads(status.read_text()).get('instance')==instance:status.unlink(missing_ok=True)
            except (OSError,ValueError):pass


def main():
    # pythonw starts with Python streams set to None even when native handles
    # were redirected. Explicit streams keep startup errors and uvicorn logs.
    if sys.stdout is None or sys.stderr is None:
        data=ROOT/'data';data.mkdir(exist_ok=True)
        if sys.stdout is None:sys.stdout=(data/'server.log').open('a',encoding='utf-8',buffering=1)
        if sys.stderr is None:sys.stderr=(data/'server-error.log').open('a',encoding='utf-8',buffering=1)
    parser=argparse.ArgumentParser();parser.add_argument('--worker',action='store_true');args=parser.parse_args()
    if args.worker:asyncio.run(worker())
    else:supervise()


if __name__=='__main__':main()
