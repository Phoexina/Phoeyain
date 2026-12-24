"""Single executable entry point with a fixed set of internal worker roles."""
import importlib
import json
import multiprocessing
import os
from pathlib import Path
import sys


def self_check(destination):
    from phoeyain_cli.runtime import BUNDLE_ROOT,frozen,installation_root
    from PySide6.QtCore import qVersion
    import frida,cryptography,zstandard,PIL,pefile,websockets,imageio_ffmpeg,ssl
    import urllib.request
    ssl.create_default_context()
    urllib.request.build_opener(urllib.request.ProxyHandler({}))
    result={'ok':True,'frozen':frozen(),'python':sys.version.split()[0],'qt':qVersion(),
        'frida':frida.__version__,'websockets':websockets.__version__,
        'icon':(BUNDLE_ROOT/'phoeyain_cli/assets/app.ico').is_file(),
        'native_script':(BUNDLE_ROOT/'desktop_gateway/wechat_native.js').is_file(),
        'ffmpeg':Path(imageio_ffmpeg.get_ffmpeg_exe()).is_file(),
        'installation_root':str(installation_root()),'ssl':ssl.OPENSSL_VERSION,'network_client':True}
    Path(destination).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return 0


def main():
    multiprocessing.freeze_support()
    if sys.stdout is None:sys.stdout=open(os.devnull,'w')
    if sys.stderr is None:sys.stderr=open(os.devnull,'w')
    if len(sys.argv)==3 and sys.argv[1]=='--self-check':
        try:return self_check(sys.argv[2])
        except Exception as exc:
            Path(sys.argv[2]).write_text(json.dumps({'ok':False,'error':type(exc).__name__,'message':str(exc)},ensure_ascii=False),encoding='utf-8')
            return 1
    if len(sys.argv)>2 and sys.argv[1]=='--component':
        from phoeyain_cli.runtime import COMPONENTS
        module=sys.argv[2]
        if module not in COMPONENTS:raise ValueError('Unsupported internal component')
        sys.argv=[sys.argv[0],*sys.argv[3:]]
        return importlib.import_module(module).main()
    from phoeyain_cli.ui import main as ui_main
    return ui_main()


if __name__=='__main__':sys.exit(main())
