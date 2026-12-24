"""Read-only Snow probes and browser login; never loads hooks or starts a client."""
import argparse
import json
import os
from pathlib import Path
import time
import tomllib
import uuid
from .snowluma import SnowLuma


def save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    temporary.write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8')
    os.replace(temporary,path)


def main(argv=None,cancel_event=None):
    parser=argparse.ArgumentParser();parser.add_argument('--config',required=True,type=Path)
    parser.add_argument('--state',required=True,type=Path);parser.add_argument('--action',choices=['probe','open'],required=True)
    args=parser.parse_args(argv);state=args.state if args.action=='probe' else args.state.with_name('snow-browser-status.json')
    try:
        config=tomllib.loads(args.config.read_text(encoding='utf-8-sig'));qq=config.get('qq',{})
        if not qq.get('snowluma'):
            save(state,{'phase':'disabled','error':'未配置 SnowLuma','updated_at':time.time()});return
        snow=SnowLuma(qq['snowluma'],qq['bot_id'])
        value=snow.request('/api/processes')
        try:
            bot=snow.bot(value);hook='Bot QQ 已挂接' if bot.get('status')=='online' else 'Bot QQ 尚未挂接'
        except Exception:hook='尚未找到唯一的 Bot QQ 登录实例'
        save(state,{'phase':'online','error':'','hook':hook,'updated_at':time.time()})
        if args.action=='open':
            from .snow_web import SnowBrowser
            browser=SnowBrowser(snow);browser.start();browser.wait(cancel_event)
    except Exception:
        # Exception text may contain request URLs/credentials: publish only a
        # fixed error. This helper must never disturb the running gateway.
        save(state,{'phase':'offline','error':'SnowLuma 检查或网页登录失败，请确认管理服务和本机凭据可用','updated_at':time.time()})


if __name__=='__main__':main()
