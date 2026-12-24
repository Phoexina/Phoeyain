"""Machine-local configuration; no credentials are part of the executable."""
import hashlib
import json
from pathlib import Path
import re
import tomllib

from bridge.gateway import validate_url
from bridge.local_tools import save
from bridge.server_settings import normalize_address


CONNECTION_FIELDS = {
    'server': ('server_url', 'server_token'),
    'snow': ('snow_directory', 'snow_api', 'snow_password', 'qq_config', 'qq_url', 'qq_token', 'qq_id', 'qq_enabled'),
    'wechat': ('wechat_exe', 'wechat_root', 'wechat_account', 'wechat_id', 'wechat_enabled'),
}
CHANNEL_FIELDS = {
    'qq': ('qq_channels', 'qq_contacts', 'qq_channel_names'),
    'wechat': ('wechat_groups', 'wechat_contacts', 'wechat_channel_names'),
}


def save_channel_rows(root, platform, account, rows):
    """Persist the allowlist and history requests together for the selected account."""
    from .channel_history import update_requests
    from .channel_policy import channel_ids
    from .portable_config import read

    saved = load_settings(root)
    key = platform + '_id'
    if not saved.get(key) or account != saved[key]:
        raise ValueError('请先在连接页应用对应账号。')

    groups = channel_ids([r['id'] for r in rows if r['kind'] == 'group'], platform)
    contacts = channel_ids([r['id'] for r in rows if r['kind'] == 'private'], platform, 'private')
    names = {
        (r['kind'] + ':' if platform == 'qq' else '') + r['id']: r['name']
        for r in rows
    }
    values = (groups if platform == 'qq' else '\n'.join(groups), contacts, names)
    changes = dict(zip(CHANNEL_FIELDS[platform], values))
    before = (read(root) or {}).get('settings', saved)
    changes['channel_history_requests'] = update_requests(before, {**saved, **changes}, platform)
    return save_portable_fields(root, changes)


def save_portable_fields(root, changes):
    from .portable_config import bind, path, read, update
    if path(root) is None:
        bind(root, Path(root)/'PhoeyainCli.json')
    values = {**read(root)['settings'], **changes}
    update(root, settings=values)
    return values


def write_section(root, scope, changes):
    """Persist only the selected section, keeping credentials off the command pipe."""
    from .portable_config import path as portable_path
    from bridge.configuration import persist_configuration, saved_configuration
    root = Path(root)
    path = root/'desktop.local.toml'
    previous = load_settings(root)
    values = {**previous, **changes}
    wechat_selection=None
    if scope=='wechat' and previous['wechat_id']!=values['wechat_id']:
        values.update(wechat_groups='',wechat_contacts=[],wechat_channel_names={})
    if not path.exists():
        if scope != 'server':raise ValueError('请先应用服务端配置')
        return write_settings(root, values)
    if scope == 'server':
        values['server_url'] = normalize_address(values['server_url'])
        token = values['server_token']
        if not token.strip() or any(c in token for c in '\r\n'):raise ValueError('请填写有效的服务端访问令牌')
        sections = {'server': {'url': values['server_url'], 'token': token}}
    else:
        flags = {'qq_enabled': scope == 'snow', 'wechat_enabled': scope == 'wechat'}
        values, native = validate_settings(root, {**values, **flags})
        values.update({key: changes.get(key, previous[key]) for key in flags})
        if scope == 'snow':
            sections = {'qq': {'enabled': True, 'url': values['qq_url'], 'token': values['qq_token'], 'bot_id': values['qq_id']},
                        'qq.snowluma': {'directory': values['snow_directory'], 'api_url': values['snow_api'],
                                        'settings_file': str(portable_path(root) or root/'PhoeyainCli.json')}}
        else:
            runtime=tomllib.loads(path.read_text(encoding='utf-8-sig'))
            native_path=root/runtime.get('wechat_native',{}).get('config','wechat.local.json')
            previous_native=json.loads(native_path.read_text(encoding='utf-8-sig')) if native_path.exists() else None
            if previous_native and (Path(native['db_root'])/previous_native['account']/'db_storage').is_dir():
                native.update(account=previous_native['account'],bot_id=previous_native['bot_id'])
            wechat_selection={'account':values['wechat_account'],'bot_id':values['wechat_id'],'pid':changes.get('process_id')}
            save(native_path, native)
            sections = {'wechat_native': {'enabled': True, 'config': str(native_path.relative_to(root)) if native_path.is_relative_to(root) else str(native_path)}}

    write_runtime_sections(path,sections)
    plan=saved_configuration(root)
    plan.setdefault('server_url',previous['server_url'])
    if scope=='server':plan['server_url']=values['server_url']
    elif scope=='snow':
        plan['qq']=None
        (root/'data/qq-account.json').unlink(missing_ok=True)
    else:
        plan['wechat']=wechat_selection
        (root/'data/wechat-account.json').unlink(missing_ok=True)
    persist_configuration(root,plan)
    keys=CONNECTION_FIELDS[scope]
    if scope=='snow' and previous['qq_id']!=values['qq_id']:
        values.update(qq_channels=[],qq_contacts=[],qq_channel_names={});keys+=CHANNEL_FIELDS['qq']
    if scope=='wechat' and previous['wechat_id']!=values['wechat_id']:
        values.update(wechat_groups='',wechat_contacts=[],wechat_channel_names={});keys+=CHANNEL_FIELDS['wechat']
    return save_portable_fields(root,{key:values[key] for key in keys})


