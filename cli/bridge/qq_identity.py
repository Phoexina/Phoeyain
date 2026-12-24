"""Find live QQ account database holders without opening their contents."""

import ctypes as ct
from ctypes import wintypes as wt
from pathlib import Path
import os
import re
import sys


class Process(ct.Structure):
    _fields_ = [('pid', wt.DWORD), ('started', wt.FILETIME)]


class ProcessInfo(ct.Structure):
    _fields_ = [('process', Process), ('name', wt.WCHAR * 256),
                ('service', wt.WCHAR * 64), ('app_type', ct.c_int),
                ('status', wt.ULONG), ('session_id', wt.DWORD), ('restartable', wt.BOOL)]


def database_holders(path):
    manager = ct.WinDLL('Rstrtmgr.dll', use_last_error=True)
    manager.RmStartSession.argtypes = [ct.POINTER(wt.DWORD), wt.DWORD, wt.LPWSTR]
    manager.RmRegisterResources.argtypes = [wt.DWORD, wt.UINT, ct.POINTER(wt.LPCWSTR),
                                           wt.UINT, ct.POINTER(Process), wt.UINT, ct.POINTER(wt.LPCWSTR)]
    manager.RmGetList.argtypes = [wt.DWORD, ct.POINTER(wt.UINT), ct.POINTER(wt.UINT),
                                 ct.POINTER(ProcessInfo), ct.POINTER(wt.DWORD)]
    manager.RmEndSession.argtypes = [wt.DWORD]
    session = wt.DWORD()
    error = manager.RmStartSession(ct.byref(session), 0, ct.create_unicode_buffer(33))
    if error:
        raise ct.WinError(error)
    try:
        files = (wt.LPCWSTR * 1)(str(path))
        error = manager.RmRegisterResources(session, 1, files, 0, None, 0, None)
        if error:
            raise ct.WinError(error)
        needed, count, reason = wt.UINT(), wt.UINT(), wt.DWORD()
        rows = None
        for _ in range(3):
            error = manager.RmGetList(session, ct.byref(needed), ct.byref(count), rows, ct.byref(reason))
            if error == 0:
                return {row.process.pid for row in (rows or ())[:count.value]}
            if error != 234:  # ERROR_MORE_DATA
                break
            count.value = needed.value
            rows = (ProcessInfo * count.value)()
        raise ct.WinError(error)
    finally:
        manager.RmEndSession(session)


def qq_data_root():
    public = Path(os.environ.get('PUBLIC') or Path.home().parent / 'Public')
    ini = public / 'Documents/Tencent/QQ/UserDataInfo.ini'
    if ini.is_file():
        raw = ini.read_bytes()
        encoding = 'utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
        try:
            content = raw.decode(encoding)
        except UnicodeDecodeError:
            content = raw.decode('mbcs')
        section = ''
        for line in content.splitlines():
            line = line.strip()
            if line.startswith('[') and line.endswith(']'):
                section = line[1:-1].strip().casefold()
            key, _, value = line.partition('=')
            if section == 'userdataset' and key.strip().casefold() == 'userdatasavepath' and value.strip():
                base = Path(os.path.expandvars(value.strip()))
                if not base.is_absolute():
                    raise ValueError('QQ data directory is not absolute')
                return base if base.name.casefold() == 'tencent files' else base / 'Tencent Files'
    return Path.home() / 'Documents/Tencent Files'


def locate_account_processes(account, candidates):
    if sys.platform != 'win32' or not candidates or not re.fullmatch(r'[1-9][0-9]{4,11}', account):
        return set()
    try:
        root = qq_data_root()
        database = root / account / 'nt_qq/nt_db/nt_msg.db'
        if not database.is_file():
            return set()
        matches = candidates & database_holders(database)
        if not matches:
            return set()
        # An instance holding databases for several accounts is ambiguous.
        for folder in root.iterdir():
            if folder.name == account or not re.fullmatch(r'[1-9][0-9]{4,11}', folder.name):
                continue
            other_db = folder / 'nt_qq/nt_db/nt_msg.db'
            if other_db.is_file():
                matches -= database_holders(other_db)
                if not matches:
                    break
        return matches
    except (OSError, ValueError):
        return set()
