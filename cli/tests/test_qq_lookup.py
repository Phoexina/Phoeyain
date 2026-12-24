import asyncio
import json
import pytest
from websockets.asyncio.server import serve
from desktop_gateway.qq_lookup import lookup


def test_number_lookup_checks_identity_and_does_not_send_or_add(tmp_path,monkeypatch):
    async def run():
        calls=[]
        async def backend(socket):
            async for raw in socket:
                v=json.loads(raw);calls.append(v['action'])
                data={'get_login_info':{'user_id':123456789},'get_group_list':[{'group_id':987654321,'group_name':'Group'}],
                      'get_friend_list':[{'user_id':987654321,'remark':'Friend'}]}[v['action']]
                await socket.send(json.dumps({'status':'ok','data':data,'echo':v['echo']}))
        async with serve(backend,'127.0.0.1',0) as server:
            port=server.sockets[0].getsockname()[1]
            monkeypatch.setattr('phoeyain_cli.snow_config.onebot',lambda _: {'qq_id':'123456789','qq_url':f'ws://127.0.0.1:{port}','qq_token':'fake'})
            rows=await lookup('unused','123456789','987654321')
            assert rows==[{'id':'987654321','kind':'group','name':'Group'},{'id':'987654321','kind':'private','name':'Friend'}]
            with pytest.raises(ValueError,match='已变化'):await lookup('unused','111111111','987654321')
        assert calls==['get_login_info','get_group_list','get_friend_list']
    asyncio.run(run())
