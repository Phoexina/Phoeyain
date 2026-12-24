"""Mouse-free native UI control via its same-user Windows named pipe."""
import argparse
import hashlib
import json
from pathlib import Path
import sys


def pipe_name(root):
    key=hashlib.sha256(str(Path(root).resolve()).rstrip('\\/').lower().encode()).hexdigest().upper()
    return 'PhoeyainCli-'+key


def request(root,method,params=None,timeout=5):
    import ctypes
    from ctypes import wintypes
    if sys.platform!='win32':raise RuntimeError('Native UI debugging requires Windows')
    path='\\\\.\\pipe\\'+pipe_name(root)
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.WaitNamedPipeW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD]
    kernel.WaitNamedPipeW.restype=wintypes.BOOL
    if not kernel.WaitNamedPipeW(path,int(timeout*1000)):raise RuntimeError('PhoeyainCli UI is not running or its debug pipe is busy')
    # Unbuffered IO on a local named pipe. The server enforces request/read limits.
    with open(path,'r+b',buffering=0) as pipe:
        pipe.write((json.dumps({'method':method,'params':params or {}},ensure_ascii=False)+'\n').encode())
        data=bytearray()
        while len(data)<2_000_000:
            b=pipe.read(1)
            if not b:raise RuntimeError('Debug pipe closed before returning a response')
            if b==b'\n':return json.loads(data)
            data.extend(b)
    raise RuntimeError('Debug response too large')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('method',choices=['ping','app.exit','status','ui.snapshot','ui.close','ui.detach','ui.render','ui.show','ui.hide','settings.set','connection.connect','snow.open','snow.start','snow.stop','snow.restart','qq.accounts','qq.select','wechat.accounts','wechat.select','theme.reload','ui.view','server.get','server.set','server.test','startup.get','startup.set','configuration.save'])
    p.add_argument('--runtime-root',type=Path,default=Path.cwd())
    p.add_argument('--params',default='{}',help='JSON parameters, never credentials')
    args=p.parse_args()
    try:
        result=request(args.runtime_root,args.method,json.loads(args.params))
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return 0 if result.get('ok') else 1
    except Exception as exc:
        print(json.dumps({'ok':False,'error':str(exc)},ensure_ascii=False));return 1


if __name__=='__main__':sys.exit(main())
