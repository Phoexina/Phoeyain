"""Local file-controlled worker for the Windows tray host; no listening control port."""
import argparse
import asyncio
import ctypes
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
import time
import uuid

from .unified import Gateway


class DesktopStatus:
    def __init__(self, root):
        self.path=root/'data'/'gateway-status.json'
        self.commands=root/'data'/'gateway-commands';self.commands.mkdir(parents=True,exist_ok=True)
        self.value={'instance':uuid.uuid4().hex,'pid':os.getpid(),'root':str(root),'updated_at':0,
                    'components':{k:{'phase':'starting','error':''} for k in ('server','snow','qq','wechat')}}
    def report(self,component,phase,error=None):
        if component not in self.value['components']:return
        row=self.value['components'][component];row['phase']=phase
        if error is not None:row['error']=error[:180]
    def save(self):
        self.value['updated_at']=time.time()
        temp=self.path.with_suffix('.tmp')
        temp.write_text(json.dumps(self.value,ensure_ascii=False),encoding='utf-8')
        for attempt in range(5):
            try:
                os.replace(temp,self.path);return True
            except PermissionError:
                # Antivirus or a status reader can briefly hold a Windows file
                # handle. A display refresh must never tear down native bridges.
                if attempt<4:time.sleep(.01)
        return False
    def requests(self):
        for path in sorted(self.commands.glob('*.json'))[:16]:
            try:
                if path.is_symlink() or path.stat().st_size>4096:continue
                value=json.loads(path.read_text(encoding='utf-8-sig'))
                if value.get('instance')==self.value['instance'] and value.get('action') in {'qq','wechat','server','snow','stop','settings','snow.start','snow.stop','qq.accounts','qq.select','configuration.apply','configuration.section'}:
                    if value['action'] in {'configuration.apply','configuration.section'}:
                        import re
                        if not isinstance(value.get('request_id'),str) or not re.fullmatch(r'[0-9a-f]{32}',value['request_id']):continue
                    yield value if value['action'] in {'settings','snow.start','snow.stop','qq.accounts','qq.select','configuration.apply','configuration.section'} else value['action']
            except (OSError,ValueError,AttributeError):pass
            finally:
                try:path.unlink()
                except OSError:pass


def mutex(config):
    if sys.platform!='win32':return None
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_wchar_p]
    kernel.CreateMutexW.restype=ctypes.c_void_p
    handle=kernel.CreateMutexW(None,False,'Local\\PhoeyainUnifiedRuntime-'+hashlib.sha256(str(config).casefold().encode()).hexdigest())
    if not handle:raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error()==183:raise RuntimeError('Gateway worker already running')
    return handle


async def serve(config):
    handle=mutex(config)
    try:
        await _serve(config)
    finally:
        if handle:
            kernel=ctypes.WinDLL('kernel32',use_last_error=True)
            kernel.CloseHandle.argtypes=[ctypes.c_void_p]
            kernel.CloseHandle(handle)


async def _serve(config):
    status=DesktopStatus(config.parent)
    hub=Gateway(config);hub.status_reporter=status.report
    for platform,enabled in [('qq',hub.config.get('qq',{}).get('enabled')),
                             ('wechat',hub.config.get('wechat_native',{}).get('enabled'))]:
        if not enabled:status.report(platform,'disabled','未启用')
    if not hub.preferences.available['snow']:status.report('snow','disabled','未配置 SnowLuma 管理服务')
    from .desktop_controls import DesktopControls
    desktop_controls=DesktopControls(hub,status)
    from .configuration import ConfigurationController
    configurations=ConfigurationController(hub,status,desktop_controls)
    status.value['capabilities']=['configuration.apply','configuration.section','wechat.message-reconnect','channel.filter.v1']
    stopped=asyncio.Event()
    async def check_qq(adapter):
        try:await adapter.health()
        except Exception:
            if adapter.socket:await adapter.socket.close()
            hub.request_connection('qq')
    async def control():
        while not stopped.is_set():
            status.value['preferences']=hub.preferences.snapshot()
            status.value['selected_qq']=hub.config.get('qq',{}).get('bot_id','')
            status.value['selected_qq_pid']=getattr(getattr(hub.adapters.get('qq'),'snow',None),'preferred_pid',None)
            status.value['server_url']=hub.url.removesuffix('/channels/desktop')
            wechat=hub.adapters.get('wechat')
            if wechat:
                status.value['selected_wechat']={'account':wechat.config['account'],'pid':wechat.process_id}
                status.value['wechat_display']={'account':wechat.account,'profile':wechat.config['account'],
                    'pid':wechat.process_id,'nickname':getattr(wechat,'display_name',''),
                    'channel_names':dict(getattr(wechat,'channel_names',{}))}
            if hub.qq_accounts:status.value['qq_accounts']=hub.qq_accounts
            status.save()
            for action in status.requests():
                if isinstance(action,dict):
                    if action['action']=='configuration.apply':
                        hub.dispatch(configurations.execute(action));continue
                    if action['action']=='configuration.section':
                        hub.dispatch(configurations.apply_section(action));continue
                    if action['action']!='settings':
                        hub.dispatch(desktop_controls.execute(action));continue
                    try:
                        hub.preferences.update(action.get('preferences'))
                        status.value.pop('preferences_error',None)
                    except (OSError,ValueError,TypeError):status.value['preferences_error']='连接设置未保存，请检查选项和本机文件权限'
                    continue
                if action=='stop':stopped.set();break
                if not hub.preferences.enabled[action]:
                    status.report(action,'disabled','连接已关闭，请先勾选启用');continue
                adapter=hub.adapters.get(action)
                if action=='qq' and adapter and adapter.socket:hub.dispatch(check_qq(adapter))
                elif hub.accounts.get(action):status.report(action,'online','')
                elif action=='server' and hub.socket is not None:status.report('server','online','')
                else:hub.request_connection(action)
            await asyncio.sleep(.5)
    runtime=asyncio.create_task(hub.run());controller=asyncio.create_task(control());stopper=asyncio.create_task(stopped.wait())
    try:
        done,_=await asyncio.wait([runtime,controller,stopper],return_when=asyncio.FIRST_COMPLETED)
        for task in done:task.result()
    finally:
        for component in status.value['components']:status.report(component,'stopping','正在完成消息处理并断开网关连接')
        status.save()
        for task in (runtime,controller,stopper):task.cancel()
        await asyncio.gather(runtime,controller,stopper,return_exceptions=True)
        for component in status.value['components']:status.report(component,'stopped','网关已停止')
        status.save()


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',required=True,type=Path)
    args=parser.parse_args();config=args.config.resolve()
    logdir=config.parent/'data';logdir.mkdir(exist_ok=True)
    handler=RotatingFileHandler(logdir/'gateway-desktop.log',maxBytes=5_000_000,backupCount=3,encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    logging.basicConfig(level=logging.INFO,handlers=[handler],force=True)
    loop=asyncio.new_event_loop();asyncio.set_event_loop(loop)
    code=0
    try:loop.run_until_complete(serve(config))
    except Exception as exc:
        logging.error('Desktop worker stopped: %s',type(exc).__name__)
        code=1
    finally:
        loop.close();logging.shutdown()
    # A cancelled native startup can leave an executor thread finishing a read.
    # This dedicated worker has already closed its sockets and send journal;
    # terminate its remaining threads without terminating either desktop client.
    os._exit(code)


if __name__=='__main__':main()
