import asyncio
import json
from datetime import timedelta

import pytest

from app.memory.daily_memory import nightly_once
from app.storage.repository import Repository
from conftest import FakeInference
from sample_data import event, setup
from sample_data import record


DIARY_TEXT = (
    "今天听了大家说话，有几句话让我觉得很亲近。我还想再听听他们后来聊了些什么。"
    "安静下来之后，我才发现自己还惦记着那些没来得及接上的话。"
    "有时候一句简单的招呼就能让我高兴一阵子。今晚先把这份开心记下来，"
    "明天有机会再和大家说话。"
)


def diary_response(content=DIARY_TEXT):
    return {"tool_calls": [{"function": {"name": "write_diary", "arguments": json.dumps({"content": content})}}]}


def test_nightly_sorting_starts_after_quiet_and_sleep_recovers_once(repo, now):
    cutoff = now.replace(hour=22)
    recent_chat = cutoff + timedelta(minutes=10)
    bedtime = recent_chat + timedelta(minutes=30)
    repo.get_state(now)
    old = record(repo, cutoff - timedelta(minutes=10))
    later = record(repo, recent_chat, "这是下一个整理窗口的聊天。")
    repo.receive_chat(recent_chat)
    empty_entries = {"tool_calls": [{"function": {"name": "remember", "arguments": '{"entries":[]}'}}]}
    inference = FakeInference([empty_entries, diary_response()])

    async def run():
        assert not await nightly_once(repo, inference, lambda: recent_chat)
        assert not await nightly_once(repo, inference, lambda: bedtime, busy=True)
        assert await nightly_once(repo, inference, lambda: bedtime)
        assert not await nightly_once(repo, inference, lambda: bedtime + timedelta(minutes=1))

    before = repo.get_state(bedtime)["emotion"]
    asyncio.run(run())
    assert [call["tools"][0]["function"]["name"] for call in inference.requests] == ["remember", "write_diary"]
    assert [row["content"] for row in repo.diaries(10, 0)["items"]] == [DIARY_TEXT]
    request = json.loads(inference.requests[0]["messages"][1]["content"])
    assert [row["id"] for row in request["records"]] == [old["id"]]
    assert repo.memory(old["id"])["long_checkpoint"]
    assert repo.memory(later["id"])["long_checkpoint"] is None
    reopened = Repository(repo.path)
    wake_at = bedtime + timedelta(hours=8)
    asleep = reopened.get_state(wake_at - timedelta(seconds=1))
    assert asleep["activity"] == {"kind": "sleep", "started_at": bedtime.isoformat(), "wake_at": wake_at.isoformat()}
    assert asleep["emotion"] == before
    awake = reopened.get_state(wake_at)
    assert awake["activity"]["kind"] == "idle"
    assert awake["emotion"] == {"curiosity": 100,
                                "pleasure": min(100, before["pleasure"] + 10)}
    assert all(clock["steps"] == 0 and clock["through"] == wake_at.isoformat()
               for clock in awake["social"].values())
    assert repo.get_state(wake_at)["emotion"] == awake["emotion"]
    assert awake["mood_history"][-1] == {"time": wake_at.isoformat(), "direction": "好转", "reason": "睡满八小时自然醒"}


def test_unfinished_nightly_job_retries_without_restarting_sleep(repo, now):
    close_at = (now + timedelta(days=1)).replace(hour=4)
    repo.get_state(now)
    record(repo, now)
    group = "567890123"
    evening = now.replace(hour=21)
    reservation = repo.reserve_initiative(evening, 0)
    assert repo.reserve_group_initiative(group, reservation, evening) == 1
    assert repo.reserve_night(close_at - timedelta(minutes=6), busy=True) is None
    started = close_at - timedelta(minutes=5)
    window = repo.reserve_night(started, busy=True)
    assert window and window["started_at"] == started.isoformat()
    assert repo.receive_chat(started + timedelta(minutes=1), mentioned=True) == (True, True)
    invalid = FakeInference([{"content": "没有工具调用"}])
    with pytest.raises(ValueError):
        asyncio.run(nightly_once(repo, invalid, lambda: close_at + timedelta(minutes=1)))
    reopened = Repository(repo.path)
    assert reopened.group_initiative_counts(close_at + timedelta(minutes=1)) == {group: 1}
    empty_entries = {"tool_calls": [{"function": {"name": "remember", "arguments": '{"entries":[]}'}}]}
    retry = FakeInference([empty_entries, diary_response()])
    later = close_at + timedelta(minutes=2)
    assert asyncio.run(nightly_once(reopened, retry, lambda: later))
    assert reopened.get_state(later)["activity"]["kind"] == "idle"
    assert reopened.group_initiative_counts(later) == {}
    assert not asyncio.run(nightly_once(reopened, retry, lambda: later))


