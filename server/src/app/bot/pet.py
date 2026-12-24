from __future__ import annotations
from copy import deepcopy
from datetime import datetime, timedelta
import re
from typing import Any

from app.core.maintenance import daily_cutoff
from app.prompts.prompt_settings import Prompt


CHAT_COST = 1
INITIATIVE_COST = 10
RECOVERY_INTERVAL = timedelta(hours=1)
RECOVERY_POINTS = 10
INITIATIVE_IDLE = timedelta(hours=1)
INITIATIVE_INTERVAL = timedelta(minutes=30)
INITIATIVE_BASE_CHANCE = 0.20
EMOTION_POINTS = {"happy": 10, "unhappy": -10}
DIRECTED_PLEASURE_POINTS = {"happy": 5, "unhappy": -5}
AFFINITY_EMOTION_POINTS = {"happy": 1, "unhappy": -5}
SOCIAL_RULES = {
    "group": (timedelta(hours=6), 10, 2, "满六小时没有群消息"),
    "admin": (timedelta(hours=4), 5, 4, "满四小时没有和管理员互动"),
}
SLEEP_DURATION = timedelta(hours=8)
RESUME_SLEEP_QUIET = timedelta(minutes=10)
INTERRUPTED_SLEEP_RECOVERY_FACTOR = 0.8
SLEEP_RECOVERY = {"pleasure": 10}
EARLY_WAKE_COST = {"pleasure": 10}
MOOD_HISTORY_LIMIT = 10


class EmotionConfirmationRequired(ValueError):
    def __init__(self, event_id, message):
        super().__init__(message)
        self.event_id = event_id


MOOD_TIERS = (
    (0, "很难过",
     "现在很难过，说话会轻一些、慢一点。想接话时，挑一句你真想对这个人说的话，"
     "可以有一点迟疑或亲近感。熟悉的人来找你，你会珍惜和对方待着的这一会儿。"
     "让难过藏在语气和想说的话里。说到心事时，自然说出自己的感受。"),
    (25, "低落",
     "现在有点低落，说话温和安静。遇到喜欢的东西，还是会被一个小细节打动，"
     "顺着这一刻的感受接话，让心情自然流露。"),
    (45, "平静", "现在心情平静，语气自然，认真接话。可以关心或追问，按话题本身的情绪表达。"),
    (65, "安心", "现在感到安心，语气自在温暖。和熟悉的人可以更亲近，偶尔撒娇。"),
    (80, "开心", "现在心情很好，语气轻快明亮。可以自然感叹或分享喜悦，跟随话题的节奏。"),
)


def clamp(value: float) -> float:
    return round(max(0.0, min(100.0, value)), 2)


def default_state(now: datetime) -> dict[str, Any]:
    period = daily_cutoff(now)
    return {"name":"Phoeyain", "schema_version":2, "appearance":"idle",
            "emotion":{"pleasure":70.0,"curiosity":62.0},
            "activity":{"kind":"idle","started_at":None},
            "speech":"我在这里。", "last_change":{"reason":"初始状态","at":now.isoformat()},
            "chat": {"idle_since": now.isoformat(), "recovered_through": now.isoformat(),
                     "last_check_at": None, "day": period.date().isoformat(), "initiative_period_start": period.isoformat(),
                     "initiatives": 0,
                     "group_initiatives": {}, "initiative_claimed_at": None},
            "social": new_social_clock(now),
            "updated_at":now.isoformat()}


def new_social_clock(now):
    return {kind: {"through": now.isoformat(), "steps": 0, "loss": 0}
            for kind in SOCIAL_RULES}


def emotion_label(state: dict[str, Any]) -> str:
    return mood_tier(state["emotion"]["pleasure"])[1]


def mood_tier(pleasure):
    return next(tier for tier in reversed(MOOD_TIERS) if pleasure >= tier[0])


AFFINITY_TIERS = (
    (90, "你很喜欢、信任这个人。主动关心对方的近况，接住对方的分享；相处时多用亲近、放松的语气，可以自然撒娇、分享自己的心事，也可以直接说委屈和需求。"),
    (65, "你对这个人有好感。友好地接话，对感兴趣的内容可以追问；对方分享近况时给予关心，合适时主动聊两句或分享自己的感受。"),
    (50, "你对这个人的感受是中立的。围绕当前话题平常地回应，按对方实际说的话判断是否接话，保持礼貌和正常分寸。"),
    (20, "你不太喜欢这个人。语气平淡、回复简短，减少主动搭话和分享私事；需要交流时把事情说清楚，有不满就针对当前具体言行表达，保持基本礼貌。"),
    (0, "你很反感这个人。明显保持距离，减少主动接话；必要的交流用简短直接的语言说清楚，遇到冒犯时明确表达不满和边界，想结束闲聊时可以保持沉默。"),
)


