# Onedir engine: one resident process, no extraction supervisor.
from pathlib import Path
import os
import sysconfig
from PyInstaller.utils.hooks import collect_submodules,copy_metadata

root=Path(SPECPATH).parent
# The build host also has Poppler/ICU on PATH. Qt 6.12 uses Windows' ICU;
# an unrelated unsuffixed icuuc.dll would shadow that system library.
windows=Path(os.environ['WINDIR'])
os.environ['PATH']=os.pathsep.join([str(windows/'System32'),str(windows)])
datas=[(str(root/'phoeyain_cli/theme.qss'),'phoeyain_cli'),
       (str(root/'desktop_gateway/wechat_native.js'),'desktop_gateway'),
       (str(root/'desktop_gateway/vendor/NOTICE'),'desktop_gateway/vendor'),
       (str(root/'desktop_gateway/vendor/replica-LICENSE'),'desktop_gateway/vendor'),
       (str(root/'LICENSE'),'licenses/phoeyaincli'),(str(root/'NOTICE'),'licenses/phoeyaincli')]
# This Python distribution patches SSLContext to load an adjacent public trust
# resource. Preserve that trust behavior in frozen builds, including HTTP clients
# that construct their HTTPS handler eagerly. Never collect private key material.
trust_resource=Path(sysconfig.get_path('stdlib'))/'codex-rejected-cas.pem'
if trust_resource.is_file():
    if 'PRIVATE KEY' in trust_resource.read_text(encoding='ascii'):raise RuntimeError('Refusing private key in TLS trust resource')
    datas.append((str(trust_resource),'.'))
for name in ['app.ico','app-icon.png','refresh.svg','chevron-down.svg','check.svg','eye.svg','eye-off.svg','wechat-profiles.json']:
    datas.append((str(root/'phoeyain_cli/assets'/name),'phoeyain_cli/assets'))
for name in ['PySide6-Essentials','shiboken6','frida','cryptography','zstandard','Pillow','imageio-ffmpeg','websockets']:
    datas+=copy_metadata(name)
hidden=collect_submodules('desktop_gateway')+collect_submodules('messaging')+[
    'phoeyain_cli.ui','phoeyain_cli.settings','phoeyain_cli.setup_dialog','phoeyain_cli.connection_settings',
    'PySide6.QtSvg','frida','cryptography','zstandard','PIL.Image','pefile','imageio_ffmpeg']
a=Analysis([str(root/'phoeyain_cli/entry.py')],pathex=[str(root)],datas=datas,hiddenimports=hidden,
    hookspath=[],runtime_hooks=[],excludes=['tkinter','pytest','scipy','matplotlib'],noarchive=False)
a.binaries=[entry for entry in a.binaries if Path(entry[0]).name.lower() not in {'icuuc.dll','icuin.dll','icudt78.dll'}]
for name,source,*_ in a.datas+a.binaries:
    if any(part in name.lower() for part in ['phoeyaincli.json','client.private.json','desktop.local.toml','wechat.local.json','gateway-status.json','gateway-configuration.json']):
        raise RuntimeError('Refusing to bundle machine-local configuration')
pyz=PYZ(a.pure)
exe=EXE(pyz,a.scripts,[],exclude_binaries=True,name='PhoeyainCli',debug=False,bootloader_ignore_signals=False,
    strip=False,upx=False,console=False,disable_windowed_traceback=False,
    icon=str(root/'phoeyain_cli/assets/app.ico'))
collection=COLLECT(exe,a.binaries,a.datas,strip=False,upx=False,name='PhoeyainCli-runtime')
