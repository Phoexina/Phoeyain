"""Validate and atomically save the three account-page settings together."""
import asyncio
import json
from pathlib import Path
import re
import tomllib

from .local_tools import save
from .server_settings import normalize_address


def saved_configuration(root):
    path=Path(root)/'data/gateway-configuration.json'
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}


def update_saved_selection(root,key,value):
    path=Path(root)/'data/gateway-configuration.json'
    if path.exists():
        config=saved_configuration(root);config[key]=value;save(path,config)


def validate_configuration(config_path,draft,*,legacy=False,enabled=None):
    """Read-only preflight: no config writes, hook loads or disconnections."""
    if not isinstance(draft,dict) or set(draft)!={'server_url','qq','wechat'}:raise ValueError('账号配置格式无效')
    root=Path(config_path).parent;base=tomllib.loads(Path(config_path).read_text(encoding='utf-8-sig'))
    if enabled is None:
        path=root/'data/gateway-preferences.json'
        enabled=json.loads(path.read_text(encoding='utf-8-sig')).get('enabled',{}) if path.exists() else {}
    result={'server_url':normalize_address(draft['server_url']),'qq':None,'wechat':None}
    if base.get('qq',{}).get('enabled'):
        choice=draft['qq']
        if choice is None and enabled.get('qq') is False:
            result['qq']=saved_configuration(root).get('qq')
        else:
            result['qq']=_qq_choice(base,choice,legacy)
            if not result['qq']['uin'] and enabled.get('qq') is False:raise ValueError('请先启用 QQ 接入，再识别所选账号')
    elif draft['qq'] is not None:raise ValueError('QQ 接入尚未配置')
    if base.get('wechat_native',{}).get('enabled'):
        from .wechat_accounts import discover,instances,selected
        path=(root/base['wechat_native']['config']).resolve()
        config=json.loads(path.read_text(encoding='utf-8'));choice=draft['wechat']
        if choice is None and enabled.get('wechat') is False:
            result['wechat']=saved_configuration(root).get('wechat');return result
        if (not isinstance(choice,dict) or set(choice)!={'account','pid'} or not isinstance(choice['account'],str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',choice['account']) or type(choice['pid']) is not int or choice['pid']<=0):
            raise ValueError('请刷新并选择已登录的微信账号')
        choices=discover(config,instances(config['exe_path']))
        matches=[row for row in choices if row['account']==choice['account'] and row['pid']==choice['pid']]
        if len(matches)!=1:raise ValueError('微信账号或进程已变化，请刷新后重新选择')
        result['wechat']={'account':choice['account'],'pid':choice['pid'],'bot_id':matches[0]['bot_id']}
    elif draft['wechat'] is not None:raise ValueError('微信接入尚未配置')
    return result


def _qq_choice(base,choice,legacy):
    if (not isinstance(choice,dict) or set(choice)!={'uin','pid'} or not isinstance(choice['uin'],str)
            or (choice['uin'] and not re.fullmatch(r'[1-9][0-9]{4,11}',choice['uin'])) or type(choice['pid']) is not int or choice['pid']<=0):
        raise ValueError('请刷新并选择已登录的 QQ 账号')
    from .snowluma import SnowLuma
    if not base['qq'].get('snowluma'):raise ValueError('QQ 账号选择需要配置 SnowLuma')
    from .desktop_controls import accounts
    snow=SnowLuma(base['qq']['snowluma'],base['qq']['bot_id'])
    choices=accounts(snow.request('/api/processes'))
    if not any(row['uin']==choice['uin'] and row['pid']==choice['pid'] for row in choices):raise ValueError('QQ 账号或进程已变化，请刷新后重新选择')
    if legacy and not choice['uin']:raise ValueError('旧版后台需要先在 Snow 管理页识别所选 QQ 账号')
    return dict(choice)


def persist_configuration(root,plan):
    save(Path(root)/'data/gateway-configuration.json',plan)


class ConfigurationController:
    def __init__(self,hub,status,desktop_controls):
        self.hub=hub;self.status=status;self.desktop=desktop_controls

    async def apply_section(self,request):
        """Reload one saved connection or switch one validated QQ account."""
        from .unified import QQAdapter, WeChatAdapter
        section=request.get('section');rid=request['request_id']
        async with self.desktop.lock:
            result={'request_id':rid,'phase':'running','error':''}
            self.status.value['configuration']=result
            try:
                config=tomllib.loads(self.hub.path.read_text(encoding='utf-8-sig'))
                if section=='server':
                    server=config['server']
                    address=normalize_address(server['url'])
                    if not server['token'].strip() or any(c in server['token'] for c in '\r\n'):
                        raise ValueError('服务端访问令牌无效')
                    self.hub.token=server['token']
                    self.hub.config['server']=server
                    await self.hub.reconnect_server(address)
                elif section=='qq':
                    adapter=self.hub.adapters.get('qq')
                    if not adapter or not adapter.snow:raise ValueError('请先应用 SnowLuma 配置')
                    choice=request.get('choice',{})
                    if not isinstance(choice,dict) or set(choice)!={'uin','pid'}:raise ValueError('QQ 账号无效')
                    from phoeyain_cli.connection_settings import write_qq_identity
                    from phoeyain_cli.snow_config import onebot
                    uin=choice['uin']
                    if not isinstance(uin,str) or (uin and not re.fullmatch(r'[1-9][0-9]{4,11}',uin)):
                        raise ValueError('QQ 账号无效')
                    if uin and uin!=adapter.account:
                        onebot(adapter.snow.directory/'config'/f'onebot_{uin}.json')
                    await self.desktop.select_account(adapter,adapter.snow,choice,
                        prepare=lambda account:write_qq_identity(self.hub.root,account,adapter.snow.directory))
                    result['selection']={'uin':adapter.account,'pid':adapter.snow.preferred_pid}
                elif section=='snow-password':
                    adapter=self.hub.adapters.get('qq')
                    if adapter and adapter.snow:
                        snow=adapter.snow
                        reference=config.get('qq',{}).get('snowluma',{}).get('settings_file')
                        if reference:snow.settings_file=Path(reference)
                        snow._token=None
                elif section in {'snow','wechat'}:
                    platform='qq' if section=='snow' else 'wechat'
                    wanted=bool(self.hub.policy.settings().get(platform+'_enabled'))
                    names=('qq','snow') if platform=='qq' else ('wechat',)
                    if platform=='qq':
                        next_adapter=QQAdapter(self.hub,config['qq'])
                    else:
                        path=(self.hub.root/config['wechat_native']['config']).resolve()
                        next_adapter=WeChatAdapter(self.hub,path)
                    if platform in self.hub.adapters:
                        await self.desktop.disable(*names)
                    if platform=='qq':
                        old=self.hub.adapters.get('qq')
                        if self.hub.snow_managed and old and old.snow and old.snow.directory!=next_adapter.snow.directory:
                            from .snow_process import stop_tree
                            await asyncio.to_thread(stop_tree,old.snow.directory)
                        self.hub.config['qq']=config['qq']
                        self.hub.qq_accounts=[]
                    else:self.hub.config['wechat_native']=config['wechat_native']
                    self.hub.adapters[platform]=next_adapter
                    self.hub.preferences.available.update(dict.fromkeys(names,True))
                    self.desktop.preferences(**dict.fromkeys(names,wanted))
                    for name in names:
                        if wanted:self.hub.request_connection(name)
                else:raise ValueError('未知配置项')
                result['phase']='done'
            except Exception as exc:
                result.update(phase='failed',error=str(exc) if isinstance(exc,ValueError) else '更新连接失败，请查看连接状态')

    async def execute(self,request):
        rid=request['request_id']
        def report(phase,error=''):
            self.status.value['configuration']={'request_id':rid,'phase':phase,'error':error}
        async with self.desktop.lock:
            report('validating')
            try:
                plan=await asyncio.to_thread(validate_configuration,self.hub.path,request['configuration'],enabled=dict(self.hub.preferences.enabled))
                wechat=self.hub.adapters.get('wechat');wechat_choice=plan['wechat']
                wechat_changed=bool(wechat_choice and wechat and (
                    wechat.account!=wechat_choice['bot_id'] or wechat.process_id not in {None,wechat_choice['pid']}))
                if plan['qq'] and not plan['qq']['uin']:
                    qq=self.hub.adapters['qq']
                    await self.desktop.select_account(qq,qq.snow,plan['qq'])
                    plan['qq']={'uin':qq.account,'pid':qq.snow.preferred_pid}
                await asyncio.to_thread(persist_configuration,self.hub.root,plan)
                report('reconnecting')
                failures=[]
                # A connection failure doesn't undo the user's desired settings.
                # All validation, including native-switch checks, preceded saving.
                try:await self.hub.reconnect_server(plan['server_url'])
                except Exception:failures.append('server')
                qq=self.hub.adapters.get('qq')
                if qq and plan['qq'] and self.hub.preferences.enabled['qq']:
                    try:
                        choice=plan['qq']
                        await self.desktop.select_account(qq,qq.snow,choice)
                        if self.hub.preferences.enabled['qq']:
                            self.hub.report('qq','connecting','正在应用连接配置')
                            if qq.socket is not None:await qq.socket.close()
                            self.hub.request_connection('qq')
                    except Exception:failures.append('qq')
                if wechat and wechat_choice and self.hub.preferences.enabled['wechat']:
                    try:
                        if wechat_changed:
                            await self.desktop.disable('wechat')
                            self.desktop.preferences(wechat=True);self.hub.request_connection('wechat')
                        elif wechat.queue is not None:
                            await wechat.reconnect_messages()
                        else:self.hub.request_connection('wechat')
                    except Exception:failures.append('wechat')
                for name in ('server','qq','wechat'):
                    if name in failures or not self.hub.preferences.enabled[name]:continue
                    for _ in range(100):
                        if self.status.value['components'][name]['phase']=='online':break
                        await asyncio.sleep(.1)
                    else:failures.append(name)
                labels={'server':'服务端','qq':'QQ','wechat':'微信'}
                if failures:report('failed','配置已保存，'+ '、'.join(labels[name] for name in dict.fromkeys(failures))+'暂未连通，请检查连接状态')
                else:report('done')
            except Exception as exc:
                message=str(exc) if isinstance(exc,ValueError) else '配置未应用，请检查账号、服务端地址和本机日志'
                report('failed',message)
