"""Resolve ordered model queues independently of configuration storage."""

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
