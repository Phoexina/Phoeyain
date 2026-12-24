"""Keep the desktop gateway running independently of a terminal window."""
import argparse
import ctypes
from datetime import datetime
import hashlib
from pathlib import Path
import subprocess
import sys
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument('--module',choices=['desktop_gateway','desktop_gateway.wechat','desktop_gateway.unified'],default='desktop_gateway')
    args=parser.parse_args()
    config = args.config.resolve()
    if sys.platform == "win32":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        kernel.CreateMutexW.restype = ctypes.c_void_p
        name = "Local\\PhoeyainGateway-" + hashlib.sha256(str(config).casefold().encode()).hexdigest()
        mutex = kernel.CreateMutexW(None, False, name)
        if not mutex:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == 183:
            return
    root = config.parent
    logs = root / "data"
    logs.mkdir(exist_ok=True)
    prefix='unified-gateway' if args.module in {'desktop_gateway','desktop_gateway.unified'} else 'wechat-gateway'
    with (logs / (prefix+'.log')).open("ab") as output, (logs / (prefix+'-error.log')).open("ab") as errors:
        while True:
            try:
                result = subprocess.run(
                    [sys.executable, "-m", args.module, "--config", str(config)],
                    cwd=root, stdin=subprocess.DEVNULL, stdout=output, stderr=errors,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                reason = f"exit code {result.returncode}"
            except OSError as exc:
                reason = type(exc).__name__
            message = f"{datetime.now().astimezone().isoformat()} Gateway stopped ({reason}); restarting in 5 seconds.\n"
            errors.write(message.encode("utf-8"))
            errors.flush()
            time.sleep(5)


if __name__ == "__main__":
    main()
