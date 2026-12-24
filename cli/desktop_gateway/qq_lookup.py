"""Read-only number lookup over the local QQ API; never forwards results."""
import argparse
import asyncio
import json
from pathlib import Path
import re
import uuid
from .local_tools import save


async def lookup(config,account,query):
    if not isinstance(query,str) or not re.fullmatch(r'[1-9][0-9]{4,11}',query):raise ValueError('请输入有效的 QQ 号码')
    from phoeyain_cli.snow_config import onebot
    settings=onebot(config)
    if settings.get('qq_id')!=account:raise ValueError('QQ 配置账号已变化，请重新选择')
    from websockets.asyncio.client import connect
    async with asyncio.timeout(25):
        async with connect(settings['qq_url'],additional_headers={'Authorization':'Bearer '+settings['qq_token']},
                           proxy=None,open_timeout=5,max_size=8_000_000) as socket:
            async def rpc(action):
                echo='local-lookup:'+uuid.uuid4().hex
                await socket.send(json.dumps({'action':action,'params':{},'echo':echo}))
                while True:
                    value=json.loads(await socket.recv())
                    if value.get('echo')!=echo:continue
                    if value.get('status')!='ok' or value.get('retcode',0)!=0:raise ValueError('QQ 查询接口未成功返回，请确认 QQ 已连接')
                    return value.get('data')
            identity=await rpc('get_login_info')
            if not isinstance(identity,dict) or str(identity.get('user_id'))!=account:raise ValueError('QQ 接口账号与所选账号不一致')
            result=[]
            for action,kind,id_key,name_key in [('get_group_list','group','group_id','group_name'),('get_friend_list','private','user_id','nickname')]:
                rows=await rpc(action)
                if not isinstance(rows,list):raise ValueError('QQ 名单格式无效')
                for row in rows:
                    if isinstance(row,dict) and str(row.get(id_key))==query:
                        result.append({'id':query,'kind':kind,'name':str(row.get('remark') or row.get(name_key) or query)[:100]})
                        break
            return result


def main(argv=None):
    parser=argparse.ArgumentParser()
    for name in ('config','account','query','output','request-id'):parser.add_argument('--'+name,required=True)
    args=parser.parse_args(argv)
    try:result={'ok':True,'items':asyncio.run(lookup(args.config,args.account,args.query))}
    except Exception as exc:result={'ok':False,'error':str(exc) if isinstance(exc,ValueError) else 'QQ 查询失败，请确认 Snow 和 QQ 接口已连接后重试'}
    save(Path(args.output),{**result,'request_id':args.request_id})
