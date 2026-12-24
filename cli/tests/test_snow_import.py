import json
import pytest
from phoeyain_cli.snow_config import management,onebot
from phoeyain_cli.connection_settings import load_settings,write_settings
from phoeyain_cli.portable_config import bind

def installation(tmp_path,ids):
    directory=tmp_path/'Snow/runtime';config=directory/'config';config.mkdir(parents=True)
    for name in ('node.exe','index.mjs'):(directory/name).write_bytes(b'fake')
    (config/'runtime.json').write_text(json.dumps({'webuiPort':5199,'webuiHost':'127.0.0.1'}))
    for account in ids:
        (config/('onebot_'+account+'.json')).write_text(json.dumps({'networks':{'wsServers':[{'port':3101,'accessToken':'test-token'}]}}))
    return directory,config

def test_directory_discovery_selects_unique_account_and_supports_parent(tmp_path):
    from phoeyain_cli.snow_config import discover
    directory,config=installation(tmp_path,['123456789'])
    (config/'local-access.private.json').write_text(json.dumps({'password':'local-secret'}))
    before={p.name:p.read_bytes() for p in config.iterdir()}
    value=discover(directory.parent)
    assert value['selected']=='123456789' and not value['warnings']
    assert value['snow_api']=='http://127.0.0.1:5199'
    assert 'snow_credentials' not in value and 'snow_password' not in value
    assert before=={p.name:p.read_bytes() for p in config.iterdir()}

def test_directory_discovery_requires_choice_for_multiple_accounts_and_never_recovers_hash(tmp_path):
    from phoeyain_cli.snow_config import discover
    directory,config=installation(tmp_path,['123456789','987654321'])
    (config/'webui.json').write_text(json.dumps({'passwordHash':'not-a-password'}))
    value=discover(directory)
    assert value['selected']=='' and 'snow_credentials' not in value
    assert len(value['accounts'])==2
    assert discover(directory,'987654321')['selected']=='987654321'

def test_directory_picker_populates_paths_and_account_without_saving_or_connecting(tmp_path):
    from PySide6.QtWidgets import QApplication
    from phoeyain_cli.setup_dialog import SettingsEditor
    app=QApplication.instance() or QApplication(['test','-platform','offscreen'])
    directory,config=installation(tmp_path,['123456789','987654321'])
    editor=SettingsEditor(tmp_path/'state')
    try:
        editor.fields['snow_directory'].setText(str(directory.parent));editor.fields['snow_directory'].editingFinished.emit()
        assert editor.snow_accounts.currentIndex()==-1 and editor.fields['qq_config'].text()==''
        editor.snow_accounts.setCurrentIndex(1)
        assert editor.fields['qq_id'].text()=='987654321'
        assert editor.fields['qq_url'].text()=='ws://127.0.0.1:3101'
        assert editor.fields['qq_config'].text()==str(config/'onebot_987654321.json')
        assert not (tmp_path/'state/desktop.local.toml').exists()
    finally:editor.deleteLater();app.processEvents()

def test_directory_discovery_preserves_explicit_saved_credential_override(tmp_path):
    from PySide6.QtWidgets import QApplication
    from phoeyain_cli.setup_dialog import SettingsEditor
    app=QApplication.instance() or QApplication(['test','-platform','offscreen'])
    directory,config=installation(tmp_path,['123456789'])
    credential=config/'custom-access.json';credential.write_text(json.dumps({'password':'test-password','url':'http://127.0.0.1:5299'}))
    root=tmp_path/'state';values=load_settings(root)
    values.update(server_token='server-test',qq_enabled=True,qq_id='123456789',qq_config=str(config/'onebot_123456789.json'),snow_credentials=str(credential))
    write_settings(root,values)
    editor=SettingsEditor(root)
    try:
        assert 'snow_credentials' not in editor.fields
        assert editor.fields['snow_password'].text()=='test-password'
        assert editor.fields['snow_api'].text()=='http://127.0.0.1:5199'
        assert not editor.snow_password_row.isHidden()
    finally:editor.deleteLater();app.processEvents()

