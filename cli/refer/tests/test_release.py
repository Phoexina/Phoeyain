from pathlib import Path
from zipfile import ZipFile
import runpy
import shutil


def test_release_excludes_private_configuration(tmp_path):
    script = Path(__file__).resolve().parents[1] / "packaging/pack_runtime.py"
    (tmp_path / "packaging").mkdir()
    runtime = tmp_path / "build/engine/PhoeyainCli-runtime"
    runtime.mkdir(parents=True)
    (runtime / "engine.exe").write_bytes(b"test")
    for local in ("PhoeyainCli.json", "desktop.local.toml", "messages.db", "session.log"):
        (tmp_path / local).write_text("private")
    runpy.run_path(str(shutil.copy(script, tmp_path / "packaging")))
    with ZipFile(tmp_path / "build/runtime.zip") as bundle:
        assert bundle.namelist() == ["engine.exe"]