def test_quiet_night_retries_diary_without_duplicate(repo, now):
    bedtime = now.replace(hour=22, minute=30)
    repo.get_state(now)
    invalid = FakeInference([diary_response("太短")])
    with pytest.raises(ValueError, match="日记提交无效"):
        asyncio.run(nightly_once(repo, invalid, lambda: bedtime))
    assert repo.diaries(10, 0)["items"] == []
    assert repo.get_state(bedtime)["night"]["pending"]

    valid = FakeInference([diary_response()])
    assert asyncio.run(nightly_once(repo, valid, lambda: bedtime))
    assert not asyncio.run(nightly_once(repo, valid, lambda: bedtime + timedelta(minutes=1)))
    assert len(valid.requests) == 1
    diary_input = json.loads(valid.requests[0]["messages"][1]["content"])
    assert diary_input["records"] == []
    assert repo.diaries(10, 0)["total"] == 1


@pytest.mark.parametrize("call", [None, "（小啾！？）🐦", "小啾小啾"],
                         ids=["native-mention", "name-only", "repeated-name"])
def test_sleep_archives_messages_and_wakes_only_on_direct_calls(repo, now, call):
    repo.apply_interaction("sleep", now)
    at = now + timedelta(hours=1)
    inference = FakeInference([{"tool_calls": [{"id": "finish", "function": {
        "name": "stay_silent", "arguments": '{"reason":"看看群友在聊什么"}'}}]}])
    channels = setup(repo, at, inference)
    bird = repo.user(repo.get_setting("bot_id"))
    repo.save_user({**bird, "names": ["Phoeyain", "小啾"]}, at, expected_etag=bird["etag"])
    repo.set_setting("group_probability", 0)
    sid = "onebot:group:567890123"

    async def receive(mid, message):
        await channels.receive("onebot", event(message_id=mid, message=message))
        await asyncio.gather(*list(channels.running))

    async def run():
        await receive(1, [{"type": "text", "data": {"text": "@Phoeyain 普通文字"}}])
        await receive(2, [{"type": "at", "data": {"qq": "all"}}])
        private = await channels.companion.chat(repo.user("mom"), "qqofficial:private:owner", "private", "在吗")
        assert private["decision"] == "sleeping"
        assert not inference.requests
        assert repo.get_state(at)["activity"]["kind"] == "sleep"
        parts = [{"type": "text", "data": {"text": call}}] if call else [
            {"type": "at", "data": {"qq": "456789012"}}]
        await receive(3, parts)
        await channels.companion.close()

    asyncio.run(run())
    state = repo.get_state(at)
    assert state["activity"]["kind"] == "idle"
    assert state["emotion"] == {"pleasure": 60, "curiosity": 62}
    assert state["mood_history"][-1]["reason"] == "被提前叫醒"
    assert len(inference.requests) == 1
    assert "你刚睡醒" in inference.requests[0]["messages"][0]["content"]
    wake_input = json.loads(inference.requests[0]["messages"][1]["content"])["source_data"]
    assert wake_input["sleep_interruption"]["waker_ref"] == repo.user("mom")["ref"]
    if call:
        envelopes = [json.loads(m["content"])["server_envelope"] for m in inference.requests[0]["messages"][2:]]
        named_call, = [row for row in envelopes if row.get("calls_self_by_name")]
        assert named_call["content"] == call and not named_call.get("mentions")
    assert "onebot:group:567890123" in repo.pending_wake_review(at)["reviewed"]
    originals = [row for row in repo.history(sid, at) if row["message_role"] == "user"]
    assert len(originals) == 3 and all(row["created_at"] == at.isoformat() for row in originals)


def test_interruption_prompt_keeps_original_waker_across_channels_until_sleep(repo, now):
    from app.prompts.context import build_messages

    waking_person=repo.user("stranger")
    repo.save_user({**waking_person, "summary":"喜欢在晚上分享照片。"}, now, expected_etag=waking_person["etag"])
    repo.apply_interaction("sleep", now)
    woke_at=now+timedelta(hours=2)
    assert repo.receive_chat(woke_at,mentioned=True,group=True,actor_id="stranger")==(True,True)
    assert repo.mark_wake_review(woke_at.isoformat(),woke_at)
    reopened=Repository(repo.path)
    followup=woke_at+timedelta(minutes=8)
    assert reopened.receive_chat(followup,group=True,actor_id="mom")==(True,False)
    messages=build_messages(reopened,reopened.user("mom"),"wechat:group:987654321@chatroom","group",followup,[])
    assert "现在暂时醒着" in messages[0]["content"]
    data=json.loads(messages[1]["content"])["source_data"]
    assert data["sleep_interruption"]["waker_ref"]==waking_person["ref"]
    profile=next(person for person in data["people"] if person["ref"]==waking_person["ref"])
    assert profile["summary"]=="喜欢在晚上分享照片。"
    resumed=followup+timedelta(minutes=10)
    assert reopened.is_sleeping(resumed)
    asleep=build_messages(reopened,reopened.user("mom"),"wechat:group:987654321@chatroom","group",resumed,[])
    assert "sleep_interruption" not in json.loads(asleep[1]["content"])["source_data"]
    later=resumed+timedelta(minutes=15)
    assert reopened.receive_chat(later,mentioned=True,actor_id="dad")==(True,True)
    new_wake=build_messages(reopened,reopened.user("dad"),"onebot:private:234567890","private",later,[])
    assert json.loads(new_wake[1]["content"])["source_data"]["sleep_interruption"]["waker_ref"]==repo.user("dad")["ref"]


