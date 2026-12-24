"""Source/frozen paths and subprocesses, independent of an installed Python."""
from contextlib import contextmanager
import ctypes
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import shutil
import threading

BUNDLE_ROOT=Path(__file__).resolve().parents[1]
COMPONENTS={'bridge.tray_worker','bridge.wechat_accounts','bridge.security_health',
            'bridge.local_tools','bridge.settings','bridge.debug'}
_dll_lock=threading.RLock()


def frozen():return bool(getattr(sys,'frozen',False))
def installation_root():
    if not frozen():return BUNDLE_ROOT.parent
    launcher=os.environ.get('PHOEYAINCLI_LAUNCHER')
    if launcher and Path(launcher).is_file():return Path(launcher).resolve().parent
    return Path(sys.executable).resolve().parent


def default_runtime_root():
    if not frozen():return BUNDLE_ROOT.parent
    key=hashlib.sha256(str(installation_root()).casefold().encode()).hexdigest()[:16]
    root=Path(os.environ.get('LOCALAPPDATA',Path.home()/'AppData/Local'))/'PhoeyainCli/state'/key
    root.mkdir(parents=True,exist_ok=True);return root


def component_command(module,args):
    if module not in COMPONENTS:raise ValueError('Unsupported internal component')
    if frozen():return [sys.executable,'--component',module,*map(str,args)]
    python=installation_root()/'.venv/Scripts/pythonw.exe'
    if not python.exists():python=Path(sys.executable)
    return [str(python),'-m',module,*map(str,args)]


def cached_executable(runtime_root):
    source=Path(sys.executable).resolve()
    with source.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
    directory=Path(runtime_root)/'data/runtime-cache'/digest[:20];directory.mkdir(parents=True,exist_ok=True)
    destination=directory/'PhoeyainCli.exe'
    if not destination.exists():
        temporary=destination.with_suffix('.tmp');shutil.copy2(source,temporary);temporary.replace(destination)
    return destination


def start_component(module,args,*,independent=False,runtime_root=None,**kwargs):
    env=dict(kwargs.pop('env',os.environ))
    if frozen() and independent:env['PYINSTALLER_RESET_ENVIRONMENT']='1'
    if not frozen():
        env['PYTHONPATH']=os.pathsep.join(filter(None,[str(BUNDLE_ROOT),env.get('PYTHONPATH')]))
    command=component_command(module,args)
    if frozen() and independent and runtime_root is not None:command[0]=str(cached_executable(runtime_root))
    return subprocess.Popen(command,env=env,**kwargs)


@contextmanager
def external_environment(env):
    """Restore system DLL lookup only while creating an external process."""
    clean=dict(os.environ if env is None else env)
    if not frozen():yield clean;return
    bundle=str(BUNDLE_ROOT).casefold().rstrip('\\/')
    clean['PATH']=os.pathsep.join(p for p in clean.get('PATH','').split(os.pathsep)
        if not p.casefold().rstrip('\\/').startswith(bundle))
    with _dll_lock:
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.GetDllDirectoryW.argtypes=[ctypes.c_ulong,ctypes.c_wchar_p]
        kernel.SetDllDirectoryW.argtypes=[ctypes.c_wchar_p]
        buffer=ctypes.create_unicode_buffer(32768);kernel.GetDllDirectoryW(len(buffer),buffer)
        kernel.SetDllDirectoryW(None)
        try:yield clean
        finally:kernel.SetDllDirectoryW(buffer.value or None)


def external_popen(*args,**kwargs):
    with external_environment(kwargs.pop('env',None)) as env:return subprocess.Popen(*args,env=env,**kwargs)


def external_run(args,*,input=None,timeout=None,check=False,capture_output=False,**kwargs):
    if not frozen():return subprocess.run(args,input=input,timeout=timeout,check=check,capture_output=capture_output,**kwargs)
    if input is not None:kwargs['stdin']=subprocess.PIPE
    if capture_output:kwargs.update(stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    with external_popen(args,**kwargs) as process:
        try:stdout,stderr=process.communicate(input,timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill();process.communicate();raise
        if check and process.returncode:raise subprocess.CalledProcessError(process.returncode,args,stdout,stderr)
        return subprocess.CompletedProcess(args,process.returncode,stdout,stderr)


def external_output(args,**kwargs):
    if not frozen():return subprocess.check_output(args,**kwargs)
    return external_run(args,stdout=subprocess.PIPE,check=True,**kwargs).stdout
