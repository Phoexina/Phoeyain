"""Manage only the configured Snow node tree, never QQ or WeChat processes."""
from contextlib import contextmanager
import ctypes
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from phoeyain_cli.runtime import external_output,external_run


@contextmanager
def lifecycle_lock(directory):
    if sys.platform!='win32':yield;return
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_wchar_p];kernel.CreateMutexW.restype=ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes=[ctypes.c_void_p,ctypes.c_uint];kernel.ReleaseMutex.argtypes=[ctypes.c_void_p];kernel.CloseHandle.argtypes=[ctypes.c_void_p]
    key=hashlib.sha256(str(Path(directory).resolve()).casefold().encode()).hexdigest()
    handle=kernel.CreateMutexW(None,False,'Local\\PhoeyainCliSnow-'+key)
    if not handle:raise OSError('Cannot create Snow lifecycle mutex')
    acquired=False
    try:
        acquired=kernel.WaitForSingleObject(handle,10000) in (0,128)
        if not acquired:raise TimeoutError('Snow lifecycle operation busy')
        yield
    finally:
        if acquired:kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


def process_rows():
    script="[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); Get-CimInstance Win32_Process -Filter \"Name='node.exe'\" | Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine,CreationDate | ConvertTo-Json -Compress"
    raw=external_output(['powershell','-NoProfile','-NonInteractive','-Command',script],stdin=subprocess.DEVNULL,
        timeout=15,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    value=json.loads(raw.decode('utf-8-sig') or '[]')
    return value if isinstance(value,list) else [value]


def snow_tree(directory,rows):
    """Exact executable AND argv match. Unrelated node trees cannot be stopped."""
    node=str((Path(directory)/'node.exe').resolve()).casefold()
    entry=str((Path(directory)/'index.mjs').resolve()).casefold()
    candidates=[]
    for row in rows:
        if not isinstance(row,dict) or not isinstance(row.get('ExecutablePath'),str):continue
        if str(Path(row['ExecutablePath']).resolve()).casefold()!=node:continue
        # Windows argv parsing: path must be an argument, not a substring inside
        # another script/path. CommandLineToArgvW also handles spaces and quotes.
        args=split_command(row.get('CommandLine') or '')
        if len(args)>=2 and str(Path(args[1]).resolve()).casefold()==entry:candidates.append(row)
    ids={int(row['ProcessId']) for row in candidates}
    roots=[row for row in candidates if int(row.get('ParentProcessId') or 0) not in ids]
    return roots,candidates


def split_command(command):
    if sys.platform!='win32':
        import shlex
        return shlex.split(command)
    shell=ctypes.WinDLL('shell32');kernel=ctypes.WinDLL('kernel32')
    shell.CommandLineToArgvW.argtypes=[ctypes.c_wchar_p,ctypes.POINTER(ctypes.c_int)]
    shell.CommandLineToArgvW.restype=ctypes.POINTER(ctypes.c_wchar_p)
    kernel.LocalFree.argtypes=[ctypes.c_void_p]
    count=ctypes.c_int();argv=shell.CommandLineToArgvW(command,ctypes.byref(count))
    if not argv:return []
    try:return [argv[i] for i in range(count.value)]
    finally:kernel.LocalFree(argv)


def stop_tree(directory):
    with lifecycle_lock(directory):
        _,targets=snow_tree(directory,process_rows())
        # Stop roots first so a supervisor cannot respawn workers while closing.
        # Revalidate executable, argv and creation time immediately before termination;
        # do not use taskkill /T (it could include a client launched by Snow).
        for row in sorted(targets,key=lambda row:row['ParentProcessId'] in {v['ProcessId'] for v in targets}):
            current=next((r for r in process_rows() if r.get('ProcessId')==row['ProcessId']),None)
            if not current or (current.get('CommandLine'),current.get('CreationDate'))!=(row.get('CommandLine'),row.get('CreationDate')):continue
            _,verified=snow_tree(directory,[current])
            if not verified:continue
            external_run(['taskkill','/PID',str(int(row['ProcessId'])),'/F'],capture_output=True,timeout=10,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),check=False)
        _,remaining=snow_tree(directory,process_rows())
        if remaining:raise OSError('Snow process did not stop')