def write_runtime_sections(path,sections):
    text=path.read_text(encoding='utf-8-sig')
    for section,fields in sections.items():
        header=f'[{section}]'
        formatted=header+'\n'+''.join(f'{key} = {json.dumps(value,ensure_ascii=False)}\n' for key,value in fields.items())+'\n'
        pattern=rf'(?m)^{re.escape(header)}[^\n]*\n(?:(?!^\[).|\n)*'
        if re.search(pattern,text):text=re.sub(pattern,lambda match:formatted,text,count=1)
        else:text=text.rstrip()+'\n\n'+formatted
    tomllib.loads(text)
    temporary=path.with_suffix('.section.tmp');temporary.write_text(text,encoding='utf-8');temporary.replace(path)


def write_qq_identity(root,account,directory):
    from .snow_config import onebot
    path=Path(directory)/'config'/f'onebot_{account}.json'
    values=onebot(path)
    saved=load_settings(root)
    if saved['qq_id']!=account:values.update(qq_channels=[],qq_contacts=[],qq_channel_names={})
    write_runtime_sections(Path(root)/'desktop.local.toml',{'qq':{
        'enabled':True,'url':values['qq_url'],'token':values['qq_token'],'bot_id':account}})
    save_portable_fields(root,values)
    return values


def point_snow_settings(root):
    """Switch only the auth reference; leave active transports and selections alone."""
    from .portable_config import path as config_path,read
    path=Path(root)/'desktop.local.toml';portable=read(root)
    if not path.exists() or not portable or not portable['settings'].get('snow_password'):return
    text=path.read_text(encoding='utf-8-sig')
    pattern=r'(?m)^\[qq\.snowluma\][^\n]*\n(?P<body>(?:(?!^\[).|\n)*)'
    def replace(match):
        body=re.sub(r'(?m)^(?:credentials_file|password|settings_file)\s*=.*\n?','',match['body'])
        return '[qq.snowluma]\nsettings_file = '+json.dumps(str(config_path(root)),ensure_ascii=False)+'\n'+body
    changed=re.sub(pattern,replace,text)
    if changed!=text:
        temporary=path.with_suffix('.auth.tmp');temporary.write_text(changed,encoding='utf-8');temporary.replace(path)


