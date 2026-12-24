"""Read-only account discovery and validated selection. Does not import Frida."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib
from phoeyain_cli.runtime import external_output


def process_rows():
    command="[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); Get-CimInstance Win32_Process -Filter \"Name='Weixin.exe'\" | Select-Object ProcessId,ExecutablePath,CommandLine | ConvertTo-Json -Compress"
    raw=external_output(['powershell','-NoProfile','-NonInteractive','-Command',command],timeout=15,
        stdin=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    rows=json.loads(raw.decode('utf-8-sig') or '[]');rows=rows if isinstance(rows,list) else [rows]
    return [r for r in rows if isinstance(r,dict) and r.get('ExecutablePath')
            and '--type=' not in (r.get('CommandLine') or '') and '--user-lib-dir' not in (r.get('CommandLine') or '')]

def instances(executable):
    expected=str(Path(executable).resolve()).casefold()
    return [int(r['ProcessId']) for r in process_rows() if str(Path(r['ExecutablePath']).resolve()).casefold()==expected]

def auto_paths(config):
    config=dict(config)
    if not config.get('exe_path') or not Path(config['exe_path']).is_file():
        rows=process_rows();paths={str(Path(row['ExecutablePath']).resolve()) for row in rows}
        if len(paths)!=1:raise ValueError('未能自动识别微信程序，请先登录微信或手动选择程序')
        config['exe_path']=next(iter(paths))
    if not config.get('db_root') or not Path(config['db_root']).is_dir():
        from .vendor.replica_db import auto_detect_db_dir
        config['db_root']=auto_detect_db_dir() or ''
    if not config['db_root']:raise ValueError('未能自动识别微信资料目录，请手动选择')
    config.setdefault('account','');config.setdefault('bot_id','')
    return config


def discover(config,pids):
    root=Path(config['db_root']).resolve();items=[]
    if not root.is_dir():return items
    for path in sorted(root.iterdir()):
        if not path.is_dir() or path.is_symlink() or not path.resolve().is_relative_to(root) or not (path/'db_storage').is_dir():continue
        # Folder naming is a hint, not identity proof. Reader authentication is
        # still required before attaching/sending after a reconnect.
        bot_id=config['bot_id'] if path.name==config['account'] else re.sub(r'_[A-Za-z0-9]{4}$','',path.name)
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',bot_id):continue
        for pid in pids or [None]:
            items.append({'account':path.name,'bot_id':bot_id,'pid':pid,'configured':path.name==config['account'],
                          'verified':False,'label':bot_id+(' · PID '+str(pid) if pid else ' · 尚未登录')})
    return items


def selection_path(config_path):return config_path.parent/'data'/'wechat-account.json'


def selected(config_path,base=None):
    config=dict(base or json.loads(config_path.read_text(encoding='utf-8')))
    path=selection_path(config_path)
    from .configuration import saved_configuration
    root=(config_path.parent/config.get('desktop_config','desktop.local.toml')).resolve().parent
    value=saved_configuration(root).get('wechat')
    if not value:
        if not path.exists():return config
        value=json.loads(path.read_text(encoding='utf-8'))
    account=value.get('account');pid=value.get('pid')
    root=Path(config['db_root']).resolve()
    if not isinstance(account,str) or Path(account).name!=account or not account or account in {'.','..'}:raise ValueError('Invalid WeChat selection')
    profile=(root/account).resolve()
    if not profile.is_relative_to(root) or not (profile/'db_storage').is_dir():raise ValueError('WeChat profile no longer available')
    if not isinstance(value.get('bot_id'),str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',value['bot_id']):raise ValueError('Invalid WeChat identity')
    if pid is not None and (type(pid) is not int or pid<=0):raise ValueError('Invalid WeChat process')
    config.update(account=account,bot_id=value['bot_id'],process_id=pid)
    return config


def save_selection(config_path,config,items,account,pid):
    matches=[row for row in items if row['account']==account and row['pid']==pid]
    if len(matches)!=1:raise ValueError('微信资料或进程已变化，请刷新后重新选择')
    row=matches[0]
    if pid is None:raise ValueError('请先在微信中登录所选账号')
    path=selection_path(config_path);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix('.tmp')
    temporary.write_text(json.dumps({'account':row['account'],'bot_id':row['bot_id'],'pid':pid},ensure_ascii=False),encoding='utf-8')
    os.replace(temporary,path)
    from .configuration import update_saved_selection
    root=(config_path.parent/config.get('desktop_config','desktop.local.toml')).resolve().parent
    update_saved_selection(root,'wechat',{'account':row['account'],'bot_id':row['bot_id'],'pid':pid})
    return row


def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('--desktop',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path);parser.add_argument('--account');parser.add_argument('--pid',type=int)
    parser.add_argument('--exe');parser.add_argument('--db-root')
    args=parser.parse_args(argv)
    try:
        desktop=tomllib.loads(args.desktop.read_text(encoding='utf-8-sig')) if args.desktop.exists() else {}
        config_path=(args.desktop.parent/desktop.get('wechat_native',{}).get('config','wechat.local.json')).resolve()
        config=json.loads(config_path.read_text(encoding='utf-8')) if config_path.exists() else {}
        if args.exe:config['exe_path']=args.exe
        if args.db_root:config['db_root']=args.db_root
        config=auto_paths(config);items=discover(config,instances(config['exe_path']))
        if not config.get('account') and len(items)==1:config.update(account=items[0]['account'],bot_id=items[0]['bot_id'])
        current=selected(config_path,config) if config_path.exists() else config
        result={'ok':True,'items':items,'selected':current['account'],'selected_pid':current.get('process_id'),
                'configured_account':config['account'],'requires_reconnect':current['account']!=config['account'],
                'exe_path':config['exe_path'],'db_root':config['db_root']}
        if args.account is not None:
            row=save_selection(config_path,config,items,args.account,args.pid)
            result.update(selected=row['account'],selected_pid=row['pid'],saved=True,requires_reconnect=True)
    except Exception:
        result={'ok':False,'error':'微信账号读取或保存失败，请确认账号已登录、资料目录可用后刷新'}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    temporary=args.output.with_suffix('.tmp');temporary.write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8');os.replace(temporary,args.output)


if __name__=='__main__':main()
