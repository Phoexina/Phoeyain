"""One physical gateway WebSocket, with independent internal adapter lifetimes."""
import asyncio
import json

from starlette.websockets import WebSocketDisconnect
from messaging.protocol import PLATFORMS,MAX_FRAME,SCHEMA
from messaging.commands import command_from_legacy,result_to_legacy
from app.core.security import equal_token


class AdapterSocket:
    def __init__(self,physical,platform):
        self.physical=physical;self.platform=platform;self.headers=physical.headers
        self.queue=asyncio.Queue(256);self.ready=asyncio.Event();self.operations={}
        self.qq_private_channels=set()
        self.recovering=True
    async def accept(self):self.ready.set()
    async def receive_text(self):
        value=await self.queue.get()
        if value is None:raise WebSocketDisconnect()
        return json.dumps(value)
    async def send_json(self,value):
        command=command_from_legacy(self.platform,value)
        self.operations[command['request_id']]=command['operation']
        while len(self.operations)>100:self.operations.pop(next(iter(self.operations)))
        await self.physical.send_json(command)
    async def close(self,**kwargs):
        await self.queue.put(None)
    async def ack(self,value,accepted):
        await self.physical.send_json({'type':'ack','platform':self.platform,
            'channel_id':value.get('channel_id'),'message_id':value.get('message_id'),'accepted':accepted})


async def connect_desktop(channels,socket):
    auth=socket.headers.get('authorization','')
    if not auth.startswith('Bearer ') or not equal_token(auth[7:],channels.settings.channel_token):
        await socket.close(code=1008);return
    await socket.accept()
    if getattr(channels,'desktop_socket',None) or any(k in channels.connections for k in PLATFORMS.values()):
        await socket.close(code=1008,reason='A desktop gateway is already connected');return
    channels.desktop_socket=socket
    adapters={};tasks={}
    try:
        channels.repo.event('channel.connected', {'channel':'desktop'}, channels.now())
        while True:
            raw=await socket.receive_text()
            if len(raw)>MAX_FRAME:raise ValueError('Gateway frame too large')
            value=json.loads(raw);platform=value.get('platform')
            if platform not in PLATFORMS:raise ValueError('Unknown adapter')
            kind=value.get('type')
            if kind=='adapter_status':
                if value.get('connected') is True and platform not in adapters:
                    virtual=AdapterSocket(socket,platform);adapters[platform]=virtual
                    tasks[platform]=asyncio.create_task(channels.connect(virtual,PLATFORMS[platform]))
                    await virtual.ready.wait()
                    if value.get('recovery_batch') is not True:
                        await virtual.queue.put({'type':'recovery_done'})
                elif value.get('connected') is False and platform in adapters:
                    await adapters.pop(platform).close();await tasks.pop(platform)
                continue
            virtual=adapters.get(platform)
            if virtual is None:continue
            if kind=='message' and value.get('schema')==SCHEMA:
                await virtual.queue.put(value)
            elif kind in {'recovery_done','history_done'}:
                await virtual.queue.put(value)
            elif kind=='result':
                operation=virtual.operations.pop(value.get('request_id'),None)
                if operation:
                    if platform=='qq' and operation=='list_channels' and value.get('success') is True:
                        private=[item for item in value.get('data',{}).get('items',[]) if item.get('kind')=='private']
                        virtual.qq_private_channels=channels.repo.sync_qq_private_channels(private,channels.now())
                    await virtual.queue.put(result_to_legacy(platform,value,operation))
            elif kind=='channels':
                items=value.get('items',[])
                if platform=='wechat':channels.repo.sync_wechat_groups([{'id':v['id'],'name':v['name'],**({'members':v['members']} if 'members' in v else {})} for v in items if v.get('kind','group')=='group'],channels.now())
                else:
                    virtual.qq_private_channels=channels.repo.sync_qq_private_channels([v for v in items if v.get('kind')=='private'],channels.now())
                    channels.repo.sync_qq_groups([{'group_id':v['id'],'group_name':v['name']} for v in items if v.get('kind','group')=='group'],channels.now())
    except (WebSocketDisconnect,RuntimeError,ValueError,KeyError,TypeError):
        pass
    finally:
        try:
            for virtual in adapters.values():await virtual.close()
            await asyncio.gather(*tasks.values(),return_exceptions=True)
        finally:
            if channels.desktop_socket is socket:
                channels.desktop_socket = None
                channels.repo.event('channel.disconnected', {'channel':'desktop'}, channels.now())
