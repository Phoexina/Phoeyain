import asyncio
import json
import sqlite3
from datetime import timedelta

import pytest

from app.memory.daily_memory import daily_once, snapshot
from app.core.security import ConflictError
from conftest import FakeInference
from sample_data import GROUP, message


EMPTY = {'tool_calls':[{'function':{'name':'remember','arguments':'{"entries":[]}'}}]}
REFRESHED = {'tool_calls':[{'id':'summary-1','function':{'name':'summarize_conversation','arguments':json.dumps(
    {'previous_summary':'','quote':'频道近期进展和待办的更新摘要。','category':'temporary'})}}]}


def compact(repo, now, offset=0):
    rows=[message(repo, now-timedelta(minutes=11) if i<10 else now, offset+i) for i in range(60)]
    saved=repo.commit_compaction(repo.compaction_snapshot(GROUP,now),f'第{offset}批独立摘要。',now)
    return saved, rows


def test_summary_ranges_do_not_overlap_and_daily_does_not_repeat_originals(repo,now):
    first,_=compact(repo,now)
    message(repo,now,'别群',session='onebot:group:other')
    second,_=compact(repo,now+timedelta(minutes=11),60)
    assert first['source_end_sequence']<second['source_start_sequence']
    assert repo.summary_originals(first['id'])['total']==10
    assert repo.summary_originals(second['id'])['total']==60
    assert all(r['session_id']==GROUP for r in repo.summary_originals(second['id'])['items'])
    pending=snapshot(repo,now.replace(hour=22))
    rows=[r for r in pending['rows'] if r['session_id']==GROUP]
    assert len(rows)==52  # 2 folded chunks + 50 uncollapsed originals
    assert {r['id'] for r in rows if r['source']=='conversation_summary'}=={first['id'],second['id']}
    fake=FakeInference([EMPTY,REFRESHED])
    assert asyncio.run(daily_once(repo,fake,lambda:now.replace(hour=22)))
    refresh=json.loads(fake.requests[1]['messages'][1]['content'])
    assert not refresh['previous_summaries'] and len(refresh['new_compactions'])==2
    assert snapshot(repo,now.replace(hour=22)) is None
    with repo._connect() as db:
        assert db.execute('SELECT count(*) FROM short_term_records WHERE long_checkpoint IS NULL').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM conversation_summaries').fetchone()[0]==3
    refreshed,=repo.prompt_context(GROUP,now)['summaries']
    assert refreshed['id'] not in {first['id'],second['id']}
    assert repo.summary_originals(refreshed['id'])['total']==110
    assert len(repo.history(GROUP,now))==10
    assert repo.group_participation(GROUP, now, "bird") == {
        "self_messages": 0, "total_messages": 10, "speakers": 1,
        "channel_member_count": None, "self_share_percent": 0, "target_share_percent": None,
    }
    next_run=now+timedelta(minutes=22)
    third,_=compact(repo,next_run,120)
    assert [r['id'] for r in repo.prompt_context(GROUP,next_run)['summaries']]==[refreshed['id'],third['id']]
    assert repo.memory(first['id'])['deleted_at'] is None
    assert not any(r['source']=='conversation_summary' for r in repo.recall('独立摘要',repo.user('mom'),GROUP,'group',now))


def test_participation_excludes_archived_messages_outside_the_active_tail(repo, now):
    for index in range(3):
        repo.save_memory({"content": f"以前的回复 {index}", "kind": "short", "category": "conversation",
            "session_id": GROUP, "subject_id": "bird", "message_role": "assistant", "source": "conversation",
            "visibility": "session"}, now - timedelta(days=5))
    with repo._connect() as db:
        db.execute("UPDATE short_term_records SET long_checkpoint=? WHERE session_id=?", (now.isoformat(), GROUP))
    for index in range(8):
        message(repo, now, index)
    repo.save_memory({"content": "未发送", "kind": "short", "category": "conversation",
        "session_id": GROUP, "subject_id": "bird", "message_role": "assistant", "source": "conversation_silent",
        "visibility": "session"}, now)

    assert len(repo.history(GROUP, now)) == 10
    stats = repo.group_participation(GROUP, now, "bird")
    assert (stats["self_messages"], stats["total_messages"], stats["self_share_percent"]) == (1, 9, 11.11)


def test_source_edit_invalidates_fold_and_daily_rejects_stale_input(repo,now):
    summary,rows=compact(repo,now)
    old=rows[0]
    class EditingInference(FakeInference):
        async def complete(self,*args,**kwargs):
            if kwargs.get('purpose')=='daily_memory' and args[1][0]['function']['name']=='remember':
                repo.save_memory({'id':old['id'],'content':'人工更正原文'},now,expected_version=old['version'])
                return EMPTY
            return REFRESHED
    with pytest.raises(ConflictError):
        asyncio.run(daily_once(repo,EditingInference(),lambda:now.replace(hour=22)))
    assert repo.memory(summary['id'])['deleted_at']
    assert len(repo.history(GROUP,now))==60
    assert all(repo.memory(r['id'])['long_checkpoint'] is None for r in rows)


