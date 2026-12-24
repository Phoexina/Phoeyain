import json
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import threading
import tomllib

from desktop_gateway.snowluma import SnowLuma
from phoeyain_cli.connection_settings import load_settings,write_settings,point_snow_settings
from phoeyain_cli.portable_config import bind,read,update


def test_new_instances_login_from_only_portable_json(tmp_path):
    received=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def reply(self,value):
            body=json.dumps(value).encode();self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
        def do_POST(self):
            value=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            received.append(value['password']);self.reply({'token':'fake-local-token'})
        def do_GET(self):
            assert self.headers['Authorization']=='Bearer fake-local-token'
            self.reply({'list':[]})
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        snow=tmp_path/'snow';snow.mkdir()
        for name in ('node.exe','index.mjs'):(snow/name).write_bytes(b'fake')
        root=tmp_path/'cache';path=tmp_path/'delivery/PhoeyainCli.json';bind(root,path)
        values=load_settings(root)
        values.update(server_token='test-server',qq_enabled=True,qq_id='123456789',qq_token='test-qq',snow_directory=str(snow),
            snow_password='first-test-password',snow_api='http://127.0.0.1:'+str(server.server_port))
        write_settings(root,values)
        config=tomllib.loads((root/'desktop.local.toml').read_text(encoding='utf-8'))['qq']['snowluma']
        assert set(config)=={'directory','api_url','settings_file'}
        assert SnowLuma(config,'123456789').request('/api/processes')=={'list':[]}
        values['snow_password']='second-test-password';update(root,settings=values)
        assert SnowLuma(config,'123456789').request('/api/processes')=={'list':[]}
        assert received==['first-test-password','second-test-password']
        assert not list(tmp_path.rglob('*.private.json'))
        assert 'second-test-password' not in (root/'desktop.local.toml').read_text(encoding='utf-8')
    finally:server.shutdown();server.server_close()


def test_legacy_password_is_imported_once_without_changing_active_configuration(tmp_path):
    old=tmp_path/'local-access.private.json';old.write_text(json.dumps({'password':'legacy-test'}))
    root=tmp_path/'cache';root.mkdir();config=root/'desktop.local.toml'
    config.write_text('[server]\nurl="ws://127.0.0.1:18710"\ntoken="test"\n[qq.snowluma]\ndirectory="C:/Snow/runtime"\ncredentials_file='+json.dumps(str(old))+'\napi_url="http://127.0.0.1:5099"\n',encoding='utf-8')
    path=tmp_path/'delivery/PhoeyainCli.json';path.parent.mkdir()
    path.write_text(json.dumps({'version':1,'settings':{'snow_credentials':str(old)},'retry_seconds':30}))
    bind(root,path);old.unlink()
    assert read(root)['settings']=={'snow_password':'legacy-test'}
    point_snow_settings(root)
    saved=tomllib.loads(config.read_text(encoding='utf-8'))
    assert saved['server']['token']=='test'
    assert saved['qq']['snowluma']['settings_file']==str(path)
    assert 'credentials_file' not in saved['qq']['snowluma']
