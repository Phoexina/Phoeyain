import asyncio
from types import SimpleNamespace
import pytest
from desktop_gateway.unified import QQAdapter


def test_cancelled_attach_drains_failed_startup_and_preserves_cancel_signal():
    async def run():
        entered=asyncio.Event();finish=asyncio.Event()
        class Snow:
            async def ensure(self,*args,**kwargs):
                entered.set();await finish.wait();raise FileNotFoundError('simulated startup failure')
        adapter=QQAdapter.__new__(QQAdapter)
        adapter.snow=Snow();adapter.hub=SimpleNamespace(preferences=SimpleNamespace(enabled={'snow':True}),report=lambda *args:None)
        task=asyncio.create_task(adapter.attach_snow())
        await entered.wait();task.cancel();await asyncio.sleep(0)
        assert not task.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):await task
    asyncio.run(run())
