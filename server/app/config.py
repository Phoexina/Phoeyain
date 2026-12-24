from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


LUNA = "gpt-6-luna"
MINI = "gpt-5.4-mini"
DEFAULT_FLASH = (LUNA, MINI, "MiniMax-M3.1-Flash", "glm-5.3-flash", "deepseek-flash")
DEFAULT_VISION = ("MiniMax-M3.1-Flash", "MiniMax-M3")


def ordered_backends(backends, config, route):
    if route is None:
        return backends
    key = {"flash": "flash_models", "reply": "reply_models", "vision": "image_models"}[route]
    if key in config:
        order = config[key]
        if not isinstance(order, list) or any(not isinstance(n, str) or not n.strip() for n in order):
            raise ValueError(f"data/models.toml 的 {key} 需要填写模型名称列表")
        order = list(dict.fromkeys(n.strip() for n in order))
        if set(order) - {b["model"] for b in backends}:
            raise ValueError(f"data/models.toml 的 {key} 引用了未定义的模型")
    elif route == "flash":
        order = DEFAULT_FLASH
        if not any(b["model"] == LUNA for b in backends):
            backends = backends + [dict(b, model=LUNA) for b in backends
                if b["base_url"].rstrip("/") == "https://api.openai.com/v1" and b["model"] == MINI]
    elif route == "vision":
        preferred = config.get("image_model", "")
        if not isinstance(preferred, str):
            raise ValueError("data/models.toml 的 image_model 需要填写模型名称")
        return sorted((b for b in backends if b["model"] in DEFAULT_VISION),
                      key=lambda b: b["model"] != preferred.strip())
    else:
        return [b for b in backends if b["model"] not in (LUNA, MINI)]
    return [b for name in order for b in backends if b["model"] == name]


ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("PHOEYAIN_DATA_DIR", ROOT / "data")))
    timezone: str = field(default_factory=lambda: os.getenv("PHOEYAIN_TIMEZONE", "Asia/Shanghai"))
    admin_token: str = field(default_factory=lambda: os.getenv("PHOEYAIN_ADMIN_TOKEN", ""), repr=False)
    channel_token: str = field(default_factory=lambda: os.getenv("PHOEYAIN_CHANNEL_TOKEN", ""), repr=False)
    qqbot_app_id: str = field(default_factory=lambda: os.getenv("PHOEYAIN_QQBOT_APP_ID", ""))
    qqbot_app_secret: str = field(default_factory=lambda: os.getenv("PHOEYAIN_QQBOT_APP_SECRET", ""), repr=False)
    qqbot_secondary_app_id: str = field(default_factory=lambda: os.getenv("PHOEYAIN_QQBOT_SECONDARY_APP_ID", ""))
    qqbot_secondary_app_secret: str = field(default_factory=lambda: os.getenv("PHOEYAIN_QQBOT_SECONDARY_APP_SECRET", ""), repr=False)
    allowed_hosts: tuple[str, ...] = field(default_factory=lambda: tuple(
        x.strip() for x in os.getenv("PHOEYAIN_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",") if x.strip()))
    llm_url: str = field(default_factory=lambda: os.getenv("PHOEYAIN_LLM_BASE_URL", ""))
    llm_key: str = field(default_factory=lambda: os.getenv("PHOEYAIN_LLM_API_KEY", ""), repr=False)
    llm_model: str = field(default_factory=lambda: os.getenv("PHOEYAIN_LLM_MODEL", ""))
    v1_path: str = field(default_factory=lambda: os.getenv("PHOEYAIN_V1_PATH", ""))
    short_hours: int = field(default_factory=lambda: int(os.getenv("PHOEYAIN_SHORT_MEMORY_HOURS", "72")))
    rebuild_hour: int = field(default_factory=lambda: int(os.getenv("PHOEYAIN_REBUILD_HOUR", "4")))
    group_wait: int = field(default_factory=lambda: int(os.getenv("PHOEYAIN_GROUP_WAIT", "0")))
    group_probability: float = field(default_factory=lambda: float(os.getenv("PHOEYAIN_GROUP_PROBABILITY", "1")))

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir)
        ZoneInfo(self.timezone)
        if not 0 <= self.rebuild_hour <= 23 or not 1 <= self.short_hours <= 8760:
            raise ValueError("重建小时须为 0–23，短期记忆期限须为 1–8760 小时")
        if not 0 <= self.group_probability <= 1 or self.group_wait < 0:
            raise ValueError("群聊调度配置无效")

    def backend(self, purpose: str = "chat") -> dict:
        """Read existing credentials only in memory; never copy them into the v2 DB."""
        result = {"base_url": self.llm_url, "api_key": self.llm_key, "model": self.llm_model}
        if self.v1_path and not all(result.values()):
            import yaml
            path = Path(self.v1_path).resolve() / "config.yaml"
            if not path.is_file():
                return result
            raw = path.read_text(encoding="utf-8")
            raw = re.sub(r"\$\{(\w+)\}", lambda m: os.getenv(m[1], ""), raw)
            legacy = (yaml.safe_load(raw) or {}).get("llm", {})
            section = legacy.get(purpose, {})
            if isinstance(section, str):
                section = {"model": section}
            for key in result:
                result[key] = result[key] or section.get(key, legacy.get(key, ""))
        return result

    def backends(self, purpose: str = "chat", *, images: bool = False, route: str | None = None) -> list[dict[str, str]]:
        """Read provider priority and keys from local configuration or the environment."""
        route = "vision" if images else route
        path = self.data_dir / "models.toml"
        try:
            with path.open("rb") as file:
                config = tomllib.load(file)
        except FileNotFoundError:
            return ordered_backends([self.backend(purpose)], {}, route)
        except (OSError, ValueError):
            raise ValueError("无法读取 data/models.toml 模型配置") from None
        models = config.get("models")
        if not isinstance(models, list) or not models:
            raise ValueError("data/models.toml 需要至少一项 [[models]] 配置")
        backends = []
        for number, item in enumerate(models, start=1):
            if isinstance(item, dict) and item.get("source") == "default" and set(item) <= {"source", "model"}:
                backend = self.backend(purpose)
                if "model" in item:
                    if not isinstance(item["model"], str) or not item["model"].strip():
                        raise ValueError(f"模型配置第 {number} 项需要有效的 model")
                    backend["model"] = item["model"].strip()
                backends.append(backend)
                continue
            if (not isinstance(item, dict) or set(item) not in ({"base_url", "model", "api_key_env"}, {"base_url", "model", "api_key"})
                    or any(not isinstance(value, str) or not value.strip() for value in item.values())):
                raise ValueError(f"模型配置第 {number} 项需要 base_url、model，以及 api_key 或 api_key_env")
            url = item["base_url"].strip().rstrip("/")
            try:
                address = urlsplit(url)
                if (address.scheme not in {"http", "https"} or not address.hostname
                        or address.username or address.password or address.query or address.fragment):
                    raise ValueError
            except ValueError:
                raise ValueError(f"模型配置第 {number} 项的 base_url 无效") from None
            key = item.get("api_key", "").strip()
            if "api_key_env" in item:
                key_env = item["api_key_env"].strip()
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_env):
                    raise ValueError(f"模型配置第 {number} 项需要填写密钥环境变量名")
                key = os.getenv(key_env, "").strip()
            backends.append({"base_url": url, "model": item["model"].strip(), "api_key": key})
        return ordered_backends(backends, config, route)
