import json
import threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from types import SimpleNamespace
import urllib.error
import urllib.request
import pytest
from desktop_gateway.snow_web import SnowBrowser


def fetch(url,body=None,headers=None):
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request=urllib.request.Request(url,data=None if body is None else json.dumps(body).encode(),headers=headers or {})
    try:
        with opener.open(request,timeout=3) as response:return response.status,response.read(),response.headers
    except urllib.error.HTTPError as response:return response.code,response.read(),response.headers


def test_bootstrap_is_one_use_same_origin_and_token_never_in_url():
    browser=SnowBrowser(SimpleNamespace(_token='fake-secret',url='http://127.0.0.1:9'))
    browser.start(open_browser=False)
    try:
        assert 'fake-secret' not in browser.url
        assert fetch(browser.origin+'/api/processes')[0]==403
        nonce=browser.url.split('#')[1]
        assert fetch(browser.origin+'/__cli_session',{'nonce':nonce},{'Origin':'https://example.com'})[0]==403
        code,data,headers=fetch(browser.origin+'/__cli_session',{'nonce':nonce},{'Origin':browser.origin})
        assert code==200 and json.loads(data)=={'token':'fake-secret'}
        assert 'HttpOnly' in headers['Set-Cookie'] and 'SameSite=Strict' in headers['Set-Cookie']
        assert fetch(browser.origin+'/__cli_session',{'nonce':nonce},{'Origin':browser.origin})[0]==403
        assert fetch(browser.origin+'/__bootstrap',headers={'Host':'example.com'})[0]==403
    finally:browser.close()


def test_proxy_forwards_only_to_pinned_snow_and_rejects_cross_origin_mutation():
    received=[]
    class Backend(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            received.append((self.path,self.headers.get('Authorization')))
            body=b'{"list":[]}'
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    backend=ThreadingHTTPServer(('127.0.0.1',0),Backend)
    thread=threading.Thread(target=backend.serve_forever,daemon=True);thread.start()
    browser=SnowBrowser(SimpleNamespace(_token='test-token',url='http://127.0.0.1:'+str(backend.server_port)))
    browser.start(open_browser=False)
    try:
        _,_,headers=fetch(browser.origin+'/__cli_session',{'nonce':browser.nonce},{'Origin':browser.origin})
        cookie=headers['Set-Cookie'].split(';')[0]
        assert fetch(browser.origin+'/api/processes',headers={'Cookie':cookie})[0]==200
        assert received==[('/api/processes','Bearer test-token')]
        assert fetch(browser.origin+'/api/anything',{}, {'Cookie':cookie,'Origin':'https://evil.example'})[0]==403
        assert fetch(browser.origin+'/api/anything',{}, {'Cookie':cookie})[0]==403
        assert len(received)==1
    finally:browser.close();backend.shutdown();backend.server_close()


def test_bootstrap_expires():
    clock=[0]
    browser=SnowBrowser(SimpleNamespace(_token='test',url='http://127.0.0.1:9'),clock=lambda:clock[0])
    try:
        clock[0]=61
        assert not browser.claim(browser.nonce)
    finally:browser.server.server_close()
