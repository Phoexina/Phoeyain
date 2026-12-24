import json
from datetime import datetime
from pathlib import Path
import sys
import tomllib
from types import SimpleNamespace

import pytest

from bridge.connection_settings import load_settings,write_settings
from bridge import runtime


def test_first_use_config_creates_valid_gateway_without_optional_clients(tmp_path):
    value=load_settings(tmp_path)
    assert not value['qq_enabled'] and not value['wechat_enabled'] and value['server_token']==''
    value.update(server_url='https://example.test',server_token='isolated-secret')
    write_settings(tmp_path,value)
    config=tomllib.loads((tmp_path/'desktop.local.toml').read_text(encoding='utf-8'))
    assert config['server']=={'url':'wss://example.test','token':'isolated-secret'}
    assert not config['qq']['enabled'] and not config['wechat_native']['enabled']
    assert not (tmp_path/'wechat.local.json').exists()


@pytest.mark.parametrize("platform, account, channel", [
    ("qq", "123456789", "987654321"),
    ("wechat", "wxid_bird", "123456789@chatroom"),
])
def test_channel_save_checks_account_and_reuses_history_request(tmp_path, platform, account, channel):
    from bridge.connection_settings import save_channel_rows
    from bridge.portable_config import bind, update

    bind(tmp_path, tmp_path / "PhoeyainCli.json")
    settings = load_settings(tmp_path)
    settings[platform + "_id"] = account
    update(tmp_path, settings=settings)
    rows = [{"kind": "group", "id": channel, "name": "Example"}]
    before = load_settings(tmp_path)
    with pytest.raises(ValueError, match="账号"):
        save_channel_rows(tmp_path, platform, "other", rows)
    assert load_settings(tmp_path) == before

    saved = save_channel_rows(tmp_path, platform, account, rows)
    requests = saved["channel_history_requests"]
    assert set(requests) == {f"{platform}:{account}:group:{channel}"}
    assert save_channel_rows(tmp_path, platform, account, rows)["channel_history_requests"] == requests


def test_imported_channels_get_history_requests_once_per_new_runtime(tmp_path):
    from bridge.channel_history import SHANGHAI
    from bridge.portable_config import bind, update

    config=tmp_path/'delivery'/'PhoeyainCli.json'
    root=tmp_path/'new-machine-cache'
    bind(root,config)
    settings=load_settings(root)
    settings.update(server_token='test',qq_id='123456789',qq_channels=['987654321'],
        qq_contacts=['765432109'],wechat_id='wxid_bird',wechat_groups='123456789@chatroom',
        wechat_contacts=['wxid_friend'],channel_history_requests={
            'qq:123456789:group:987654321':{'id':'a'*32,'since':1}})
    update(root,settings=settings)
    earliest=int(datetime.now(SHANGHAI).timestamp())-86400
    applied=write_settings(root,load_settings(root))
    requests=applied['channel_history_requests']
    assert set(requests)=={
        'qq:123456789:group:987654321','qq:123456789:private:765432109',
        'wechat:wxid_bird:group:123456789@chatroom','wechat:wxid_bird:private:wxid_friend',
    }
    assert all(ticket['id']!='a'*32 for ticket in requests.values())
    assert len({ticket['id'] for ticket in requests.values()})==4
    assert all(earliest <= ticket['since'] <= int(datetime.now(SHANGHAI).timestamp())-86400
               for ticket in requests.values())
    assert write_settings(root,load_settings(root))['channel_history_requests']==requests