def load_settings(root):
    value={'server_url':'ws://127.0.0.1:18710','server_token':'','qq_enabled':False,'qq_id':'',
        'qq_url':'ws://127.0.0.1:3001','qq_token':'','snow_directory':'','snow_api':'http://127.0.0.1:5099',
        'snow_password':'','qq_config':'','qq_channels':[],'qq_contacts':[],'wechat_enabled':False,'wechat_exe':'','wechat_root':'',
        'wechat_account':'','wechat_id':'','wechat_groups':'','wechat_contacts':[],'wechat_channel_names':{}}
    from .portable_config import read
    portable=read(root)
    if portable is not None:return {**value,**portable['settings']}
    path=Path(root)/'desktop.local.toml'
    if not path.exists():return value
    config=tomllib.loads(path.read_text(encoding='utf-8-sig'));server=config['server'];qq=config.get('qq',{});snow=qq.get('snowluma',{})
    value.update(server_url=server['url'],server_token=server['token'],qq_enabled=bool(qq.get('enabled')),
        qq_id=qq.get('bot_id',''),qq_url=qq.get('url',value['qq_url']),qq_token=qq.get('token',''),
        snow_directory=snow.get('directory',''),snow_api=snow.get('api_url',value['snow_api']),snow_credentials=snow.get('credentials_file',''))
    from .portable_config import migrate_snow_password
    value['snow_password']=snow.get('password','')
    if snow.get('settings_file'):
        try:value['snow_password']=json.loads(Path(snow['settings_file']).read_text(encoding='utf-8-sig'))['settings']['snow_password']
        except (OSError,ValueError,KeyError,TypeError):pass
    value=migrate_snow_password(value)
    candidate=Path(value['snow_directory'])/'config'/('onebot_'+value['qq_id']+'.json')
    if value['snow_directory'] and candidate.is_file():value['qq_config']=str(candidate.resolve())
    native=config.get('wechat_native',{});value['wechat_enabled']=bool(native.get('enabled'))
    if native.get('config') and (Path(root)/native['config']).exists():
        from bridge.wechat_accounts import selected
        wx=selected((Path(root)/native['config']).resolve())
        value.update(wechat_exe=wx.get('exe_path',''),wechat_root=wx.get('db_root',''),wechat_account=wx.get('account',''),
            wechat_id=wx.get('bot_id',''),wechat_groups='\n'.join(v for v in wx.get('groups',[]) if v.endswith('@chatroom')),
            wechat_contacts=[v for v in wx.get('groups',[]) if not v.endswith('@chatroom')])
    return value


def supported_wechat_dll(executable):
    from bridge.wechat_transport import wechat_version_profiles

    exe=Path(executable).expanduser().resolve()
    if exe.name.casefold()!='weixin.exe' or not exe.is_file():raise ValueError('请选择 Windows 微信的 Weixin.exe')
    profiles=wechat_version_profiles()
    for version,profile in reversed(tuple(profiles.items())):
        path=exe.parent/version/'Weixin.dll'
        if not path.is_file():continue
        with path.open('rb') as stream:actual=hashlib.file_digest(stream,'sha256').hexdigest()
        if actual==profile['sha256']:return str(path),actual
    raise ValueError('此微信版本暂不支持。已适配版本：'+'、'.join(profiles))