def test_interrupted_sleep_resumes_after_ten_quiet_minutes_with_time_remaining(repo, now):
    repo.apply_interaction("sleep", now)
    woke_at = now + timedelta(hours=2)
    assert repo.receive_chat(woke_at, mentioned=True, group=True) == (True, True)
    assert repo.get_state(woke_at)["emotion"] == {"pleasure": 60, "curiosity": 62}

    follow_up = woke_at + timedelta(minutes=8)
    assert repo.receive_chat(follow_up, mentioned=True, group=True) == (True, False)
    assert repo.get_state(follow_up)["emotion"] == {"pleasure": 60, "curiosity": 62}
    repo.record_chat_sent(follow_up + timedelta(minutes=1))
    resume_at = follow_up + timedelta(minutes=10)
    reopened = Repository(repo.path)
    assert not reopened.is_sleeping(resume_at - timedelta(seconds=1))
    assert reopened.is_sleeping(resume_at)
    resumed = reopened.get_state(resume_at)
    assert resumed["activity"] == {
        "kind": "sleep", "started_at": resume_at.isoformat(),
        "wake_at": (resume_at + timedelta(hours=6)).isoformat(),
        "sleep_interruptions": 1,
    }
    assert resumed["emotion"] == {"pleasure": 60, "curiosity": 61}

    second_wake = resume_at + timedelta(hours=1)
    assert reopened.receive_chat(second_wake, mentioned=True, group=True) == (True, True)
    assert reopened.get_state(second_wake)["emotion"] == {"pleasure": 50, "curiosity": 61}
    awake_at = second_wake + timedelta(minutes=10, hours=5)
    assert reopened.is_sleeping(awake_at - timedelta(seconds=1))
    # Catch up through resume and natural wake in one read after downtime.
    restarted = Repository(repo.path)
    assert restarted.get_state(awake_at)["emotion"] == {"pleasure": 60, "curiosity": 85.96}
    assert restarted.get_state(awake_at)["activity"]["kind"] == "idle"
    assert restarted.get_state(awake_at)["last_change"]["reason"] == "睡满八小时自然醒"


def test_natural_wake_reviews_each_group_once_with_its_own_messages(repo, now, monkeypatch):
    repo.apply_interaction("sleep", now)
    fake = FakeInference([
        {"tool_calls": [{"id": "reply", "function": {
            "name": "reply_message", "arguments": '{"text":"可以接着聊星星"}'}}]},
        {"tool_calls": [{"id": "silence", "function": {
            "name": "stay_silent", "arguments": '{"reason":"这个话题已经结束"}'}}]},
    ])
    channels = setup(repo, now, fake)
    current = now
    channels.now = channels.companion.now = lambda: current
    channels.connections["onebot"] = object()
    received = []

    async def joined(socket):
        return [{"group_id": 567890123}, {"group_id": 678901234}, {"group_id": 789012345}]

    async def send(socket, group, parts):
        for part in parts:
            received.append((group, part))
            yield part

    monkeypatch.setattr(channels, "joined_qq_groups", joined)
    monkeypatch.setattr(channels, "send_qq_channel", send)
    current = now + timedelta(hours=2)
    first = record(repo, current, "结束的拼图话题", session="onebot:group:678901234")
    second = record(repo, current + timedelta(minutes=1), "新消息在聊星星", session="onebot:group:567890123")
    record(repo, now - timedelta(hours=1), "睡前的群消息", session="onebot:group:789012345")

    async def run():
        nonlocal current
        await channels.wake_review_once()
        assert not fake.requests
        current = now + timedelta(hours=8)
        await channels.wake_review_once()
        await channels.wake_review_once()
        await channels.companion.close()

    asyncio.run(run())
    assert len(fake.requests) == 2
    assert received == [("567890123", "可以接着聊星星")]
    for request, row, excluded in zip(fake.requests, [second, first], [first, second]):
        assert "你刚睡醒" in request["messages"][0]["content"]
        assert {t["function"]["name"] for t in request["tools"]} >= {"reply_message", "stay_silent"}
        envelopes = [json.loads(message["content"]).get("server_envelope", {})
                     for message in request["messages"][1:]]
        assert any(item.get("message_id") == row["id"] and item.get("during_sleep") for item in envelopes)
        assert not any(item.get("message_id") == excluded["id"] for item in envelopes)
    reopened = Repository(repo.path)
    assert reopened.pending_wake_review(current) is None
    assert {r["details"]["trigger_kind"] for r in reopened.behavior_log()["items"]} == {"wake_review"}
