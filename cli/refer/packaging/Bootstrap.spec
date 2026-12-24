from pathlib import Path
import os
root=Path(SPECPATH).parent
windows=Path(os.environ['WINDIR'])
os.environ['PATH']=os.pathsep.join([str(windows/'System32'),str(windows)])
a=Analysis([str(root/'packaging/bootstrap.py')],pathex=[],binaries=[],
    datas=[(str(root/'build/runtime.zip'),'.')],hiddenimports=[],hookspath=[],runtime_hooks=[],
    excludes=['PySide6','frida','cryptography','pytest','PIL','numpy'],noarchive=False)
pyz=PYZ(a.pure)
exe=EXE(pyz,a.scripts,a.binaries,a.datas,[],name='PhoeyainCli',debug=False,
    strip=False,upx=False,console=False,icon=str(root.parent/'src/ui/assets/app.ico'))
