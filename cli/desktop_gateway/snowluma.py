"""Start the installed runtime and attach only the configured, already logged-in bot."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
from phoeyain_cli.runtime import external_popen
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from .qq_identity import locate_account_processes


class SnowError(Exception):
    pass


class SnowLuma:
    def __init__(self, config, account):
        self.directory=Path(config['directory']).resolve()
        self.settings_file=Path(config['settings_file']) if config.get('settings_file') else None
        self.password=config.get('password')
        self.url=config.get('api_url','http://127.0.0.1:5099').rstrip('/')
        parsed=urlsplit(self.url)
        if parsed.scheme!='http' or parsed.hostname not in {'127.0.0.1','localhost','::1'} or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError('SnowLuma management must use a local loopback URL')
        self.preferred_pid=None
        self.account=str(account);self.lock=asyncio.Lock();self._token=None

    def request(self,path,method='GET'):
        try:
            credential=(json.loads(self.settings_file.read_text(encoding='utf-8-sig'))['settings']['snow_password']
                        if self.settings_file else self.password)
            if not isinstance(credential,str) or not credential:raise ValueError()
        except (OSError,KeyError,ValueError,TypeError):
            raise SnowError('请在 PhoeyainCli 中填写并保存 Snow 管理密码') from None
        # Do not send local credentials through a proxy or follow redirects.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*args,**kwargs):return None
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
        def read(request):
            with opener.open(request,timeout=3) as response:
                raw=response.read(2_000_001)
                if len(raw)>2_000_000:raise SnowError('SnowLuma 返回的数据过大')
                return json.loads(raw)
        for attempt in range(2):
            try:
                if self._token is None:
                    login=read(urllib.request.Request(self.url+'/api/login',
                        data=json.dumps({'password':credential}).encode(),headers={'Content-Type':'application/json'},method='POST'))
                    token=login.get('token') if isinstance(login,dict) else None
                    if not isinstance(token,str) or not token:raise SnowError('SnowLuma 管理认证未返回有效令牌')
                    self._token=token
                return read(urllib.request.Request(self.url+path,data=b'{}' if method=='POST' else None,method=method,
                    headers={'Authorization':'Bearer '+self._token,'Content-Type':'application/json'}))
            except urllib.error.HTTPError as exc:
                self._token=None
                if exc.code==401 and attempt==0:continue
                raise SnowError('SnowLuma 管理认证失败' if exc.code in {401,403} else 'SnowLuma 管理接口返回错误') from None

    def start(self):
        node=self.directory/'node.exe';entry=self.directory/'index.mjs'
        if not node.is_file() or not entry.is_file():raise SnowError('找不到 SnowLuma 程序，请检查本机路径')
        env={**os.environ,'SNOWLUMA_HOOK_AUTOLOAD':'0','SNOWLUMA_WEBUI_HOST':'127.0.0.1','SNOWLUMA_TELEMETRY':'0'}
        from .snow_process import lifecycle_lock,process_rows,snow_tree
        with lifecycle_lock(self.directory):
            roots,_=snow_tree(self.directory,process_rows())
            if len(roots)>1:raise SnowError('发现重复 SnowLuma 主进程，请先关闭重复实例')
            if roots:return False  # Adopt existing runtime; never create a second root.
            with (self.directory/'startup.log').open('ab') as output,(self.directory/'startup-error.log').open('ab') as errors:
                external_popen([str(node),str(entry)],cwd=self.directory,env=env,stdin=subprocess.DEVNULL,
                    stdout=output,stderr=errors,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            return True

    def processes(self,value):
        items=value.get('list') if isinstance(value,dict) else None
        if not isinstance(items,list):raise SnowError('SnowLuma 的 QQ 实例列表无效')
        return [p for p in items if isinstance(p,dict) and type(p.get('pid')) is int and p['pid']>0]

    @staticmethod
    def account_ids(process):
        candidates = ((process.get('account') or {}).get('uin'), process.get('uin'))
        # SnowLuma reports "0" before attach, even when account.uin is known.
        return {str(uin) for uin in candidates if uin and str(uin) != '0'}

    def bot(self,value,*,resolve_local=False):
        processes=self.processes(value)
        matches=[p for p in processes if self.account_ids(p)=={self.account}]
        if not matches and resolve_local:
            unknown=[p for p in processes if not p.get('connected') and not self.account_ids(p)]
            verified=locate_account_processes(self.account,{p['pid'] for p in unknown})
            matches=[p for p in unknown if p['pid'] in verified]
        if len(matches)>1 and self.preferred_pid is not None:matches=[p for p in matches if p.get('pid')==self.preferred_pid]
        if len(matches)!=1:raise SnowError('尚未确认已选 Bot QQ 对应的进程，将等待重试')
        target=matches[0]
        self.preferred_pid=target['pid']
        return target

    async def _service(self,report,allow_start=True):
        report('connecting','正在检查 SnowLuma 管理服务')
        try:
            value=await asyncio.to_thread(self.request,'/api/processes')
        except (urllib.error.URLError,ConnectionError,TimeoutError):
            if not allow_start:raise SnowError('SnowLuma 自动管理已关闭；请先启动 SnowLuma') from None
            report('connecting','正在启动 SnowLuma')
            await asyncio.to_thread(self.start)
            for _ in range(20):
                await asyncio.sleep(.5)
                try:
                    value=await asyncio.to_thread(self.request,'/api/processes');break
                except (urllib.error.URLError,ConnectionError,TimeoutError):continue
            else:raise SnowError('SnowLuma 启动后暂未响应，请查看本机日志')
        report('online','')
        return value

    async def ensure_service(self,report):
        async with self.lock:return await self._service(report)

    async def ensure(self,report,allow_start=True):
        async with self.lock:
            value=await self._service(lambda *args:None,allow_start)
            target=await asyncio.to_thread(self.bot,value,resolve_local=True)
            pid=target['pid']
            if not target.get('connected'):
                report('connecting','正在挂接已登录的 Bot QQ')
                await asyncio.to_thread(self.request,f'/api/processes/{pid}/load','POST')
            for _ in range(30):
                value=await asyncio.to_thread(self.request,'/api/processes')
                target=next((p for p in self.processes(value) if p['pid']==pid),None)
                if target is None:raise SnowError('Bot QQ 进程已退出，等待重新连接')
                if self.account_ids(target)-{self.account}:raise SnowError('SnowLuma 返回的账号与已选 Bot QQ 不一致')
                if target.get('status')=='online' and str(target.get('uin'))==self.account:return
                if target.get('status')=='error':raise SnowError('Bot QQ 挂接失败，可再次点击连接重试')
                await asyncio.sleep(1)
            raise SnowError('Bot QQ 尚未就绪，请确认已完成登录')
