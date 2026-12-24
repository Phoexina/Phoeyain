"""Server address overrides and a read-only health probe; no message session."""
import json
import os
from pathlib import Path
import tomllib
from urllib.parse import urlsplit
import urllib.request

from .gateway import validate_url


def normalize_address(value):
    if not isinstance(value,str):raise ValueError('请填写服务端地址')
    value=value.strip()
    if any(c.isspace() for c in value):raise ValueError('服务端地址不能包含空白字符')
    if value.startswith('https://'):value='wss://'+value[8:]
    elif value.startswith('http://'):value='ws://'+value[7:]
    try:
        validate_url(value)
        url=urlsplit(value)
        if url.path not in {'','/'} or (url.port is not None and not 0<url.port<65536):raise ValueError()
    except ValueError:
        raise ValueError('请填写 ws://本机地址:端口 或 wss://远端地址，不含路径和凭据') from None
    return value.rstrip('/')


def configured_address(config):
    path=Path(config).parent/'data/gateway-configuration.json'
    if path.exists():
        value=json.loads(path.read_text(encoding='utf-8-sig'))
        return normalize_address(value['server_url'])
    override=Path(config).parent/'data/server-address.json'
    if override.exists():
        value=json.loads(override.read_text(encoding='utf-8-sig'))
        return normalize_address(value['url'])
    value=tomllib.loads(Path(config).read_text(encoding='utf-8-sig'))
    return normalize_address(value['server']['url'])


def save_address(config,value):
    address=normalize_address(value)
    path=Path(config).parent/'data/server-address.json';path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix('.tmp');temporary.write_text(json.dumps({'url':address}),encoding='utf-8')
    os.replace(temporary,path)
    return address


def probe_address(value):
    address=normalize_address(value);url=urlsplit(address)
    target=url._replace(scheme='https' if url.scheme=='wss' else 'http',path='/health').geturl()
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs):return None
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    try:
        with opener.open(urllib.request.Request(target,headers={'Accept':'application/json'}),timeout=6) as response:
            data=response.read(8193)
            if len(data)>8192 or response.status!=200:raise ValueError()
            result=json.loads(data)
            if not isinstance(result,dict) or result.get('ok') is not True:raise ValueError()
        return {'ok':True,'message':'服务端可达；认证在实际连接时验证'}
    except Exception:
        return {'ok':False,'message':'未通过健康检查，请检查地址、服务运行状态和网络'}
