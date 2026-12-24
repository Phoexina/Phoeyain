import json
import pytest
from desktop_gateway.wechat_accounts import discover,selected,save_selection


def config(tmp_path):
    root=tmp_path/'profiles';root.mkdir()
    for name in ['wxid_bot_abcd','wxid_other_1234']:(root/name/'db_storage').mkdir(parents=True)
    return {'db_root':str(root),'account':'wxid_bot_abcd','bot_id':'wxid_bot','exe_path':'Weixin.exe'}


def test_discovery_is_read_only_and_never_claims_folders_prove_identity(tmp_path):
    c=config(tmp_path);rows=discover(c,[42])
    assert {r['bot_id'] for r in rows}=={'wxid_bot','wxid_other'}
    assert all(r['verified'] is False for r in rows)
    assert not (tmp_path/'data').exists()


def test_selection_is_pending_and_scoped_to_original_data_root(tmp_path):
    c=config(tmp_path);path=tmp_path/'wechat.local.json';path.write_text(json.dumps(c))
    rows=discover(c,[42]);save_selection(path,c,rows,'wxid_other_1234',42)
    restored=selected(path)
    assert restored['account']=='wxid_other_1234' and restored['process_id']==42 and restored['bot_id']=='wxid_other'
    assert json.loads(path.read_text())==c  # Original config is never overwritten.
    with pytest.raises(ValueError):save_selection(path,c,rows,'not-a-profile',42)
    selection=tmp_path/'data/wechat-account.json'
    selection.write_text(json.dumps({'account':'../outside','bot_id':'wxid_other','pid':42}))
    with pytest.raises(ValueError):selected(path)


def test_non_logged_in_profile_cannot_be_saved(tmp_path):
    c=config(tmp_path);path=tmp_path/'wechat.local.json';path.write_text(json.dumps(c))
    with pytest.raises(ValueError,match='登录'):save_selection(path,c,discover(c,[]),'wxid_bot_abcd',None)
