"""Temporary loopback-only SnowLuma browser session. Never puts credentials in URLs."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from http.cookies import SimpleCookie
import hmac
import json
import secrets
import select
import socket
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import webbrowser

MAX_BODY=8*1024*1024
HOP={'connection','keep-alive','transfer-encoding','proxy-authenticate','proxy-authorization','te','trailer','upgrade','content-length','set-cookie','content-encoding'}


class SnowBrowser:
    def __init__(self,snow,clock=time.monotonic):
        self.snow=snow;self.clock=clock;self.born=clock();self.last_activity=self.born
        self.nonce=secrets.token_urlsafe(32);self.session=secrets.token_urlsafe(32)
        self.consumed=False;self.lock=threading.Lock()
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.server.daemon_threads=True;self.server.browser=self
        self.origin='http://127.0.0.1:'+str(self.server.server_port)
        self.url=self.origin+'/__bootstrap#'+self.nonce

    def claim(self,nonce):
        with self.lock:
            if self.consumed or self.clock()-self.born>60 or not isinstance(nonce,str) or not hmac.compare_digest(nonce,self.nonce):return False
            self.consumed=True;return True

    def start(self,open_browser=True):
        threading.Thread(target=self.server.serve_forever,daemon=True).start()
        if open_browser:webbrowser.open(self.url,new=2)

    def close(self):
        self.server.shutdown();self.server.server_close()

    def wait(self,cancel_event=None):
        # No browser launch => expire in 60 seconds. Idle sessions close after
        # ten minutes; an absolute eight-hour limit also bounds streaming pages.
        while self.clock()-self.born<8*3600:
            if cancel_event is not None and cancel_event.is_set():break
            if not self.consumed and self.clock()-self.born>60:break
            if self.consumed and self.clock()-self.last_activity>600:break
            if cancel_event is not None:cancel_event.wait(1)
            else:time.sleep(1)
        self.close()


class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    server_version='PhoeyainCli'
    def log_message(self,*args):pass  # Requests can contain Snow's own auth query.
    @property
    def browser(self):return self.server.browser

    def reply(self,code,body,kind='application/json',cookie=None):
        data=body.encode() if isinstance(body,str) else body
        self.send_response(code);self.send_header('Content-Type',kind)
        self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store')
        self.send_header('Referrer-Policy','no-referrer');self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        if cookie:self.send_header('Set-Cookie',cookie)
        self.end_headers();self.wfile.write(data)

    def allowed_host(self):return self.headers.get('Host')==urlsplit(self.browser.origin).netloc
    def session_ok(self):
        try:
            cookies=SimpleCookie(self.headers.get('Cookie',''));value=cookies['phcli_session'].value
            return self.browser.consumed and hmac.compare_digest(value,self.browser.session)
        except (KeyError,ValueError):return False

    def read_body(self):
        if hasattr(self,'body_cache'):return self.body_cache
        if self.headers.get('Transfer-Encoding'):raise ValueError('chunked requests unsupported')
        size=int(self.headers.get('Content-Length','0'))
        if size<0 or size>MAX_BODY:raise ValueError('request too large')
        self.body_cache=self.rfile.read(size)
        if len(self.body_cache)!=size:raise ValueError('incomplete request')
        return self.body_cache

    def do_GET(self):self.handle_request()
    def do_POST(self):self.handle_request()
    def do_PUT(self):self.handle_request()
    def do_PATCH(self):self.handle_request()
    def do_DELETE(self):self.handle_request()

    def handle_request(self):
        self.connection.settimeout(15)
        if hasattr(self,'body_cache'):del self.body_cache
        if self.command!='GET':
            try:self.read_body()
            except (ValueError,OSError):
                self.close_connection=True;self.reply(413,'{"error":"invalid_body"}');return
        if not self.allowed_host():self.reply(403,'{"error":"invalid_host"}');return
        parsed=urlsplit(self.path)
        if parsed.scheme or parsed.netloc or not self.path.startswith('/') or self.path.startswith('//'):
            self.reply(400,'{"error":"invalid_path"}');return
        if self.command=='GET' and self.path=='/__bootstrap':
            self.reply(200,BOOTSTRAP,'text/html; charset=utf-8');return
        if self.command=='POST' and self.path=='/__cli_session':
            if self.headers.get('Origin')!=self.browser.origin:self.reply(403,'{"error":"invalid_origin"}');return
            try:nonce=json.loads(self.read_body()).get('nonce')
            except (ValueError,TypeError,AttributeError):self.reply(400,'{"error":"invalid_body"}');return
            if not self.browser.claim(nonce):self.reply(403,'{"error":"expired_or_used"}');return
            # The Snow token is transferred only in this response body. Password
            # stays in Python memory; neither credential is written to disk/logs.
            self.reply(200,json.dumps({'token':self.browser.snow._token}),cookie='phcli_session='+self.browser.session+'; HttpOnly; SameSite=Strict; Path=/')
            return
        if not self.session_ok():self.reply(403,'{"error":"session_required"}');return
        origin=self.headers.get('Origin')
        if origin and origin!=self.browser.origin:self.reply(403,'{"error":"invalid_origin"}');return
        if self.command!='GET' and origin!=self.browser.origin:self.reply(403,'{"error":"origin_required"}');return
        self.browser.last_activity=self.browser.clock()
        if self.headers.get('Upgrade','').lower()=='websocket':
            self.websocket();return
        self.proxy()

    def upstream_headers(self):
        headers={k:v for k,v in self.headers.items() if k.lower() not in HOP|{'host','cookie','authorization','origin','referer','accept-encoding'}}
        headers['Authorization']='Bearer '+self.browser.snow._token
        headers['Origin']=self.browser.snow.url
        headers['Accept-Encoding']='identity'
        return headers

    def proxy(self):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*args,**kwargs):return None
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
        try:
            body=None if self.command=='GET' else self.read_body()
            request=urllib.request.Request(self.browser.snow.url+self.path,data=body,method=self.command,headers=self.upstream_headers())
            try:response=opener.open(request,timeout=20)
            except urllib.error.HTTPError as exc:response=exc
            with response:
                self.send_response(response.status)
                for key,value in response.headers.items():
                    if key.lower() in HOP|{'location','access-control-allow-origin','content-security-policy','referrer-policy','cache-control'}:continue
                    self.send_header(key,value)
                location=response.headers.get('Location')
                if location:
                    if location.startswith(self.browser.snow.url+'/'):location=self.browser.origin+location[len(self.browser.snow.url):]
                    if not location.startswith('/') or location.startswith('//'):raise ValueError('external redirect rejected')
                    self.send_header('Location',location)
                self.send_header('Cache-Control','no-store');self.send_header('Referrer-Policy','no-referrer')
                self.send_header('Connection','close');self.end_headers();self.close_connection=True
                while True:
                    data=response.read1(65536)
                    if not data:break
                    self.wfile.write(data);self.wfile.flush()
        except (OSError,ValueError,urllib.error.URLError):
            self.close_connection=True

    def websocket(self):
        target=urlsplit(self.browser.snow.url)
        try:
            with socket.create_connection((target.hostname,target.port or 80),timeout=5) as upstream:
                headers=self.upstream_headers();headers.update({'Host':target.netloc,'Connection':'Upgrade','Upgrade':'websocket'})
                # Snow's frontend may carry its own token in the websocket query;
                # it remains loopback-local and is never recorded by this helper.
                raw='GET '+self.path+' HTTP/1.1\r\n'+''.join(k+': '+v+'\r\n' for k,v in headers.items())+'\r\n'
                upstream.sendall(raw.encode('latin-1'));self.close_connection=True
                deadline=self.browser.clock()+8*3600
                while self.browser.clock()<deadline:
                    ready,_,_=select.select([upstream,self.connection],[],[],15)
                    for source in ready:
                        data=source.recv(65536)
                        if not data:return
                        (self.connection if source is upstream else upstream).sendall(data)
        except OSError:pass


BOOTSTRAP='''<!doctype html><meta charset="utf-8"><title>PhoeyainCli · SnowLuma</title>
<p id="message">正在打开 SnowLuma…</p><script>
(async()=>{const nonce=location.hash.slice(1);history.replaceState(null,'','/__bootstrap');
try{const r=await fetch('/__cli_session',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({nonce})});
if(!r.ok)throw Error();const data=await r.json();localStorage.setItem('snowluma_token',data.token);location.replace('/');}
catch{document.getElementById('message').textContent='登录入口已失效，请从 PhoeyainCli 重新打开。';}})();
</script>'''
