"""Keep the protocol and gateway usable without initializing a desktop UI."""
import ast
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2] / "src"


@pytest.mark.parametrize("package, forbidden", [
    ("messaging", {"ui", "PySide6", "bridge", "entry"}),
    ("bridge", {"ui", "PySide6", "entry"}),
])
def test_layer_dependencies(package, forbidden):
    for path in (ROOT / package).rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                modules = [node.module]
            else:
                continue
            for module in modules:
                assert module.split(".")[0] not in forbidden, f"{path}:{node.lineno} imports {module}"


def test_bridge_loads_without_qt():
    subprocess.run([sys.executable, "-c", """
import sys
import bridge.service, bridge.connection_settings, bridge.tray_worker, bridge.unified
assert "PySide6" not in sys.modules and "ui" not in sys.modules
"""], cwd=ROOT, check=True)
