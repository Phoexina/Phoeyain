"""One editable JSON beside the delivery EXE; operational state stays in cache."""
import json
from pathlib import Path
from desktop_gateway.local_tools import save

_paths={}

def migrate_snow_password(settings):
    """One-time import only; new operation never needs the old credential file."""
    settings=dict(settings)
    legacy=settings.pop('snow_credentials',None)
    if legacy and not settings.get('snow_password'):
        try:
            password=json.loads(Path(legacy).read_text(encoding='utf-8-sig')).get('password')
            if isinstance(password,str) and password:settings['snow_password']=password
        except (OSError,ValueError,AttributeError):pass
    return settings

def path(root):return _paths.get(str(Path(root).resolve()))

def bind(root,path,*,legacy_root=False):
    root=Path(root).resolve();path=Path(path).resolve()
    if not path.exists():
        from .connection_settings import load_settings
        value={'version':1,'settings':load_settings(root),'retry_seconds':30}
        if legacy_root:value['runtime_root']=str(root)
        save(path,value)
    value=json.loads(path.read_text(encoding='utf-8-sig'))
    if value.get('version')!=1 or not isinstance(value.get('settings'),dict):raise ValueError('PhoeyainCli.json 格式无效')
    migrated=migrate_snow_password(value['settings'])
    if migrated!=value['settings']:
        value['settings']=migrated;save(path,value)
    _paths[str(root)]=path
    return value

def read(root):
    path=_paths.get(str(Path(root).resolve()))
    return json.loads(path.read_text(encoding='utf-8-sig')) if path else None

def update(root,settings=None,preferences=None):
    value=read(root)
    if value is None:return
    if settings is not None:value['settings']=settings
    if preferences is not None:
        value['retry_seconds']=preferences['retry_seconds']
        for key in ('qq','wechat'):value['settings'][key+'_enabled']=preferences['enabled'][key]
    save(_paths[str(Path(root).resolve())],value)
