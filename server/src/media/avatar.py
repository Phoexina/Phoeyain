"""Read-only, authenticated avatar assets. No uploads, inference or state writes."""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

from fastapi import HTTPException

ARTWORKS = Path(__file__).resolve().parent / "avatar_assets"
CORE_FILE = "live2dcubismcore.min.js"
MODEL_FILE = "model.model3.json"
MAX_ASSET = 64 * 1024 * 1024
MAX_TOTAL = 256 * 1024 * 1024


def safe_asset(root: Path, name: str) -> Path:
    # Never expose the data directory as a general static-file tree.
    if not name or any(c in name for c in "\\:%?#") or any(ord(c) < 32 for c in name):
        raise ValueError("模型资源路径无效")
    parts = PurePosixPath(name)
    if parts.is_absolute() or any(p in {".", ".."} for p in name.split("/")):
        raise ValueError("模型资源不能越过模型目录")
    target = (root / name).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        raise ValueError("模型缺少资源，或资源不在模型目录内")
    if target.stat().st_size > MAX_ASSET:
        raise ValueError("单个模型资源不能超过 64 MiB")
    return target


def model_files(root: Path) -> list[str]:
    """Allow only references declared by a valid Cubism 3/4 model manifest."""
    entry = safe_asset(root, MODEL_FILE)
    if entry.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("模型入口文件过大")
    try:
        data = json.loads(entry.read_text(encoding="utf-8-sig"))
        refs = data["FileReferences"]
        if not isinstance(refs, dict) or not isinstance(refs.get("Moc"), str) or not refs["Moc"].endswith(".moc3"):
            raise ValueError()
        textures = refs["Textures"]
        if not isinstance(textures, list) or not 1 <= len(textures) <= 32:
            raise ValueError()
        if any(not isinstance(name, str) or PurePosixPath(name).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"} for name in textures):
            raise ValueError()
        files = [MODEL_FILE, refs["Moc"], *textures]
        for key in ("Physics", "Pose", "UserData", "DisplayInfo"):
            if refs.get(key):
                if not isinstance(refs[key], str) or not refs[key].lower().endswith(".json"):
                    raise ValueError()
                files.append(refs[key])
        motions = refs.get("Motions", {})
        expressions = refs.get("Expressions", [])
        if not isinstance(motions, dict) or not isinstance(expressions, list):
            raise ValueError()
        for group in motions.values():
            if not isinstance(group, list):
                raise ValueError()
            for motion in group:
                files.append(motion["File"])
                if motion.get("Sound"):
                    files.append(motion["Sound"])
        files.extend(expression["File"] for expression in expressions)
        if len(files) > 512 or any(not isinstance(name, str) for name in files):
            raise ValueError()
        allowed = {".json", ".moc3", ".png", ".jpg", ".jpeg", ".webp", ".wav", ".mp3", ".ogg"}
        if any(PurePosixPath(name).suffix.lower() not in allowed for name in files):
            raise ValueError()
    except (KeyError, TypeError, ValueError, AttributeError, UnicodeError) as exc:
        raise ValueError("模型入口格式不完整或含有不支持的资源类型") from exc
    files = list(dict.fromkeys(files))
    if sum(safe_asset(root, name).stat().st_size for name in files) > MAX_TOTAL:
        raise ValueError("模型总大小不能超过 256 MiB")
    return files


class AvatarAssets:
    def __init__(self, data_dir: Path):
        self.root = data_dir / "avatar"

    def core(self) -> Path:
        return safe_asset(self.root / "runtime", CORE_FILE)

    def status(self) -> dict:
        try:
            self.core()
            core_ready = True
        except ValueError:
            core_ready = False
        model = None
        error = ""
        if (self.root / "model" / MODEL_FILE).exists():
            try:
                model = {"entry": MODEL_FILE, "files": model_files(self.root / "model")}
            except ValueError as exc:
                error = str(exc)
        return {
            "artworks": [{"id": "front", "name": "正坐"}, {"id": "relaxed", "name": "侧坐"}],
            "core_ready": core_ready, "model": model, "model_error": error,
        }

    def model_asset(self, name: str) -> Path:
        if name not in model_files(self.root / "model"):
            raise HTTPException(404, "该文件不是模型声明的资源")
        return safe_asset(self.root / "model", name)

    def comparison_root(self, variant: str) -> Path:
        if variant not in {"v12", "autorig"}:
            raise ValueError("未知对照模型")
        return self.root / "comparisons" / variant

    def comparison_asset(self, variant: str, name: str) -> Path:
        root = self.comparison_root(variant)
        if name not in model_files(root):
            raise ValueError("该文件不是模型声明的资源")
        return safe_asset(root, name)
