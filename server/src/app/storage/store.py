from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.core.maintenance import daily_cutoff
from app.bot.pet import (
    RESUME_SLEEP_QUIET, begin_sleep, chat_sent, default_state, finish_sleep, initiative_chance,
    interact, restore_social, settle,
)
from app.channels.qq_groups import DEFAULT_GROUP_INITIATIVE_LIMIT


NIGHT_WINDOW = timedelta(hours=6)
NIGHT_QUIET = timedelta(minutes=30)
NIGHT_LAST_CALL = timedelta(minutes=5)


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as db:
            db.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS bot_state (
                    id TEXT PRIMARY KEY CHECK (id = 'main'),
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    type TEXT NOT NULL,
                    content_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def get_state(self, now: datetime) -> dict[str, Any]:
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = self._load_state(db, now)
            self._save(db, state)
            return state

    def is_sleeping(self, now: datetime) -> bool:
        with self._connect() as db:
            return self._load_state(db, now)["activity"]["kind"] == "sleep"

    def pending_wake_review(self, now: datetime) -> dict | None:
        with self._connect() as db:
            state = self._load_state(db, now)
        review = state.get("wake_review")
        if state["activity"]["kind"] != "sleep" and review and not review.get("done"):
            return review
        return None

    def mark_wake_review(self, woke_at: str, now: datetime, *, session_id=None) -> bool:
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = self._load_state(db, now)
            review = state.get("wake_review", {})
            if (state["activity"]["kind"] == "sleep" or review.get("woke_at") != woke_at
                    or review.get("done") or session_id in review["reviewed"]):
                return False
            if session_id is None:
                review["done"] = True
            else:
                review["reviewed"].append(session_id)
            self._save(db, state)
            return True

    @staticmethod
    def _load_state(db, now):
        row = db.execute("SELECT state_json FROM bot_state WHERE id='main'").fetchone()
        return settle(json.loads(row["state_json"]) if row else default_state(now), now)

    def record_admin_contact(self, now: datetime) -> None:
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = self._load_state(db, now)
            if state["activity"]["kind"] != "sleep":
                restore_social(state, "admin", now)
                self._save(db, settle(state, now))

    def receive_chat(self, now: datetime, *, mentioned=False, group=False, actor_id=None) -> tuple[bool, bool]:
        """Record incoming activity and atomically wake on a direct call."""
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = self._load_state(db, now)
            asleep = state["activity"]["kind"] == "sleep"
            woken = asleep and mentioned
            if woken:
                state = settle(finish_sleep(state, now, natural=False), now)
                if actor_id:
                    state["wake_review"]["waker_id"] = actor_id
            if group and not asleep:
                restore_social(state, "group", now)
                state = settle(state, now)
            if not asleep and state["activity"].get("resume_sleep_at"):
                state["activity"]["resume_sleep_at"] = (now + RESUME_SLEEP_QUIET).isoformat()
            state["chat"]["last_received_at"] = now.isoformat()
            self._save(db, state)
            return not asleep or woken, woken

    def reserve_night(self, now: datetime, *, busy=False) -> dict | None:
        """Claim one bedtime per evening and keep its extraction window across retries."""
        cutoff = daily_cutoff(now)
        window_end = cutoff.isoformat()
        closes_at = cutoff + NIGHT_WINDOW
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = self._load_state(db, now)
            night = state.get("night", {})
            previous_end = night.get("window_end")
            chat = state["chat"]
            last_chat = max(datetime.fromisoformat(value) for value in
                            (chat["idle_since"], chat.get("last_received_at")) if value)
            quiet = not busy and now - last_chat >= NIGHT_QUIET
            due = now < closes_at and (quiet or now >= closes_at - NIGHT_LAST_CALL)
            if due and (previous_end is None or cutoff > datetime.fromisoformat(previous_end)):
                start = night["window_start"] if night.get("pending") else previous_end
                night = {"window_start": start or (cutoff - timedelta(days=1)).isoformat(),
                         "window_end": window_end, "started_at": now.isoformat(), "pending": True}
                state["night"] = night
                begin_sleep(state, now)
            self._save(db, state)
            return night if night.get("pending") else None

    def nightly_learning_window(self, now: datetime) -> dict | None:
        cutoff = daily_cutoff(now)
        if now >= cutoff + NIGHT_WINDOW:
            return None
        with self._connect() as db:
            night = self._load_state(db, now).get("night", {})
        return night if night.get("window_end") == cutoff.isoformat() else None

    def complete_night(self, window_end: str, now: datetime):
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = self._load_state(db, now)
            night = state.get("night", {})
            if night.get("pending") and night.get("window_end") == window_end:
                night["pending"] = False
                state["chat"].update(day=datetime.fromisoformat(window_end).date().isoformat(),
                                     initiative_period_start=now.isoformat(), initiatives=0,
                                     group_initiatives={}, initiative_claimed_at=None)
                self._save(db, state)

    def record_chat_sent(self, now: datetime, *, admin_contact=False, initiative=False) -> dict[str, Any]:
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = chat_sent(self._load_state(db, now), now, admin_contact=admin_contact, initiative=initiative)
            self._save(db, state)
            return state

    def reserve_initiative(self, now: datetime, roll: float) -> dict | None:
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = self._load_state(db, now)
            probability = initiative_chance(state, now)
            chat = state["chat"]
            selected = probability is not None and roll < probability
            if probability is not None:
                chat["last_check_at"] = now.isoformat()
            self._save(db, state)
            if selected:
                return {"day": chat["day"], "idle_since": chat["idle_since"],
                        "checked_at": chat["last_check_at"], "probability": probability}
            return None

    def group_initiative_counts(self, now: datetime) -> dict:
        with self._connect() as db:
            return self._load_state(db, now)["chat"]["group_initiatives"]

    def reserve_group_initiative(self, group_id, reservation, now: datetime) -> int | None:
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = self._load_state(db, now)
            chat = state["chat"]
            checked_at = reservation["checked_at"]
            if (state["activity"]["kind"] == "sleep" or chat["day"] != reservation["day"]
                    or chat["idle_since"] != reservation["idle_since"] or chat["last_check_at"] != checked_at
                    or chat["initiative_claimed_at"] == checked_at):
                return None
            row = db.execute("SELECT initiative_limit FROM conversation_channels WHERE id=?", (group_id,)).fetchone()
            limit = row["initiative_limit"] if row else DEFAULT_GROUP_INITIATIVE_LIMIT
            used = chat["group_initiatives"].get(group_id, 0)
            if used >= limit:
                return None
            chat["group_initiatives"][group_id] = used + 1
            chat["initiatives"] += 1
            chat["initiative_claimed_at"] = checked_at
            self._save(db, state)
            return used + 1

    def migrate_group_initiative_counts(self):
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state_json,updated_at FROM bot_state WHERE id='main'").fetchone()
            state = json.loads(row["state_json"]) if row else {}
            chat = state.get("chat")
            if chat is None or "initiative_period_start" in chat:
                return
            as_of = datetime.fromisoformat(row["updated_at"])
            period = daily_cutoff(as_of)
            midnight = as_of.replace(hour=0, minute=0, second=0, microsecond=0)
            counts = db.execute("""SELECT json_extract(details_json,'$.session') session, count(*) used,
                       julianday(created_at)<julianday(?) AS previous_date
                FROM behavior_records WHERE julianday(created_at)>=julianday(?) AND julianday(created_at)<julianday(?)
                  AND json_extract(details_json,'$.trigger_kind')='initiative'
                  AND json_extract(details_json,'$.session') LIKE 'onebot:group:%' GROUP BY session,previous_date""",
                (midnight.isoformat(), period.isoformat(), (period + timedelta(days=1)).isoformat()))
            # Before 22:00, the old calendar-day counts fall entirely inside the new period.
            current = {}
            if period < midnight and chat.get("day") == as_of.date().isoformat():
                current = dict(chat.get("group_initiatives", {}))
            evening = {}
            for row in counts:
                group_id = row["session"].removeprefix("onebot:group:")
                if row["previous_date"]:
                    evening[group_id] = row["used"]
                else:
                    current[group_id] = max(current.get(group_id, 0), row["used"])
            for group_id, used in evening.items():
                current[group_id] = current.get(group_id, 0) + used
            chat.update(day=period.date().isoformat(), initiative_period_start=period.isoformat(),
                        group_initiatives=current, initiatives=sum(current.values()), initiative_claimed_at=None)
            self._save(db, state)

    def apply_interaction(self, action: str, now: datetime) -> dict[str, Any]:
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = self._load_state(db, now)
            state, speech = interact(state, action, now)
            self._save(db, state)
            db.execute(
                "INSERT INTO events(type, content_json, created_at) VALUES (?, ?, ?)",
                ("pet.interacted", json.dumps({"action": action, "speech": speech}, ensure_ascii=False), now.isoformat()),
            )
            db.commit()
            return state

    @staticmethod
    def _save(db: sqlite3.Connection, state: dict[str, Any]) -> None:
        encoded = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
        db.execute(
            """INSERT INTO bot_state(id, state_json, updated_at) VALUES ('main', ?, ?)
               ON CONFLICT(id) DO UPDATE SET state_json=excluded.state_json, updated_at=excluded.updated_at""",
            (encoded, state["updated_at"]),
        )
