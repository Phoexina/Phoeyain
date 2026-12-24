"""Only bundle the engine's build output, never machine configuration."""
from pathlib import Path
from zipfile import ZipFile,ZIP_DEFLATED

root=Path(__file__).resolve().parents[1]
engine=root/'build/engine/PhoeyainCli-runtime'
with ZipFile(root/'build/runtime.zip','w',compression=ZIP_DEFLATED,compresslevel=6) as archive:
    for path in sorted(engine.rglob('*')):
        if path.is_file():archive.write(path,path.relative_to(engine).as_posix())
