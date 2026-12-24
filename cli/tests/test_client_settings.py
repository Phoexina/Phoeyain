import asyncio
import hashlib
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import subprocess
from types import SimpleNamespace
import threading

import pytest

from desktop_gateway.server_settings import configured_address,normalize_address,probe_address,save_address
from desktop_gateway.unified import Gateway
from phoeyain_cli.settings import startup_settings


@pytest.mark.parametrize('version', ['4.2.0.52', '4.2.1.11'])
def test_wechat_selection_checks_profile_digest(tmp_path, monkeypatch, version):
    from desktop_gateway import wechat_transport
    from phoeyain_cli.connection_settings import supported_wechat_dll

    exe=tmp_path/'Weixin.exe'
    exe.touch()
    dll=tmp_path/version/'Weixin.dll'
    dll.parent.mkdir()
    library=b'synthetic Weixin.dll'
    dll.write_bytes(library)
    profiles=wechat_transport.wechat_version_profiles()
    digest=hashlib.sha256(library).hexdigest()
    profiles[version]['sha256']=digest
    monkeypatch.setattr(wechat_transport, 'wechat_version_profiles', lambda: profiles)
    assert supported_wechat_dll(exe)==(str(dll),digest)
    dll.write_bytes(b'changed build')
    with pytest.raises(ValueError, match='此微信版本暂不支持'):
        supported_wechat_dll(exe)


def test_server_override_survives_restart_without_changing_auth_config(tmp_path):
    path=tmp_path/'desktop.local.toml'
    original='[server]\nurl="ws://127.0.0.1:18710"\ntoken="existing-secret"\n'
    path.write_text(original,encoding='utf-8')
    save_address(path,'wss://new.example.test')
    assert configured_address(path)=='wss://new.example.test'
    hub=Gateway(path)
    assert hub.url=='wss://new.example.test/channels/desktop' and hub.token=='existing-secret'
    assert path.read_text(encoding='utf-8')==original


@pytest.mark.parametrize('value',['ws://example.test','wss://example.test/path','wss://u:p@example.test',
    'wss://example.test/?token=abc','wss://example.test/#abc','ws://localhost:99999','ws://local host'])
def test_server_address_rejects_unsafe_or_non_origin_values(value):
    with pytest.raises(ValueError):normalize_address(value)


def test_server_probe_is_http_health_only_without_auth_or_websocket_session():
    seen=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            seen.append((self.path,dict(self.headers)))
            self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers()
            self.wfile.write(b'{"ok":true}')
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        result=probe_address(f'ws://127.0.0.1:{server.server_port}')
        assert result['ok']
        assert len(seen)==1 and seen[0][0]=='/health'
        assert not {'Authorization','Upgrade'} & set(seen[0][1])
    finally:server.shutdown();server.server_close();thread.join()


def test_startup_updates_only_owned_logon_task_without_stopping_live_processes(tmp_path,monkeypatch):
    calls=[]
    def run(args,**kwargs):
        calls.append((args,kwargs));return SimpleNamespace(stdout='{"ok":true,"enabled":true}')
    monkeypatch.setattr(subprocess,'run',run)
    assert startup_settings(tmp_path,True)=={'ok':True,'enabled':True}
    args,options=calls[0];script=args[-1]
    assert options['env']['PHOEYAIN_CLI_STARTUP']=='true'
    assert options['env']['PHOEYAIN_CLI_EXE']==str(tmp_path/'PhoeyainCli.exe')
    assert 'Stop-ScheduledTask' not in script and 'Start-ScheduledTask' not in script
    assert 'Task belongs to another installation' in script
    assert 'Enable-ScheduledTask' in script and 'Disable-ScheduledTask' in script


def test_gateway_exit_drains_qq_before_stopping_snow(tmp_path,monkeypatch):
    import desktop_gateway.unified as unified
    path=tmp_path/'desktop.local.toml'
    path.write_text('[server]\nurl="ws://127.0.0.1:18710"\ntoken="test"\n[qq]\nenabled=true\n',encoding='utf-8')
    async def run():
        calls=[];started=asyncio.Event()
        class Adapter:
            def __init__(self,*args):self.snow=SimpleNamespace(directory=tmp_path)
            async def run(self):
                try:started.set();await asyncio.Event().wait()
                finally:await asyncio.sleep(.01);calls.append('drained')
        async def idle(*args):await asyncio.Event().wait()
        monkeypatch.setattr(unified,'QQAdapter',Adapter)
        monkeypatch.setattr('desktop_gateway.snow_process.stop_tree',lambda path:calls.append('stop-snow'))
        hub=Gateway(path);hub.uplink=idle;hub.snow_monitor=idle;hub.snow_managed=True
        task=asyncio.create_task(hub.run());await asyncio.wait_for(started.wait(),.3)
        task.cancel();await asyncio.gather(task,return_exceptions=True)
        assert calls==['drained','stop-snow']
    asyncio.run(run())
