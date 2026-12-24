import asyncio

import httpx

from app.bot.reply_planning import PROMPT_DIR
from app.core.config import Settings
from app.media.avatar import ARTWORKS
from app.web.api import create_app


def test_admin_and_prompt_assets_are_independent_of_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    settings = Settings(data_dir=tmp_path / "storage", v1_path="")
    transport = httpx.ASGITransport(app=create_app(settings))

    async def check_web():
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            assert (await client.get("/health")).json()["ok"]
            assert (await client.get("/")).status_code == 200
            for asset in ("app.js", "style.css", "assets/phoeyain.png", "voice.html"):
                assert (await client.get("/static/" + asset)).status_code == 200

    asyncio.run(check_web())
    assert (ARTWORKS / "front.png").is_file()
    for template in ("reply_group.prompt", "expression_selector.prompt"):
        assert (PROMPT_DIR / template).read_text(encoding="utf-8").strip()
