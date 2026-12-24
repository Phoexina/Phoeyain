"""Gateway and fixed UI helpers share the Qt host process, on worker threads."""
import asyncio
import importlib
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import threading


class LocalJob:
    def __init__(self, function, *args, **kwargs):
        self.code=None
        self.cancel=threading.Event()
        def run():
            try:
                function(*args, **kwargs)
                self.code=0
            except asyncio.CancelledError:
                self.code=0
            except BaseException as exc:
                logging.error('Local task failed: %s',type(exc).__name__)
                self.code=1
        self.thread=threading.Thread(target=run,name='PhoeyainCli-local',daemon=True)
        self.thread.start()

    def poll(self):
        return None if self.thread.is_alive() else self.code


class GatewayService(LocalJob):
    def __init__(self, config):
        from desktop_gateway.tray_worker import serve
        config=Path(config).resolve()
        directory=config.parent/'data';directory.mkdir(parents=True,exist_ok=True)
        logger=logging.getLogger()
        path=directory/'gateway-desktop.log'
        if not any(getattr(handler,'baseFilename',None)==str(path) for handler in logger.handlers):
            handler=RotatingFileHandler(path,maxBytes=5_000_000,backupCount=3,encoding='utf-8')
            handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
            logger.addHandler(handler);logger.setLevel(logging.INFO)
        self.loop=None;self.task=None;self.stop_requested=threading.Event()
        self.stop_lock=threading.Lock()
        async def run():
            self.loop=asyncio.get_running_loop();self.task=asyncio.current_task()
            if not self.stop_requested.is_set():await serve(config)
        super().__init__(lambda:asyncio.run(run()))

    def stop(self):
        with self.stop_lock:
            if self.stop_requested.is_set():return
            self.stop_requested.set()
            if self.loop is not None and not self.loop.is_closed() and self.task is not None:
                self.loop.call_soon_threadsafe(self.task.cancel)


HELPERS={'desktop_gateway.qq_lookup','desktop_gateway.wechat_accounts','desktop_gateway.security_health',
         'desktop_gateway.local_tools','desktop_gateway.wechat_lookup','phoeyain_cli.settings'}


def start_helper(module,args):
    if module not in HELPERS:raise ValueError('Unsupported helper')
    function=importlib.import_module(module).main
    if module=='desktop_gateway.local_tools':
        stop=threading.Event()
        job=LocalJob(function,list(args),cancel_event=stop)
        job.cancel=stop
        return job
    return LocalJob(function,list(args))
