"""Local-only nickname lookup. Reads selected account DB; never attaches a DLL."""
import argparse
import json
from pathlib import Path
import re
from .local_tools import save


def lookup(root,draft,query):
    if not isinstance(query,str) or not query.strip() or len(query)>80:raise ValueError('请输入要查找的微信名称')
    from .wechat_accounts import auto_paths,instances
    config=auto_paths(draft)
    account=config.get('account','');base=Path(config['db_root']).resolve()
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',account) or not (base/account/'db_storage').is_dir():raise ValueError('请先选择已登录的微信账号')
    pids=instances(config['exe_path']);pid=config.get('process_id')
    if pid not in pids:
        if len(pids)!=1:raise ValueError('请先选择已登录的微信进程')
        pid=pids[0]
    from phoeyain_cli.connection_settings import supported_wechat_dll
    supported_wechat_dll(config['exe_path'])
    from .wechat_transport import build_reader
    reader=build_reader(config,pid,Path(root)/'data/wechat-lookup')
    identity=reader.get_self_info()
    if identity.get('username')!=config['bot_id']:raise ValueError('微信账号身份尚未核对成功')
    result=[]
    from .channel_policy import channel_ids
    for row in reader.search_contact(query.strip()):
        uid=row['username'];kind='group' if uid.endswith('@chatroom') else 'private'
        if uid==config['bot_id']:continue
        try:channel_ids([uid],'wechat',kind)
        except ValueError:continue
        result.append({'id':uid,'name':row.get('remark') or row.get('nick_name') or uid,'kind':kind})
    return result


def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('--draft',type=Path,required=True)
    parser.add_argument('--root',type=Path,required=True);parser.add_argument('--query',required=True)
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--request-id',required=True);args=parser.parse_args(argv)
    try:
        draft=json.loads(args.draft.read_text(encoding='utf-8'))
        result={'ok':True,'items':lookup(args.root,draft,args.query)}
    except Exception as exc:result={'ok':False,'error':str(exc) if isinstance(exc,ValueError) else '本机微信资料暂时无法读取，请确认账号已登录后重试'}
    finally:args.draft.unlink(missing_ok=True)
    save(args.output,{**result,'request_id':args.request_id})