def test_daily_writes_and_marks_rollback_together(repo,now,monkeypatch):
    from sample_data import response,record
    original=record(repo,now)
    def fail_after_mark(db,rows,at):
        db.execute('UPDATE short_term_records SET long_checkpoint=?',(at.isoformat(),))
        raise RuntimeError('simulate commit failure')
    monkeypatch.setattr(repo,'mark_daily_sources',fail_after_mark)
    with pytest.raises(RuntimeError):
        asyncio.run(daily_once(repo,FakeInference([response(original['id'])]),lambda:now.replace(hour=22)))
    assert repo.memory(original['id'])['long_checkpoint'] is None
    with repo._connect() as db:
        assert db.execute("SELECT count(*) FROM memories WHERE source='daily_memory'").fetchone()[0]==0


def test_next_night_uses_previous_summary_as_context_and_updates_range(repo,now):
    _,first=compact(repo,now)
    end=now.replace(hour=22)
    assert asyncio.run(daily_once(repo,FakeInference([EMPTY,REFRESHED]),lambda:end))
    previous=repo.conversation_summary(GROUP,end)
    tomorrow=end+timedelta(days=1)
    after_cutoff=message(repo,tomorrow,'次日消息')
    newer=[message(repo,tomorrow-timedelta(hours=1),100+i) for i in range(12)]
    fake=FakeInference([EMPTY,REFRESHED])
    assert asyncio.run(daily_once(repo,fake,lambda:tomorrow))
    extraction, refresh=[json.loads(request['messages'][1]['content']) for request in fake.requests]
    assert {record['id'] for record in extraction['records']}=={row['id'] for row in newer}
    assert extraction['current_summaries'][0]['content']==previous['content']
    assert refresh['previous_summaries']==[previous['content']] and not refresh['new_compactions']
    assert len(refresh['older_messages'])==12 and len(refresh['recent_messages'])==10
    latest,=repo.conversation_summaries(GROUP,tomorrow)
    assert latest['id']!=previous['id'] and latest['source_start_id']==first[0]['id']
    assert latest['source_end_id']==newer[1]['id']
    assert not repo.memory(after_cutoff['id'])['long_checkpoint']
    assert after_cutoff['id'] not in {row['id'] for row in repo.summary_originals(latest['id'])['items']}


def test_daily_keeps_ten_recent_context_records_per_session(repo, now):
    from app.prompts.context import build_messages

    end = now.replace(hour=22)
    private = 'qqofficial:private:owner'
    group_rows = [message(repo, now, i) for i in range(14)]
    silent = repo.save_memory({'kind':'short','category':'conversation','content':'本轮决定沉默。',
        'subject_id':'bird','session_id':GROUP,'message_role':'assistant',
        'source':'conversation_silent','visibility':'session'}, now)
    group_rows.append(silent)
    private_rows = [message(repo, now, i, session=private) for i in range(14)]
    incoming = [message(repo, end, 100+i) for i in range(3)]
    fake=FakeInference([EMPTY,REFRESHED])
    assert asyncio.run(daily_once(repo, fake, lambda: end))
    assert len(fake.requests)==3
    assert all(len(json.loads(r['messages'][1]['content'])['recent_messages']) in {9,10} for r in fake.requests[1:])
    assert repo.prompt_context(GROUP, end)['summary']['content']=='频道近期进展和待办的更新摘要。'
    assert [r['id'] for r in repo.history(private, end)] == [r['id'] for r in private_rows[-10:]]
    assert [r['id'] for r in repo.prompt_context(GROUP, end)['history']] == [
        r['id'] for r in (group_rows + incoming)[-10:]]
    assert repo.memory(group_rows[0]['id'])['deleted_at'] is None
    assert repo.memory(group_rows[0]['id'])['long_checkpoint']
    assert all(repo.memory(r['id'])['long_checkpoint'] is None for r in incoming)
    sessions = {r['session_id']:r for r in repo.context_sessions(end)}
    assert sessions[GROUP]['history_count'] == 10 and sessions[GROUP]['new_other_messages'] == 3

    incoming.extend(message(repo, end, 103+i) for i in range(9))
    assert [r['id'] for r in repo.history(GROUP, end)] == [r['id'] for r in incoming]
    prompt = build_messages(repo, repo.user('stranger'), GROUP, 'group', end, [])
    assert [json.loads(m['content'])['server_envelope']['message_id'] for m in prompt[2:]] == [
        r['id'] for r in incoming]


def test_daily_summary_retries_excess_length_and_dated_old_summary(repo, now):
    from app.memory.conversation_memory import generate_summary

    def output(old, new):
        return {'tool_calls':[{'id':'summary','function':{'name':'summarize_conversation',
            'arguments':json.dumps({'previous_summary':old,'quote':new,'category':'temporary'})}}]}

    old='旧'*49+'。'
    new='新'*199+'。'
    fake=FakeInference([output(old,new+'超'), output('11月12日定下安排。',new), output(old,new)])
    result=asyncio.run(generate_summary(repo,fake,lambda:now,[],daily={'previous':[],'tail':[]}))
    assert result==old+new and len(result)==250
    assert '超过250字' in fake.requests[1]['messages'][-1]['content']
    assert '一句不含日期' in fake.requests[2]['messages'][-1]['content']


def test_summary_range_validation_and_deletion_unfolds_originals(repo,now):
    summary,_=compact(repo,now)
    other=message(repo,now,100,session='onebot:group:other')
    with pytest.raises(sqlite3.IntegrityError),repo._connect() as db:
        db.execute('UPDATE conversation_summaries SET source_end_id=? WHERE id=?',(other['id'],summary['id']))
    repo.delete_memory(summary['id'],1,now)
    assert len(repo.history(GROUP,now))==60
    assert repo.context_sessions(now)[-1]['new_other_messages']==10