def validate_settings(root,value):
    from .portable_config import migrate_snow_password
    root=Path(root);value=migrate_snow_password(value);value['server_url']=normalize_address(value.get('server_url'))
    from bridge.channel_policy import channel_ids
    value['qq_channels']=channel_ids(value.get('qq_channels',[]),'qq')
    value['qq_contacts']=channel_ids(value.get('qq_contacts',[]),'qq','private')
    value['wechat_contacts']=channel_ids(value.get('wechat_contacts',[]),'wechat','private')
    if value.get('qq_enabled'):
        from .snow_config import onebot
        if value.get('qq_config'):value.update(onebot(value['qq_config']))
    for key,title in [('server_token','服务端访问令牌')]+([('qq_token','QQ 接口访问令牌')] if value.get('qq_enabled') else []):
        if not isinstance(value.get(key),str) or not value[key].strip() or any(c in value[key] for c in '\r\n'):raise ValueError('请填写有效的'+title)
    native=None
    if value.get('qq_enabled'):
        if not re.fullmatch(r'[1-9][0-9]{4,11}',value.get('qq_id','').strip()):raise ValueError('请填写已登录 Bot 的 QQ 号')
        value['qq_url']=validate_url(value['qq_url'].strip(),local=True)
        directory=Path(value['snow_directory']).expanduser().resolve()
        if not (directory/'index.mjs').is_file() and (directory/'runtime/index.mjs').is_file():directory=directory/'runtime'
        if not (directory/'node.exe').is_file() or not (directory/'index.mjs').is_file():raise ValueError('SnowLuma 目录应包含 node.exe 和 index.mjs')
        value['snow_directory']=str(directory)
        if not isinstance(value.get('snow_password'),str) or not value['snow_password']:
            raise ValueError('请首次填写 Snow 管理密码，保存后自动登录')
        from bridge.snowluma import SnowLuma
        SnowLuma({'directory':value['snow_directory'],'api_url':value['snow_api'],'password':value['snow_password']},value['qq_id'])
    if value.get('wechat_enabled'):
        dll,digest=supported_wechat_dll(value['wechat_exe'])
        account=value['wechat_account'].strip();db_root=Path(value['wechat_root']).expanduser().resolve()
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',account) or not (db_root/account/'db_storage').is_dir():raise ValueError('请选择包含 db_storage 的微信账号资料目录')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',value['wechat_id'].strip()):raise ValueError('请填写所选账号的微信 ID（wxid）')
        groups=list(dict.fromkeys(v for v in re.split(r'[\s,，;；]+',value['wechat_groups']) if v))
        if any(not re.fullmatch(r'[1-9][0-9]{3,30}@chatroom',group) for group in groups):raise ValueError('请选择有效的微信频道')
        native={'desktop_config':'desktop.local.toml','exe_path':str(Path(value['wechat_exe']).resolve()),'dll_path':dll,'dll_sha256':digest,
            'db_root':str(db_root),'account':account,'bot_id':value['wechat_id'].strip(),'groups':groups+value['wechat_contacts'],'background_originals':True}
    return value,native


def write_settings(root,value):
    root=Path(root);value,native=validate_settings(root,value);root.mkdir(parents=True,exist_ok=True)
    from .portable_config import path as config_path,bind
    if config_path(root) is None:bind(root,root/'PhoeyainCli.json')
    path=root/'desktop.local.toml'
    if not path.exists():
        from bridge.channel_history import update_requests

        # Imported selections are new to this runtime, even though they are
        # already present in the portable configuration.
        requests={}
        for platform in ('qq','wechat'):
            if value.get(platform+'_id'):
                requests=update_requests({'channel_history_requests':requests},value,platform)
        value['channel_history_requests']=requests
    quote=lambda v:json.dumps(str(v),ensure_ascii=False)
    truth=lambda v:'true' if v else 'false'
    text=f'[server]\nurl = {quote(value["server_url"])}\ntoken = {quote(value["server_token"])}\n\n'
    text+=f'[qq]\nenabled = {truth(value["qq_enabled"])}\nurl = {quote(value["qq_url"])}\ntoken = {quote(value["qq_token"])}\nbot_id = {quote(value["qq_id"].strip())}\n\n'
    text+=f'[wechat_native]\nenabled = {truth(value["wechat_enabled"])}\nconfig = "wechat.local.json"\n'
    text+=f'\n[privacy]\nsettings_file = {quote(config_path(root))}\n'
    if value['qq_enabled']:
        text+=f'\n[qq.snowluma]\ndirectory = {quote(value["snow_directory"])}\napi_url = {quote(value["snow_api"])}\nsettings_file = {quote(config_path(root))}\n'
    if native:save(root/'wechat.local.json',native)
    # Old saved selections must not override a newly chosen machine/account.
    from bridge.configuration import persist_configuration
    persist_configuration(root,{'server_url':value['server_url'],'qq':None,'wechat':None})
    for name in ['qq-account.json','wechat-account.json']:(root/'data'/name).unlink(missing_ok=True)
    preferences=root/'data/gateway-preferences.json'
    from .portable_config import read
    portable=read(root)
    seconds=portable.get('retry_seconds',30) if portable else (json.loads(preferences.read_text(encoding='utf-8')).get('retry_seconds',30) if preferences.exists() else 30)
    save(preferences,{'retry_seconds':seconds,'enabled':{'server':True,'snow':bool(value['qq_enabled']),'qq':bool(value['qq_enabled']),'wechat':bool(value['wechat_enabled'])}})
    temporary=path.with_suffix('.tmp');temporary.write_text(text,encoding='utf-8')
    from .portable_config import update
    update(root,settings=value)
    temporary.replace(path)
    return value
