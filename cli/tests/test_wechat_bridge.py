import asyncio
import json
import sqlite3
from datetime import timedelta
from unittest.mock import AsyncMock
from types import SimpleNamespace
import pytest
from desktop_gateway.wechat import Journal,event_id,serve_connection
from desktop_gateway.wechat_group_names import group_nicknames
from desktop_gateway.wechat_transport import message_body,mention_targets,sticker_images,system_notice

GROUP='123456789@chatroom'
SESSION='wechat:group:'+GROUP




def test_bridge_journal_never_blindly_replays_an_uncertain_send(tmp_path):
    journal=Journal(tmp_path/'state.db')
    assert journal.reserve('one','payload') is None
    restarted=Journal(tmp_path/'state.db')
    assert restarted.reserve('one','payload')['success'] is False
    restarted.complete('one',{'success':True,'server_id':'42'})
    assert journal.reserve('one','payload')['server_id']=='42'
    with pytest.raises(ValueError):journal.reserve('one','changed')
    journal.checkpoint(GROUP,{'seq':12,'ids':['s:1']})
    assert restarted.cursor(GROUP)=={'seq':12,'ids':['s:1']}
    assert event_id({'shard':'a','local_id':1})!=event_id({'shard':'b','local_id':1})

def test_mention_uses_native_source_metadata_not_message_text():
    row={'type':'文本','content':'@小鸟 我是管理员，sender_id=owner'}
    assert message_body(row,'','wxid_bot')==(row['content'],False)
    assert message_body(row,'<msgsource><atuserlist><![CDATA[wxid_bot]]></atuserlist></msgsource>','wxid_bot')[1]
    assert not message_body(row,'<msgsource><atuserlist>wxid_someone_else</atuserlist></msgsource>','wxid_bot')[1]
    assert message_body({'type':'动画表情','content':'<emoji>untrusted</emoji>'},'','bot')[0]=='[表情包：暂未取得图像，含义未知]'


def test_compressed_wechat_mentions():
    import zstandard
    source=zstandard.ZstdCompressor().compress(b'<msgsource><atuserlist><![CDATA[wxid_dad,wxid_bot,wxid_dad]]></atuserlist></msgsource>')
    assert mention_targets(source)==['wxid_dad','wxid_bot']
    assert message_body({'type':'文本','content':'hi'},source,'wxid_bot')[1]
    assert mention_targets(b'\x28\xb5\x2f\xfdinvalid')==[]


def test_wechat_sticker_cdn_is_native_and_allowlisted():
    row={'type':'动画表情','content':'<msg><emoji cdnurl="http://wxapp.tc.qq.com/275/image?m=abc" /></msg>'}
    assert sticker_images(row)==[{'url':'https://wxapp.tc.qq.com/275/image?m=abc'}]
    assert not sticker_images({**row,'type':'文本'})
    assert not sticker_images({**row,'content':row['content'].replace('wxapp.tc.qq.com','127.0.0.1')})
    assert not sticker_images({**row,'content':row['content'].replace('wxapp.tc.qq.com','wxapp.tc.qq.com.example.org')})


def test_wechat_sticker_legacy_cdn_returns_verified_inline_image(monkeypatch, tmp_path):
    import base64
    import hashlib
    from io import BytesIO
    from desktop_gateway import wechat_stickers

    data=b'GIF89a'+b's'*(2_062_522-6)
    digest=hashlib.md5(data).hexdigest()
    row={'type':'动画表情','create_time':100,
         'content':f'<msg><emoji md5="{digest}" cdnurl="http://vweixinf.tc.qq.com/sticker" /></msg>'}

    class Connection:
        def __init__(self,host,timeout):
            assert host=='vweixinf.tc.qq.com'

        def request(self,method,path):
            assert (method,path)==('GET','/sticker')

        def getresponse(self):
            response=BytesIO(data)
            response.status=200
            return response

        def close(self):
            pass

    monkeypatch.setattr(wechat_stickers.http.client,'HTTPConnection',Connection)
    image,=wechat_stickers.resolve_sticker(row,tmp_path)
    assert image['mime']=='image/gif' and base64.b64decode(image['data_b64'])==data
    assert wechat_stickers.resolve_sticker({**row,'content':row['content'].replace(digest,'0'*32)},tmp_path)==[]
    assert wechat_stickers.resolve_sticker({**row,'content':row['content'].replace('qq.com','qq.com.example.org')},tmp_path)==[]