def test_snow_parent_directory_is_resolved_and_credentials_stay_local(tmp_path):
    snow=tmp_path/'雪花目录/runtime';snow.mkdir(parents=True)
    for name in ('node.exe','index.mjs'):(snow/name).write_bytes(b'fake')
    data=tmp_path/'settings';value=load_settings(data)
    value.update(server_token='server-test',qq_enabled=True,qq_id='123456789',qq_token='qq-test',
        snow_directory=str(snow.parent),snow_password='local-only-password')
    write_settings(data,value)
    config=tomllib.loads((data/'desktop.local.toml').read_text(encoding='utf-8'))
    assert Path(config['qq']['snowluma']['directory'])==snow
    assert json.loads((data/'PhoeyainCli.json').read_text(encoding='utf-8'))['settings']['snow_password']=='local-only-password'
    assert not (data/'snow-access.private.json').exists()
    assert Path(config['qq']['snowluma']['settings_file'])==data/'PhoeyainCli.json'
    assert 'local-only-password' not in (data/'desktop.local.toml').read_text(encoding='utf-8')


def test_invalid_settings_do_not_create_partial_config(tmp_path):
    value=load_settings(tmp_path);value.update(server_token='test',qq_enabled=True,qq_id='bad')
    with pytest.raises(ValueError):write_settings(tmp_path,value)
    assert not (tmp_path/'desktop.local.toml').exists()
    assert not (tmp_path/'data/gateway-configuration.json').exists()


def test_frozen_components_relaunch_exe_and_cache_independent_worker(tmp_path,monkeypatch):
    executable=tmp_path/'portable.exe';executable.write_bytes(b'fake portable binary')
    monkeypatch.setattr(sys,'frozen',True,raising=False);monkeypatch.setattr(sys,'executable',str(executable))
    calls=[];monkeypatch.setattr(runtime.subprocess,'Popen',lambda args,**kw:calls.append((args,kw)) or SimpleNamespace())
    runtime.start_component('bridge.tray_worker',['--config','test.toml'],independent=True,runtime_root=tmp_path)
    command,kwargs=calls[0]
    assert Path(command[0]).is_relative_to(tmp_path/'data/runtime-cache')
    assert Path(command[0]).read_bytes()==executable.read_bytes()
    assert command[1:]==['--component','bridge.tray_worker','--config','test.toml']
    assert kwargs['env']['PYINSTALLER_RESET_ENVIRONMENT']=='1'
    with pytest.raises(ValueError):runtime.component_command('arbitrary.module',[])


def test_frozen_default_data_is_outside_extraction_directory(tmp_path,monkeypatch):
    monkeypatch.setattr(sys,'frozen',True,raising=False);monkeypatch.setattr(sys,'executable',str(tmp_path/'PhoeyainCli.exe'))
    monkeypatch.setenv('LOCALAPPDATA',str(tmp_path/'local'))
    assert runtime.default_runtime_root().is_relative_to(tmp_path/'local/PhoeyainCli/state')
    assert not (tmp_path/'PhoeyainCli-data').exists()


def test_first_use_settings_validate_empty_save_and_redact_all_secret_controls(tmp_path,monkeypatch):
    from PySide6.QtWidgets import QApplication
    from ui.setup_dialog import ConnectionDialog
    from ui.window import Window
    app=QApplication.instance() or QApplication(['test','-platform','offscreen'])
    monkeypatch.setattr(Window,'start_local',lambda *args,**kwargs:False)
    ui=Window(tmp_path,SimpleNamespace(activated=lambda:False),attach_only=True)
    dialog=ConnectionDialog(tmp_path,ui)
    try:
        dialog.fields['server_token'].setText('do-not-leak-server-token')
        assert 'qq_token' not in dialog.fields
        dialog.fields['snow_password'].setText('do-not-leak-snow-password')
        state=json.dumps(ui.widget_state(dialog))
        assert 'do-not-leak' not in state
        assert 'setup.snow_directory' in state
        dialog.fields['server_token'].clear();dialog.save()
        assert not dialog.did_save and '访问令牌' in dialog.error.text()
        assert not (tmp_path/'desktop.local.toml').exists()
    finally:
        dialog.reject();ui.timer.stop();ui.debug.server.close();ui.tray.hide();ui.quitting=True;ui.close();ui.deleteLater();app.processEvents()