def test_compact_qq_has_one_account_selector_and_home_switch_controls_draft(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtWidgets import QApplication,QComboBox
    from phoeyain_cli.ui import Window
    app=QApplication.instance() or QApplication(['test','-platform','offscreen'])
    monkeypatch.setattr(Window,'start_local',lambda *args,**kwargs:False)
    directory,config=installation(tmp_path,['123456789','987654321'])
    ui=Window(tmp_path/'state',SimpleNamespace(activated=lambda:False),attach_only=True)
    try:
        ui.enabled['qq'].setChecked(True)
        assert ui.settings_editor.fields['qq_enabled'].isChecked()
        ui.show();ui.show_page('connections');app.processEvents()
        editor=ui.settings_editor
        assert ui.pickers['qq'].isVisible()
        editor.fields['snow_directory'].setText(str(directory));editor.fields['snow_directory'].editingFinished.emit()
        assert ui.pickers['qq'].currentIndex()==-1
        ui.pickers['qq'].setCurrentIndex(1)
        ui.pickers['qq'].activated.emit(1)
        assert editor.fields['qq_config'].text()==str(config/'onebot_987654321.json')
        assert editor.fields['qq_id'].text()=='987654321'
        ui.show_page('qq');app.processEvents()
        visible=[w for w in ui.pages.currentWidget().findChildren(QComboBox) if w.isVisible()]
        assert visible==[editor.qq_channels.matches]
        assert not editor.qq_channels.add.isEnabled()
        assert not editor.fields['qq_enabled'].isVisible()
    finally:
        ui.timer.stop();ui.debug.server.close();ui.tray.hide();ui.quitting=True;ui.close();ui.deleteLater();app.processEvents()

def test_imports_local_addresses_and_token_without_modifying_snow(tmp_path):
    config=tmp_path/'snow/config';config.mkdir(parents=True)
    for name in ('node.exe','index.mjs'):(config.parent/name).write_bytes(b'fake')
    credentials=config/'access.json';credentials.write_text(json.dumps({'password':'test-secret','url':'http://127.0.0.1:5199'}))
    path=config/'onebot_123456789.json';path.write_text(json.dumps({'networks':{'wsServers':[{'host':'0.0.0.0','port':3101,'path':'/onebot','accessToken':'onebot-test'}]}}))
    original=path.read_bytes()
    info=onebot(path)
    assert info['qq_url']=='ws://127.0.0.1:3101/onebot' and info['qq_token']=='onebot-test'
    assert info['qq_id']=='123456789' and info['snow_directory']==str(config.parent)
    root=tmp_path/'state';settings=load_settings(root)
    settings.update(server_token='server-test',qq_enabled=True,qq_config=str(path),snow_password='test-secret',snow_api='http://127.0.0.1:5199')
    write_settings(root,settings)
    loaded=load_settings(root)
    assert loaded['qq_url']==info['qq_url'] and loaded['snow_api']==management(credentials)['snow_api']
    assert path.read_bytes()==original

def test_rejects_password_hash_remote_endpoint_and_ambiguous_interfaces(tmp_path):
    path=tmp_path/'config.json'
    path.write_text(json.dumps({'passwordHash':'hash'}))
    with pytest.raises(ValueError,match='密码哈希'):management(path)
    path.write_text(json.dumps({'password':'test','url':'http://example.com:5099'}))
    with pytest.raises(ValueError,match='本机'):management(path)
    path.write_text(json.dumps({'networks':{'wsServers':[{'port':3001,'accessToken':'a'},{'port':3002,'accessToken':'b'}]}}))
    with pytest.raises(ValueError,match='多个'):onebot(path)

def test_one_portable_json_survives_a_new_operational_cache(tmp_path):
    path=tmp_path/'delivery/PhoeyainCli.json';root=tmp_path/'cache-one'
    bind(root,path)
    settings=load_settings(root);settings.update(server_token='local-test',server_url='ws://127.0.0.1:19876')
    write_settings(root,settings)
    # A copied EXE + its JSON can regenerate internal transport configuration.
    second=tmp_path/'cache-two';value=bind(second,path)
    write_settings(second,value['settings'])
    assert load_settings(second)['server_token']=='local-test'
    assert [p.name for p in path.parent.iterdir()]==['PhoeyainCli.json']
