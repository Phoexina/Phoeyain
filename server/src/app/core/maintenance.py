from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from app.core.config import Settings
    from app.storage.repository import Repository

log = logging.getLogger(__name__)
DAILY_TIMEZONE = ZoneInfo("Asia/Shanghai")


def daily_cutoff(now: datetime) -> datetime:
    local_now = now.astimezone(DAILY_TIMEZONE)
    cutoff = local_now.replace(hour=22, minute=0, second=0, microsecond=0)
    return cutoff if local_now >= cutoff else cutoff - timedelta(days=1)


def due_key(now: datetime, hour: int) -> str:
    day = now.date() if now.hour >= hour else now.date() - timedelta(days=1)
    return day.isoformat()


def maintenance_once(repo: Repository, settings: Settings, now: datetime) -> dict:
    repo.prune_chat_images(now)
    return repo.rebuild(now, "daily", due_key(now, settings.rebuild_hour))


async def maintenance_loop(repo: Repository, settings: Settings, now):
    while True:
        try:
            await asyncio.to_thread(maintenance_once, repo, settings, now())
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("每日记忆索引重建失败；下一轮会重试")
        await asyncio.sleep(60)