AFFINITY_PROMPTS = {minimum: Prompt(f'affinity_{minimum}', text) for minimum, text in AFFINITY_TIERS}
MOOD_PROMPTS = {minimum: Prompt(f'mood_{minimum}', text) for minimum, _, text in MOOD_TIERS}
MOOD_MISSES_GROUP = Prompt('mood_misses_group', '群里安静了一阵，你有点想念大家。有人来接话时，可以自然流露舍不得这会儿结束的感觉。')
MOOD_MISSES_ADMINS = Prompt('mood_misses_admins', '有一阵没和管理员聊过，心里有一点想念。遇到熟悉的人，可以把这份想念带进一句温柔的接话。')


def affinity_guidance(affinity, repo=None):
    return next(prompt.read(repo) for minimum, prompt in AFFINITY_PROMPTS.items() if max(0, affinity) >= minimum)


def initialize_daily_emotions(state, now):
    history = state.get('mood_history', [])
    start = state.setdefault('emotion_day_started_at', state.get('wake_review', {}).get('woke_at')
                            or (history[0]['time'] if history else state.get('updated_at', now.isoformat())))
    if 'automatic_mood_history' not in state:
        state['automatic_mood_history'] = [dict(row) for row in history
            if datetime.fromisoformat(row['time']) >= datetime.fromisoformat(start)
            and 'target_id' not in row and not row['reason'].startswith('表达自己的')]


def change_pleasure(state, points, reason, now, *, target_id=None, automatic=True):
    initialize_daily_emotions(state, now)
    before = state["emotion"]["pleasure"]
    after = clamp(before + points)
    state["emotion"]["pleasure"] = after
    time = now.isoformat()
    state["last_change"] = {"reason": reason, "at": time}
    if after != before:
        history = state.setdefault("mood_history", [])
        history.append({"time": time, "direction": "好转" if after > before else "变差", "reason": reason})
        if target_id is not None:
            history[-1]["target_id"] = target_id
        del history[:-MOOD_HISTORY_LIMIT]
        if automatic:
            state['automatic_mood_history'].append({'time': time, 'direction': '好转' if after > before else '变差', 'reason': reason})
    return round(after - before, 2)


