"""Serialized lifecycle/account controls; no UI injection and no QQ login automation."""
import asyncio
from dataclasses import replace
import json
import os
import re


def accounts(value):
    result=[]
    for row in (value.get('list',[]) if isinstance(value,dict) else []):
        if not isinstance(row,dict):continue
        account=row.get('account') or {};uin=str(account.get('uin') or row.get('uin') or '')
        if not re.fullmatch(r'[1-9][0-9]{4,11}',uin):uin=''
        pid=row.get('pid')
        if type(pid) is not int or pid<=0:continue
        result.append({'uin':uin,'pid':pid,'nickname':str(account.get('nickname') or '')[:60],
                       'status':str(row.get('status') or '')[:30]})
    return result


class DesktopControls:
    def __init__(self,hub,status):self.hub=hub;self.status=status;self.lock=asyncio.Lock();self.resume_qq=False

    def preferences(self,**changes):
        value=self.hub.preferences.snapshot();enabled=value['enabled'];enabled.update(changes)
        self.hub.preferences.update({'retry_seconds':value['retry_seconds'],'enabled':enabled})

    async def disable(self,*names):
        self.preferences(**{name:False for name in names})
        # Await the transport gate's final disabled report, so no in-flight
        # ensure()/load request can race with stop/account switching.
        for _ in range(1800):
            if all(self.status.value['components'][n]['phase']=='disabled' for n in names):return
            await asyncio.sleep(.1)
        raise TimeoutError('Connection is still draining')

    async def execute(self,request):
        async with self.lock:
            action=request['action']
            self.status.value['control']={'action':action,'phase':'running','error':''}
            try:
                adapter=self.hub.adapters.get('qq');snow=getattr(adapter,'snow',None)
                if not snow:raise ValueError('SnowLuma 未配置')
                if action=='snow.start':
                    self.preferences(snow=True,**({'qq':True} if self.resume_qq else {}))
                    self.hub.request_connection('snow')
                    await snow.ensure_service(lambda phase,error:self.hub.report('snow',phase,error))
                    self.resume_qq=False
                elif action=='snow.stop':
                    self.resume_qq=self.hub.preferences.enabled['qq']
                    await self.disable('qq','snow')
                    from .snow_process import stop_tree
                    await asyncio.to_thread(stop_tree,snow.directory)
                    snow._token=None
                    self.hub.report('snow','disabled','SnowLuma 已停止；QQ 登录保持不变')
                    self.status.value['qq_accounts']=[];self.hub.qq_accounts=[]
                elif action=='qq.accounts':
                    self.hub.qq_accounts=accounts(await asyncio.to_thread(snow.request,'/api/processes'))
                    self.status.value['qq_accounts']=self.hub.qq_accounts
                elif action=='qq.select':
                    await self.select_account(adapter,snow,request)
                else:raise ValueError('不支持的控制操作')
                self.status.value['control']={'action':action,'phase':'done','error':''}
            except Exception as exc:
                self.status.value['control']={'action':action,'phase':'failed',
                    'error':str(exc) if isinstance(exc,ValueError) else '操作未完成，请查看连接状态和本机日志'}

    async def select_account(self,adapter,snow,request,*,prepare=None):
        value=await asyncio.to_thread(snow.request,'/api/processes')
        choices=accounts(value);uin=request.get('uin');pid=request.get('pid')
        if not isinstance(uin,str) or type(pid) is not int or not any(row['uin']==uin and row['pid']==pid for row in choices):
            raise ValueError('所选 QQ 实例已失效，请刷新后重新选择')
        if uin and uin==adapter.account and snow.preferred_pid==pid:
            self.hub.qq_accounts=choices;self.status.value['qq_accounts']=choices;return
        enabled=self.hub.preferences.enabled['qq'];loaded=False
        try:
            previous=snow.bot(value)
        except Exception:previous=None
        await self.disable('qq')
        try:
            if previous and previous.get('connected') and previous['pid']!=pid:
                await asyncio.to_thread(snow.request,f"/api/processes/{previous['pid']}/unload",'POST')
            if not uin:
                # Account metadata is sometimes unavailable until Snow attaches.
                # This exact PID was explicitly selected by the user; never scan
                # or attach a different QQ to guess the desired account.
                target=next(row for row in value['list'] if row.get('pid')==pid)
                if not target.get('connected'):
                    await asyncio.to_thread(snow.request,f'/api/processes/{pid}/load','POST');loaded=True
                for _ in range(30):
                    value=await asyncio.to_thread(snow.request,'/api/processes');choices=accounts(value)
                    resolved=next((row for row in choices if row['pid']==pid and row['uin']),None)
                    if resolved:uin=resolved['uin'];break
                    await asyncio.sleep(.5)
                if not uin:raise ValueError('该 QQ 实例尚未登录或账号仍无法识别，请在 QQ 完成登录')
            connection=prepare(uin) if prepare else None
            path=self.hub.root/'data'/'qq-account.json';temporary=path.with_suffix('.tmp')
            temporary.write_text(json.dumps({'uin':uin,'pid':pid}),encoding='utf-8');os.replace(temporary,path)
            from .configuration import update_saved_selection
            update_saved_selection(self.hub.root,'qq',{'uin':uin,'pid':pid})
            adapter.account=uin;adapter.config['bot_id']=uin;adapter.link=replace(adapter.link,bot_id=uin)
            if connection:
                adapter.config.update(url=connection['qq_url'],token=connection['qq_token'])
                adapter.link=replace(adapter.link,local_url=connection['qq_url'],local_token=connection['qq_token'])
            adapter.image_files.clear();adapter.quote_ids.clear();snow.account=uin;snow.preferred_pid=pid
            self.hub.config['qq']['bot_id']=uin
            self.hub.qq_accounts=choices;self.status.value['qq_accounts']=choices
            self.status.value['selected_qq']=adapter.account
        except BaseException:
            if loaded:
                try:await asyncio.to_thread(snow.request,f'/api/processes/{pid}/unload','POST')
                except Exception:pass
            raise
        finally:self.preferences(qq=enabled)
