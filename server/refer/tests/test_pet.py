from datetime import datetime,timedelta,timezone
from app.bot.pet import chat_sent,default_state,express,interact,is_chat_contact,restore_social,settle
import pytest
NOW=datetime(2026,11,5,tzinfo=timezone.utc)

def test_curiosity_recovery_cost_and_sleep_gap():
    from app.bot.pet import begin_sleep, finish_sleep
    state = default_state(NOW)
    state['emotion']['curiosity'] = 20
    assert settle(state,NOW+timedelta(minutes=59))['emotion']['curiosity'] == 20
    state = settle(state,NOW+timedelta(hours=1))
    assert state['emotion']['curiosity'] == 30
    state = chat_sent(state,NOW+timedelta(hours=1),initiative=True)
    assert state['emotion']['curiosity'] == 20
    state = chat_sent(state,NOW+timedelta(hours=1,minutes=30))
    assert state['emotion']['curiosity'] == 19
    assert settle(state,NOW+timedelta(hours=2))['emotion']['curiosity'] == 19
    state = begin_sleep(state,NOW+timedelta(hours=2))
    assert settle(state,NOW+timedelta(hours=3))['emotion']['curiosity'] == 19
    early = finish_sleep(state,NOW+timedelta(hours=3),natural=False)
    assert early['emotion']['curiosity'] == 19
    assert early['emotion']['pleasure'] == 60
    state = begin_sleep(early,NOW+timedelta(hours=3))
    assert settle(state,NOW+timedelta(hours=10))['emotion']['curiosity'] == pytest.approx(83.8)

@pytest.mark.parametrize('pleasure,probability', [(0,0.4),(25,0.25),(50,0.2),(75,0.25),(100,0.4)])
def test_initiative_mood_is_symmetric_and_curiosity_scales_it(pleasure,probability):
    from app.bot.pet import initiative_chance
    state = default_state(NOW)
    state['emotion'].update(pleasure=pleasure,curiosity=100)
    assert initiative_chance(state,NOW+timedelta(hours=1)) == pytest.approx(probability)
    state['emotion']['curiosity']=50
    assert initiative_chance(state,NOW+timedelta(hours=1)) == pytest.approx(probability/2)
    state['emotion']['curiosity']=0
    assert initiative_chance(state,NOW+timedelta(hours=1)) == 0
def test_awake_day_charges_each_timer_and_caps_long_absence():
    state = default_state(NOW)
    for hour, expected in ((3, 70), (4, 65), (6, 55), (8, 50), (12, 35), (16, 30), (48, 30)):
        at = NOW + timedelta(hours=hour)
        state = settle(state, at)
        assert state["emotion"]["pleasure"] == expected
        assert settle(state, at)["emotion"] == state["emotion"]
    assert state["social"]["group"]["steps"] == 2
    assert state["social"]["admin"]["steps"] == 4
    history = state["mood_history"]
    assert len(history) == 6 and all(row["direction"] == "变差" for row in history)
    assert history[0] == {"time": (NOW + timedelta(hours=4)).isoformat(), "direction": "变差",
                          "reason": "满四小时没有和管理员互动"}
    assert settle(default_state(NOW), NOW + timedelta(hours=48))["mood_history"] == history


def test_mood_history_keeps_ten_actual_changes():
    state = default_state(NOW)
    for index in range(12):
        emotion = "happy" if index % 2 == 0 else "unhappy"
        state = express(state, emotion, NOW + timedelta(minutes=index))
    assert len(state["mood_history"]) == 10
    assert state["mood_history"][0]["time"] == (NOW + timedelta(minutes=2)).isoformat()
    assert express(state, "happy", NOW + timedelta(minutes=12), affinity=0)["mood_history"] == state["mood_history"]


def test_contact_restarts_timer_but_keeps_awake_day_quota():
    at = NOW + timedelta(hours=6)
    state = settle(default_state(NOW), at)
    assert restore_social(state, "group", at) == 10
    assert state["emotion"]["pleasure"] == 65
    at += timedelta(hours=6)
    state = settle(state, at)
    assert restore_social(state, "group", at) == 10
    state = settle(state, at + timedelta(hours=6))
    assert state["social"]["group"]["steps"] == 2
    assert state["social"]["group"]["loss"] == 0
    state = chat_sent(state, at + timedelta(hours=6), admin_contact=True)
    assert state["emotion"]["pleasure"] == 70
    assert state["social"]["admin"]["steps"] == 4


def test_contact_restores_only_the_matching_loss():
    at = NOW + timedelta(hours=6)
    state = express(settle(default_state(NOW), at), "unhappy", at)
    assert restore_social(state, "group", at) == 10
    assert state["emotion"]["pleasure"] == 55
    assert state["mood_history"][-1]["reason"] == "群里重新有消息，补回愉悦度"
    assert state["social"]["admin"]["loss"] == 5
    state = chat_sent(state, at, admin_contact=True)
    assert state["emotion"]["pleasure"] == 60
    assert chat_sent(state, at, admin_contact=True)["emotion"]["pleasure"] == 60


@pytest.mark.parametrize("old_social", [{"contact_loss": 8, "admin_loss": 0}, {"contact_steps": 1}])
def test_old_social_state_keeps_recorded_losses_without_backdating_new_timers(old_social):
    at = NOW + timedelta(hours=12)
    state = default_state(NOW)
    state["emotion"]["pleasure"] = 62
    state["social"] = old_social
    migrated = settle(state, at)
    assert migrated["emotion"]["pleasure"] == 62
    assert migrated["social"]["group"]["steps"] == 0
    assert restore_social(migrated, "group", at) == 8
    assert migrated["emotion"]["pleasure"] == 70

@pytest.mark.parametrize('text,meta,expected',[
 ('买了胡萝卜',{},False),
 ('今天小小啾也在吗',{},True),
 ('欢迎小小啾回来！',{},True),
 ('欢迎回来呀',{'direct':True},True),
 ('欢迎回来呀',{},False),
 ('这张图怎么样',{'direct':True},True),
 ('[@提及]',{'mentioned':True},True),
 ('[@提及]',{},False),
])
def test_classifies_contact_without_treating_general_traffic_as_contact(text,meta,expected):
 assert is_chat_contact(text,['Phoeyain','小小啾','萝卜'],**meta) is expected
def test_migration_preserves_two_values():
 s=default_state(NOW);s.pop('schema_version');s.pop('social');s['body']={'energy':0};s['emotion'].update(arousal=5,dominance=3)
 r=settle(s,NOW)
 assert set(r['emotion'])=={'pleasure','curiosity'} and 'body' not in r
 assert r['emotion']['pleasure']==70
 assert settle(r,NOW)['last_change']==r['last_change']
def test_interactions_and_behavior():
 s=default_state(NOW);r,_=interact(s,'share',NOW)
 assert r['emotion']==s['emotion'] and not r['behavior']['initiate_topic']
 s['emotion'].update(pleasure=20,curiosity=10);r=settle(s,NOW)
 assert r['emotion_label']=='很难过' and not r['behavior']['initiate_topic']
 assert '回顾' in r['behavior']['reflection']
 with pytest.raises(ValueError):interact(s,'feed',NOW)
def test_sleep_is_activity_not_attribute():
 s,_=interact(default_state(NOW),'sleep',NOW)
 assert s['activity']['kind']=='sleep'
 with pytest.raises(ValueError,match='明确的 @'):interact(s,'wake',NOW)
 r=settle(s,NOW+timedelta(hours=8))
 assert r['activity']['kind']=='idle' and set(r['emotion'])=={'pleasure','curiosity'}