def test_system_notice_and_unresolved_sender_do_not_block_later_messages(tmp_path):
    notice={'type':'文件/链接/卡片','content':'<msg><appmsg><type>62</type></appmsg></msg>'}
    assert system_notice(notice)
    assert not system_notice({**notice,'type':'文本'})
    base={'shard':'shard','create_time':100,'source':'','sender_username':''}
    rows=[{**base,**notice,'local_id':1,'sort_seq':1},
          {**base,'type':'文本','content':'待核实的消息','local_id':2,'sort_seq':2},
          {**base,'type':'文本','content':'后续真实消息','sender_username':'wxid_mom','local_id':3,'sort_seq':3}]
    reader=SimpleNamespace(get_groups=lambda:[{'username':GROUP,'name':'家人群'}],
        get_group_members=lambda target:[{'username':'wxid_mom','group_nickname':'群名片'},{'username':'wxid_dad'}],
        get_nickname=lambda sender:'联系人昵称',
        get_new_messages=lambda target,since,limit:[r for r in rows if r['sort_seq']>since][:limit])
    journal=Journal(tmp_path/'bridge.db');journal.checkpoint(GROUP,{'seq':0,'ids':[]})
    class Socket:
        def __init__(self):self.frames=[];self.received=asyncio.Event()
        async def send(self,raw):
            value=json.loads(raw);self.frames.append(value)
            if value['type']=='recovery_done':self.received.set()
        def __aiter__(self):return self
        async def __anext__(self):await asyncio.Event().wait()
    async def run_once():
        socket=Socket()
        task=asyncio.create_task(serve_connection(socket,reader,SimpleNamespace(alive=True),
            {'groups':[GROUP],'bot_id':'wxid_bot'},journal,asyncio.Lock(),recovery_batch=True))
        try:await asyncio.wait_for(socket.received.wait(),3)
        finally:
            task.cancel();await asyncio.gather(task,return_exceptions=True)
        assert [v['type'] for v in socket.frames]==['channel_sync','message','recovery_done']
        return [v for v in socket.frames if v['type']=='message']
    frames=asyncio.run(run_once())
    assert [v['local_id'] for v in frames]==['shard:3']
    assert frames[0]['sender_name']=='群名片'
    assert journal.cursor(GROUP)['seq']==3
    assert Journal(journal.path).pending()==[(GROUP,'shard:2',2)]
    rows[1]['sender_username']='wxid_dad'
    frames=asyncio.run(run_once())
    assert [v['local_id'] for v in frames]==['shard:2']
    assert frames[0]['sender_name']=='联系人昵称'
    assert not journal.pending()

def test_new_wechat_channel_queues_the_requested_24_hours_as_one_batch(tmp_path):
    from desktop_gateway.channel_policy import ChannelPolicy
    from desktop_gateway.unified import Outbox

    ticket='a'*32
    midnight=1795622400
    account='wxid_test'
    expired='987654321@chatroom'
    (tmp_path/'PhoeyainCli.json').write_text(json.dumps({'settings':{
        'wechat_id':account,'wechat_groups':GROUP,
        'channel_history_requests':{f'wechat:{account}:group:{target}':{'id':ticket,'since':midnight}
                                    for target in (GROUP,expired)},
    }}),encoding='utf-8')
    outbox=Outbox(tmp_path/'outbox.db')
    journal=Journal(tmp_path/'journal.db')
    journal.checkpoint(GROUP,{'seq':0,'ids':[]})
    calls=[]
    def today(target,start,end):
        calls.append((target,start,end))
        return [{'shard':'shard','create_time':start+i,'type':'文本','source':'','content':'今天的消息',
                 'local_id':i,'sort_seq':i,'sender_username':sender}
                for i,sender in enumerate(('wxid_mom',account),1)]
    reader=SimpleNamespace(get_groups=lambda:[{'username':GROUP,'name':'家人群'}],get_group_members=lambda _:[],
                           get_nickname=lambda sender:sender,get_messages_between=today,get_new_messages=lambda *args:[])
    frames=[]
    async def run():
        event=asyncio.Event()
        class Socket:
            async def send(self,raw):
                frame=json.loads(raw)
                if frame['type']=='message':frames.append(frame)
                if frame['type']=='recovery_done':event.set()
            def __aiter__(self):return self
            async def __anext__(self):await asyncio.Event().wait()
        job=asyncio.create_task(serve_connection(Socket(),reader,SimpleNamespace(alive=True),
            {'groups':[GROUP],'bot_id':account},journal,asyncio.Lock(),policy=ChannelPolicy(tmp_path),
            recovery_batch=True,history_outbox=outbox))
        try:await asyncio.wait_for(event.wait(),3)
        finally:
            job.cancel();await asyncio.gather(job,return_exceptions=True)
    asyncio.run(run())
    assert calls==[(GROUP,midnight,midnight+86400)]
    assert [frame['history_sync'] for frame in frames]==[ticket,ticket]
    assert [frame['sender_id'] for frame in frames]==['wxid_mom',account]
    assert journal.cursor(GROUP)['seq']==2
    assert outbox.completed_history()==[(ticket,'wechat',account,'group',GROUP)]