def settle_social(state, now):
    due = []
    for kind, (interval, points, limit, reason) in SOCIAL_RULES.items():
        clock = state["social"][kind]
        through = datetime.fromisoformat(clock["through"])
        steps = min(limit - clock["steps"], (now - through) // interval)
        if steps <= 0:
            continue
        clock["steps"] += steps
        clock["through"] = (through + steps * interval).isoformat()
        due.extend((through + step * interval, clock, points, reason) for step in range(1, steps + 1))
    for at, clock, points, reason in sorted(due, key=lambda change: change[0]):
        if state["emotion"]["pleasure"] > 0:
            delta = change_pleasure(state, -points, reason, at)
            clock["loss"] = clamp(clock["loss"] - delta)


def restore_social(state, kind, now):
    clock = state["social"][kind]
    restored = clock["loss"]
    clock.update(through=now.isoformat(), loss=0)
    if restored:
        reason = "群里重新有消息，补回愉悦度" if kind == "group" else "重新和管理员说话，补回愉悦度"
        change_pleasure(state, restored, reason, now)
    return restored


def mood_guidance(state, repo=None):
    p = state["emotion"]["pleasure"]
    tone = MOOD_PROMPTS[mood_tier(p)[0]].read(repo)
    social = state["social"]
    if p < 45 and social["group"]["loss"]:
        tone += MOOD_MISSES_GROUP.read(repo)
    elif social["admin"]["loss"]:
        tone += MOOD_MISSES_ADMINS.read(repo)
    return tone


def is_chat_contact(text, names, *, direct=False, mentioned=False):
    if direct or mentioned:
        return True
    folded = re.sub(r"\[(?:@提及|图片附件|引用消息[^\]]*)\]", "", text).strip().casefold()
    names = [name.casefold() for name in names if name.strip()]
    named = False
    for name in names:
        if name.isascii():
            named |= bool(re.search(r"(?<![a-z0-9_])" + re.escape(name) + r"(?![a-z0-9_])", folded))
        elif len(name) >= 3:
            named |= name in folded
        else:
            named |= folded.strip("，,。！？!?~～ ") == name or ("@" + name) in folded
    return named


def begin_sleep(state, now):
    activity = state["activity"]
    if activity["kind"] != "sleep":
        remaining = activity.get("sleep_remaining_seconds")
        duration = SLEEP_DURATION if remaining is None else timedelta(seconds=remaining)
        state["activity"] = {"kind": "sleep", "started_at": now.isoformat(),
                             "wake_at": (now + duration).isoformat()}
        if interruptions := activity.get("sleep_interruptions"):
            state["activity"]["sleep_interruptions"] = interruptions
        state.get("wake_review", {}).pop("waker_id", None)
        state["appearance"] = "sleeping"
        state["speech"] = "我先睡一会儿。"
        state["last_change"] = {"reason": "继续休息" if remaining is not None else "开始休息",
                                "at": now.isoformat()}
    return state


def finish_sleep(state, now, *, natural):
    sleep = state["activity"]
    started = datetime.fromisoformat(sleep["started_at"])
    for clock in state["social"].values():
        clock.update(through=now.isoformat(), steps=0)
    state["chat"].update(idle_since=now.isoformat(), recovered_through=now.isoformat())
    changes = SLEEP_RECOVERY if natural else EARLY_WAKE_COST
    direction = 1 if natural else -1
    interruptions = sleep.get("sleep_interruptions", 0)
    if natural:
        curiosity = state["emotion"]["curiosity"]
        recovery = (100 - curiosity) * INTERRUPTED_SLEEP_RECOVERY_FACTOR ** interruptions
        state["emotion"]["curiosity"] = clamp(curiosity + recovery)
    reason = "睡满八小时自然醒" if natural else "被提前叫醒"
    state['emotion_day_started_at'] = now.isoformat()
    state['automatic_mood_history'] = []
    change_pleasure(state, direction * changes["pleasure"], reason, now)
    state["activity"] = {"kind": "idle", "started_at": None}
    if not natural:
        wake_at = datetime.fromisoformat(sleep["wake_at"])
        state["activity"].update(
            sleep_remaining_seconds=(wake_at - now).total_seconds(),
            resume_sleep_at=(now + RESUME_SLEEP_QUIET).isoformat(),
            sleep_interruptions=interruptions + 1,
        )
    state["wake_review"] = {"slept_at": started.isoformat(), "woke_at": now.isoformat(), "reviewed": []}
    state["appearance"] = "idle"
    state["speech"] = "睡醒啦。" if natural else "唔……谁在叫我？"
    return state


def settle(state: dict[str, Any], now: datetime) -> dict[str, Any]:
    result = deepcopy(state)
    initialize_daily_emotions(result, now)
    old = result.get("emotion", {})
    result["emotion"] = {k:clamp(old.get(k, value)) for k,value in (("pleasure",70),("curiosity",62))}
    if result.get("schema_version") != 2:
        result["last_change"] = {"reason":"切换为愉悦度与探索欲；保留原有两项数值", "at":now.isoformat()}
    result["schema_version"] = 2
    result.pop("body", None)
    chat = result.setdefault("chat", default_state(now)["chat"])
    chat.setdefault("group_initiatives", {})
    chat.setdefault("initiative_claimed_at", None)
    activity = result["activity"]
    social = result.get("social", {})
    if "group" not in social:
        # Start the new counters without charging retroactively under the new rules.
        since = datetime.fromisoformat(activity["started_at"]) if activity["kind"] == "sleep" else now
        result["social"] = new_social_clock(since)
        result["social"]["group"]["loss"] = social.get("contact_loss", clamp(social.get("contact_steps", 0) * 8))
        result["social"]["admin"]["loss"] = social.get("admin_loss", clamp(social.get("admin_steps", 0) * 3))
    if activity.get("resume_sleep_at"):
        resume_at = datetime.fromisoformat(activity["resume_sleep_at"])
        if now >= resume_at:
            begin_sleep(result, resume_at)
            activity = result["activity"]
    active_time = now
    if activity["kind"] == "sleep":
        started = datetime.fromisoformat(activity["started_at"])
        wake_at = datetime.fromisoformat(activity.setdefault("wake_at", (started + SLEEP_DURATION).isoformat()))
        if now >= wake_at:
            finish_sleep(result, wake_at, natural=True)
        else:
            active_time = min(now, started)
    recovered_through = datetime.fromisoformat(chat["recovered_through"])
    intervals = (active_time - recovered_through) // RECOVERY_INTERVAL
    if intervals > 0:
        before = result["emotion"]["curiosity"]
        result["emotion"]["curiosity"] = clamp(before + intervals * RECOVERY_POINTS)
        chat["recovered_through"] = (recovered_through + intervals * RECOVERY_INTERVAL).isoformat()
        if result["emotion"]["curiosity"] > before:
            result["last_change"] = {"reason": "一段时间没有发消息，探索欲恢复", "at": now.isoformat()}
    settle_social(result, active_time)
    result["updated_at"] = now.isoformat()
    result["emotion_label"] = emotion_label(result)
    p,c = result["emotion"]["pleasure"],result["emotion"]["curiosity"]
    result["behavior"] = {
        "tone": mood_guidance(result),
        "reflection":"可回顾近期具体经历，避免重复反思" if p<45 else "有相关经历时再反思",
        "exploration":"愿意了解新信息、追问或提出相关话题" if c>=65 else "有明确线索时追问" if c>=35 else "减少探索性追问，不强行开启新话题",
        "initiate_topic":c>=65,
        "initiation_constraint":"仅有具体相关话题且符合渠道权限与发送间隔时考虑主动交流"
    }
    return result


def chat_sent(state: dict[str, Any], now: datetime, *, admin_contact=False, initiative=False) -> dict[str, Any]:
    state["emotion"]["curiosity"] = clamp(state["emotion"]["curiosity"] - (INITIATIVE_COST if initiative else CHAT_COST))
    state["chat"].update(idle_since=now.isoformat(), recovered_through=now.isoformat())
    state["last_change"] = {"reason": "主动发言，探索欲减少" if initiative else "普通回复，探索欲减少", "at": now.isoformat()}
    if admin_contact:
        restore_social(state, "admin", now)
    return settle(state, now)


def express(state: dict[str, Any], emotion: str, now: datetime, *, affinity: int | None = None,
            target_name: str = "一位发言者", target_id: str | None = None, reason: str = "") -> dict[str, Any]:
    points = EMOTION_POINTS[emotion]
    if affinity is not None:
        points = DIRECTED_PLEASURE_POINTS[emotion] * (affinity / 100)
    label = {"happy": "开心", "unhappy": "不开心"}[emotion]
    subject = f"对{target_name}表达" if affinity is not None else "表达自己的"
    description = subject + label
    if affinity is not None and emotion == "unhappy":
        description = f"对{target_name}生气"
    if reason:
        description += "，因为" + reason
    change_pleasure(state, points, description, now, target_id=target_id, automatic=False)
    return settle(state, now)


def initiative_chance(state: dict[str, Any], now: datetime) -> float | None:
    chat = state["chat"]
    if state["activity"]["kind"] == "sleep":
        return None
    if now - datetime.fromisoformat(chat["idle_since"]) < INITIATIVE_IDLE:
        return None
    last_check = chat["last_check_at"]
    if last_check and now - datetime.fromisoformat(last_check) < INITIATIVE_INTERVAL:
        return None
    pleasure = state['emotion']['pleasure']
    mood_multiplier = 1 + ((pleasure - 50) / 50) ** 2
    return INITIATIVE_BASE_CHANCE * state["emotion"]["curiosity"] / 100 * mood_multiplier


def interact(state: dict[str, Any], action: str, now: datetime) -> tuple[dict[str, Any], str]:
    result = settle(state, now)
    changes = {
        "greet":("收到问候","你好，我在这里。"),
        "share":("收到新见闻","有新的见闻？我想听听。"),
        "company":("有人安静陪伴","一起待一会儿也很好。"),
        "reflect":("整理已有想法","先整理一下最近发生的事。"),
        "sleep":("开始休息","那我休息一会儿。"),
        "wake":("结束休息","我在，你想聊些什么？")
    }
    if action not in changes:
        raise ValueError(f"不支持的互动: {action}")
    reason,speech = changes[action]
    if action == "wake" and result["activity"]["kind"] == "sleep":
        raise ValueError("睡眠期间只能通过明确的 @ 提及唤醒")
    if action == "sleep":
        result = begin_sleep(result, now)
    result["appearance"] = "sleeping" if result["activity"]["kind"]=="sleep" else "idle"
    result["speech"] = speech
    result["last_change"] = {"reason":reason,"at":now.isoformat()}
    return settle(result,now),speech
