"""Validated, local connection controls shared by all gateway transports."""
import asyncio
import json
import logging
import os

COMPONENTS=('server','snow','qq','wechat')
RETRY_SECONDS=(30,60,300,1800,3600,0)


class ConnectionPreferences:
    def __init__(self,root,available):
        self.path=root/'data'/'gateway-preferences.json'
        self.available={name:bool(available.get(name)) for name in COMPONENTS}
        self.retry_seconds=30;self.enabled=dict(self.available)
        self.retries={name:asyncio.Event() for name in COMPONENTS}
        self.changed={name:asyncio.Event() for name in COMPONENTS}
        self.manual=set()
        if self.path.exists():
            try:
                value=json.loads(self.path.read_text(encoding='utf-8-sig'))
                if isinstance(value,dict) and isinstance(value.get('enabled'),dict) and set(value['enabled'])=={'server','qq','wechat'}:
                    value['enabled']['snow']=self.available['snow']
                self._apply(value,loading=True)
            except (OSError,ValueError,TypeError):logging.getLogger(__name__).warning('Invalid local connection preferences; using defaults')

    def validate(self,value):
        if not isinstance(value,dict) or set(value)!={'retry_seconds','enabled'}:raise ValueError('连接设置格式无效')
        seconds=value['retry_seconds'];enabled=value['enabled']
        if type(seconds) is not int or seconds not in RETRY_SECONDS:raise ValueError('请选择支持的统一重试间隔')
        if not isinstance(enabled,dict) or set(enabled)!=set(COMPONENTS) or any(type(v) is not bool for v in enabled.values()):raise ValueError('每个连接的开关必须明确设置')
        return seconds,enabled

    def _apply(self,value,loading=False):
        seconds,enabled=self.validate(value)
        if not loading and any(enabled[k] and not self.available[k] for k in COMPONENTS):raise ValueError('该连接尚未配置，暂时无法启用')
        self.retry_seconds=seconds
        self.enabled={k:enabled[k] and self.available[k] for k in COMPONENTS}

    def update(self,value):
        seconds,enabled=self.validate(value)
        if any(enabled[k] and not self.available[k] for k in COMPONENTS):raise ValueError('该连接尚未配置，暂时无法启用')
        self.path.parent.mkdir(parents=True,exist_ok=True)
        temporary=self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps({'retry_seconds':seconds,'enabled':enabled},ensure_ascii=False),encoding='utf-8')
        os.replace(temporary,self.path)
        self._apply(value)
        for name in COMPONENTS:self.changed[name].set();self.retries[name].set()

    def snapshot(self):
        return {'retry_seconds':self.retry_seconds,'enabled':dict(self.enabled),'available':dict(self.available)}

    def request(self,name):
        if not self.enabled[name]:return False
        self.manual.add(name);self.retries[name].set();return True

    async def wait_enabled(self,name):
        while not self.enabled[name]:
            self.changed[name].clear()
            await self.changed[name].wait()

    async def wait_disabled(self,name):
        while self.enabled[name]:
            self.changed[name].clear()
            await self.changed[name].wait()

    async def delay(self,name):
        event=self.retries[name]
        while self.enabled[name]:
            if name in self.manual:
                self.manual.discard(name);event.clear();return
            event.clear()
            seconds=self.retry_seconds
            try:
                if seconds==0:await event.wait()
                else:await asyncio.wait_for(event.wait(),seconds)
            except TimeoutError:return
            # Settings changes recalculate the wait; only an explicit manual
            # request skips it. Disabled transports are cancelled by their gate.