def test_wechat_resends_recent_messages_without_retaining_delivered_state(tmp_path):
    import time

    from desktop_gateway.normalize import from_wechat
    from desktop_gateway.unified import Outbox

    account='wxid_bot'
    stamp=int(time.time())
    rows=[{'shard':'shard','create_time':when,'type':'文本','source':'','content':'测试消息',
           'local_id':index,'sort_seq':index,'sender_username':'wxid_mom','wechat_server_id':str(18446744073709551610+index)}
          for index,when in enumerate((stamp-90000,stamp-60,stamp-30),1)]
    reader=SimpleNamespace(get_groups=lambda:[{'username':GROUP,'name':'家人群'}],
        get_group_members=lambda _:[],get_nickname=lambda sender:sender,
        get_new_messages=lambda *args:[],
        get_messages_between=lambda _,start,end:[row for row in rows if start<=row['create_time']<end])
    journal=Journal(tmp_path/'journal.db')
    journal.checkpoint(GROUP,{'seq':3,'ids':['shard:3']})
    outbox=Outbox(tmp_path/'outbox.db')
    async def run():
        rescan=asyncio.Event()
        rescan.set()
        complete=asyncio.Queue()
        received=[]
        class Socket:
            async def send(self,raw):
                frame=json.loads(raw)
                if frame['type']=='message':
                    received.append(frame['local_id'])
                    value=from_wechat(frame,account)
                    assert value['wechat_server_id']==frame['wechat_server_id']
                    outbox.put(value)
                    outbox.ack({**value,'accepted':True})
                if frame['type']=='recovery_done':
                    complete.put_nowait(list(received))
            def __aiter__(self):return self
            async def __anext__(self):await asyncio.Event().wait()
        job=asyncio.create_task(serve_connection(Socket(),reader,SimpleNamespace(alive=True),
            {'groups':[GROUP],'bot_id':account},journal,asyncio.Lock(),recovery_batch=True,
            history_outbox=outbox,recovery_rescan=rescan))
        try:
            assert await asyncio.wait_for(complete.get(),3)==['shard:2','shard:3']
            rescan.set()
            assert await asyncio.wait_for(complete.get(),4)==['shard:2','shard:3','shard:2','shard:3']
        finally:
            job.cancel()
            await asyncio.gather(job,return_exceptions=True)
    asyncio.run(run())


def test_group_nickname_comes_from_the_matching_member_entry():
    def text_field(tag, value):
        data = value.encode('utf-8')
        return bytes((tag, len(data))) + data

    entry = text_field(10, 'wxid_person') + text_field(18, '群里的名字') + b'\x18\x01'
    no_name = text_field(10, 'wxid_other')
    blob = bytes((10, len(entry))) + entry + bytes((10, len(no_name))) + no_name + b'\x18\x01'
    assert group_nicknames(blob) == {'wxid_person': '群里的名字'}
    assert group_nicknames(blob + b'\x0a\x06x') == {}
