"""Single-file delivery only. Extract the engine to a durable cache, start, exit.

The bootstrap and its PyInstaller supervisor are transient. The onedir engine
owns Qt and the gateway in one process and never depends on bootstrap temp files.
"""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid
import zipfile


def extract(payload,cache):
    with payload.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
    directory=cache/digest
    directory.mkdir(parents=True,exist_ok=True)
    # Serialize simultaneous starts, including first launch after an upgrade.
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_wchar_p]
    kernel.CreateMutexW.restype=ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes=[ctypes.c_void_p,ctypes.c_ulong]
    kernel.ReleaseMutex.argtypes=[ctypes.c_void_p];kernel.CloseHandle.argtypes=[ctypes.c_void_p]
    handle=kernel.CreateMutexW(None,False,'Local\\PhoeyainCliExtract-'+digest)
    if not handle:raise OSError('Cannot lock runtime cache')
    acquired=False
    try:
        result=kernel.WaitForSingleObject(handle,120000)
        if result not in (0,128):raise OSError('Runtime extraction busy')
        acquired=True
        marker=directory/'.ready'
        if not marker.exists():
            with zipfile.ZipFile(payload) as archive:
                for member in archive.infolist():
                    target=(directory/member.filename).resolve()
                    if not target.is_relative_to(directory.resolve()):raise ValueError('Invalid runtime archive')
                    if member.is_dir():target.mkdir(parents=True,exist_ok=True);continue
                    target.parent.mkdir(parents=True,exist_ok=True)
                    temporary=target.with_name(target.name+'.'+uuid.uuid4().hex+'.tmp')
                    temporary.write_bytes(archive.read(member));temporary.replace(target)
            marker.write_text(digest,encoding='ascii')
        executable=directory/'PhoeyainCli.exe'
        if not executable.is_file():raise OSError('Runtime engine missing')
        return executable
    finally:
        if acquired:kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


def main():
    source=Path(sys.executable).resolve()
    payload=Path(sys._MEIPASS)/'runtime.zip'
    cache=Path(os.environ.get('LOCALAPPDATA',Path.home()/'AppData/Local'))/'PhoeyainCli/runtime'
    executable=extract(payload,cache)
    environment={key:value for key,value in os.environ.items() if not key.startswith('_PYI_')}
    environment['PYINSTALLER_RESET_ENVIRONMENT']='1'
    environment['PHOEYAINCLI_LAUNCHER']=str(source)
    # Never pass the bootstrap's temporary DLL search path to the engine.
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.SetDllDirectoryW.argtypes=[ctypes.c_wchar_p];kernel.SetDllDirectoryW(None)
    child=subprocess.Popen([str(executable),*sys.argv[1:]],cwd=str(source.parent),env=environment,
        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW)
    # Self-check is a command-line operation; ordinary UI startup never waits.
    if '--self-check' in sys.argv:return child.wait()
    return 0


if __name__=='__main__':
    try:sys.exit(main())
    except Exception as exc:
        if len(sys.argv)==3 and sys.argv[1]=='--self-check':
            Path(sys.argv[2]).write_text(json.dumps({'ok':False,'error':type(exc).__name__}),encoding='utf-8')
        else:
            ctypes.windll.user32.MessageBoxW(None,'无法启动 PhoeyainCli，请检查磁盘空间和文件权限。','PhoeyainCli',0x10)
        sys.exit(1)
