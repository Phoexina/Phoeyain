import asyncio
import os
import threading
import time

from phoeyain_cli.service import GatewayService,start_helper


def test_embedded_gateway_stop_awaits_native_cleanup_and_can_restart(tmp_path,monkeypatch):
    from desktop_gateway import tray_worker
    entered=threading.Event();draining=threading.Event();allow=threading.Event();closed=threading.Event()
    seen=[]
    async def fake_serve(config):
        handle=tray_worker.mutex(config)
        seen.append(os.getpid());entered.set()
        try:await asyncio.Event().wait()
        finally:
            draining.set()
            await asyncio.to_thread(allow.wait)
            if handle:
                import ctypes
                kernel=ctypes.WinDLL('kernel32');kernel.CloseHandle.argtypes=[ctypes.c_void_p];kernel.CloseHandle(handle)
            closed.set()
    monkeypatch.setattr(tray_worker,'serve',fake_serve)
    job=GatewayService(tmp_path/'desktop.local.toml')
    try:
        assert entered.wait(5) and seen==[os.getpid()]
        job.stop();assert draining.wait(5)
        job.stop();job.stop()  # Repeated tray ticks must not cancel cleanup.
        assert job.poll() is None and not closed.is_set()
    finally:
        allow.set();job.thread.join(5)
    assert job.poll()==0 and closed.is_set()
    # Runtime config reload reclaims the same mutex without another process.
    entered.clear();closed.clear()
    again=GatewayService(tmp_path/'desktop.local.toml')
    try:assert entered.wait(5)
    finally:again.stop();again.thread.join(5)
    assert again.poll()==0 and seen==[os.getpid(),os.getpid()]


def test_fixed_helpers_run_in_host_without_mutating_process_arguments(tmp_path,monkeypatch):
    import sys
    from desktop_gateway import security_health
    monkeypatch.setattr(security_health,'defender_frida_alerts',lambda:[])
    before=list(sys.argv)
    job=start_helper('desktop_gateway.security_health',['--output',str(tmp_path/'security.json')])
    job.thread.join(5)
    assert job.poll()==0 and sys.argv==before
    assert (tmp_path/'security.json').is_file()
