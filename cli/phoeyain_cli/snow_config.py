"""Read installed Snow configuration without changing its files or starting it."""
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from desktop_gateway.gateway import validate_url

def load(path):
    try:
        value=json.loads(Path(path).read_text(encoding='utf-8-sig'))
        if not isinstance(value,dict):raise ValueError()
        return value
    except (OSError,ValueError,TypeError):raise ValueError('无法读取 Snow 配置文件，请选择有效的 JSON 文件') from None

def host(value):
    if value in ('0.0.0.0','::','[::]',''):return '127.0.0.1'
    if value not in ('127.0.0.1','localhost','::1'):raise ValueError('Snow 接口必须使用本机地址')
    return '['+value+']' if ':' in value else value

def port(value):
    if type(value) is not int or not 1<=value<=65535:raise ValueError('Snow 配置端口无效')
    return value

def runtime_directory(path):
    directory=Path(path).expanduser().resolve()
    if not (directory/'index.mjs').is_file() and (directory/'runtime/index.mjs').is_file():directory=directory/'runtime'
    if not (directory/'node.exe').is_file() or not (directory/'index.mjs').is_file():raise ValueError('请选择 SnowLuma 目录（包含 node.exe 和 index.mjs），也可选择其上级目录')
    return directory

def discover(path,account=''):
    directory=runtime_directory(path);config=directory/'config'
    result={'snow_directory':str(directory),'accounts':[],'selected':'','warnings':[]}
    settings=load(config/'runtime.json') if (config/'runtime.json').is_file() else {}
    if settings.get('webuiTls',{}).get('enabled'):raise ValueError('当前管理接口适配仅支持本机 HTTP')
    result['snow_api']='http://'+host(settings.get('webuiHost','127.0.0.1'))+':'+str(port(settings.get('webuiPort',5099)))
    for candidate in sorted(config.glob('onebot_*.json')):
        if not re.fullmatch(r'onebot_[1-9][0-9]{4,11}\.json',candidate.name):continue
        try:
            info=onebot(candidate)
            result['accounts'].append({'qq_id':info['qq_id'],'path':str(candidate.resolve())})
        except ValueError:result['warnings'].append(candidate.name+' 暂无可用的 QQ WebSocket 配置')
    ids={row['qq_id'] for row in result['accounts']}
    if account in ids:result['selected']=account
    elif len(ids)==1:result['selected']=next(iter(ids))
    elif not ids:result['warnings'].append('尚未找到可用的账号配置，请先在 Snow 中配置 QQ WebSocket 接口。')
    else:result['warnings'].append('发现多个账号，请选择配置账号。')
    return result

def management(path):
    path=Path(path).resolve();value=load(path)
    password=value.get('password')
    if not isinstance(password,str) or not password:raise ValueError('请选择含 password 的本机管理凭据文件；webui.json 的密码哈希不能用于登录')
    url=value.get('url')
    if not url:
        runtime=path.parent/'runtime.json'
        settings=load(runtime) if runtime.exists() else {}
        if settings.get('webuiTls',{}).get('enabled'):raise ValueError('当前管理接口适配仅支持本机 HTTP')
        url='http://'+host(settings.get('webuiHost','127.0.0.1'))+':'+str(port(settings.get('webuiPort',5099)))
    parsed=urlsplit(url)
    if parsed.scheme!='http' or parsed.hostname not in ('127.0.0.1','localhost','::1') or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('','/'):
        raise ValueError('Snow 管理地址必须是本机 HTTP 地址')
    return {'snow_credentials':str(path),'snow_api':url.rstrip('/')}

def onebot(path):
    path=Path(path).resolve();value=load(path)
    networks=value.get('networks',{});candidates=[]
    for row in networks.get('wsServers',[]):candidates.append(('ws',row))
    for row in networks.get('httpServers',[]):
        if row.get('enableWebSocket'):candidates.append(('ws',row))
    usable=[]
    for scheme,row in candidates:
        if row.get('enabled') is False:continue
        token=row.get('accessToken','')
        if not isinstance(token,str) or not token.strip():continue
        endpoint=row.get('path','') or ''
        if not isinstance(endpoint,str) or (endpoint and not endpoint.startswith('/')):raise ValueError('OneBot 接口路径无效')
        url=validate_url(scheme+'://'+host(row.get('host','127.0.0.1'))+':'+str(port(row.get('port',3001)))+endpoint,local=True)
        usable.append((url,token))
    if not usable:raise ValueError('配置中没有带访问令牌的正向 WebSocket 接口')
    # Dedicated wsServers have precedence; do not guess between multiple peers.
    dedicated=[r for r in networks.get('wsServers',[]) if r.get('enabled') is not False and r.get('accessToken')]
    if len(dedicated)>1 or (not dedicated and len(usable)>1):raise ValueError('发现多个 WebSocket 接口，请在 Snow 配置中明确启用一个接口')
    url,token=usable[0]
    result={'qq_config':str(path),'qq_url':url,'qq_token':token}
    match=re.fullmatch(r'onebot_([1-9][0-9]{4,11})\.json',path.name)
    if match:result['qq_id']=match[1]
    directory=path.parent.parent
    if (directory/'node.exe').is_file() and (directory/'index.mjs').is_file():result['snow_directory']=str(directory)
    return result
