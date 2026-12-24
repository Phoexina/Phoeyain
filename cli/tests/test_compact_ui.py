"""Layout and navigation with an offscreen Qt window; no desktop client access."""
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QIcon
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication,QPlainTextEdit,QScrollArea,QPushButton,QWidget

from phoeyain_cli.ui import APP_ROOT,Window
from phoeyain_cli.memory_pressure import MemorySample


@pytest.fixture(scope='module')
def qtapp():
    app=QApplication.instance() or QApplication(['test','-platform','offscreen'])
    app.setQuitOnLastWindowClosed(False)
    from phoeyain_cli.ui import apply_theme
    apply_theme(app)
    return app


@pytest.fixture
def window(qtapp,tmp_path,monkeypatch):
    data=tmp_path/'data';data.mkdir()
    state={'instance':'test','root':str(tmp_path),'updated_at':time.time(),'pid':os.getpid(),
           'capabilities':['configuration.apply','configuration.section','channel.filter.v1'],
           'components':{key:{'phase':'online','error':''} for key in ('server','snow','qq','wechat')},
           'preferences':{'retry_seconds':30,'enabled':dict.fromkeys(('server','snow','qq','wechat'),True),
                          'available':dict.fromkeys(('server','snow','qq','wechat'),True)},
           'selected_qq':'123456789','selected_qq_pid':10,
           'qq_accounts':[{'uin':'123456789','nickname':'Phoeyain','pid':10,'status':'online'},
                          {'uin':'987654321','nickname':'另一账号','pid':20,'status':'available'}]}
    (data/'gateway-status.json').write_text(json.dumps(state),encoding='utf-8')
    local=data/'phoeyaincli-ui';local.mkdir()
    (local/'security-health.json').write_text(json.dumps({'native_attach_blocked':True,'message':'Test detection: preserve live connection.'}))
    (local/'wechat-profiles.json').write_text(json.dumps({'selected':'wxid_test_abcd','selected_pid':30,
        'configured_account':'wxid_test_abcd','items':[{'account':'wxid_test_abcd','bot_id':'wxid_test','pid':30,'label':'wxid_test · PID 30'}]}))
    monkeypatch.setattr(Window,'start_local',lambda *args,**kwargs:False)
    monkeypatch.setattr('phoeyain_cli.ui.system_memory',lambda:None)
    from phoeyain_cli.portable_config import bind,update
    portable=bind(tmp_path,tmp_path/'PhoeyainCli.json')
    update(tmp_path,settings={**portable['settings'],'server_token':'test-server-token','qq_id':'123456789',
                            'wechat_account':'wxid_test_abcd','wechat_id':'wxid_test'})
    instance=SimpleNamespace(activated=lambda:False)
    ui=Window(tmp_path,instance,attach_only=True);ui.show();qtapp.processEvents()
    yield ui,state
    for dialog in list(ui.detail_windows):dialog.reject()
    ui.timer.stop();ui.debug.server.close();ui.tray.hide();ui.quitting=True;ui.close();ui.deleteLater();qtapp.processEvents()


def test_compact_default_has_expanded_qq_without_extra_actions_or_scrolling(window,qtapp):
    ui,_=window
    assert ui.width()<=640 and ui.height()<=480
    assert ui.findChild(QWidget,'security.bar') is None
    assert ui.findChild(QWidget,'app.more') is None
    assert ui.findChild(QWidget,'overall.status') is None
    assert ui.findChild(QWidget,'footer') is None
    scroll=ui.findChild(QScrollArea,'connections.scroll')
    assert scroll is not None and not scroll.verticalScrollBar().isVisible()
    for row in ui.rows.values():
        assert row.isVisible()
        assert row.mapTo(ui,QPoint()).y()+row.height()<ui.retry.mapTo(ui,QPoint()).y()
    assert ui.rows['server'].mapTo(ui,QPoint()).y()<ui.rows['qq'].mapTo(ui,QPoint()).y()<ui.rows['snow'].mapTo(ui,QPoint()).y()<ui.rows['wechat'].mapTo(ui,QPoint()).y()
    for key in ('qq','wechat'):
        picker=ui.pickers[key]
        assert picker.isVisible() and ui.rows[key].isAncestorOf(picker)
        assert ui.rows[key].isAncestorOf(ui.account_refresh[key])
        assert picker.mapTo(ui,QPoint()).x()+picker.width()<ui.phases[key].mapTo(ui,QPoint()).x()
    assert ui.server_test_button in ui.rows['server'].findChildren(QPushButton)
    assert set(ui.enabled)=={'qq','wechat'}
    assert ui.snow_restart.isVisible() and ui.startup.isVisible()
    for name in ('refresh.svg','chevron-down.svg'):
        assert not QIcon(str(APP_ROOT/'phoeyain_cli/assets'/name)).pixmap(16,16).isNull()
    assert [ui.tabs.tabText(i) for i in range(ui.tabs.count())]==['连接','QQ','微信']
    assert ui.pages.count()==3
    assert ui.server_address.isVisible() and ui.server_test_button.isVisible() and ui.server_apply.isVisible()
    assert ui.snow_apply.isVisible() and ui.findChild(QPushButton,'configuration.save') is None
    assert ui.connection_cards['server'].isAncestorOf(ui.findChild(QWidget,'server.settings'))
    assert ui.connection_cards['qq'].isAncestorOf(ui.settings_editor.fields['snow_directory'])
    assert ui.connection_cards['qq'].isAncestorOf(ui.settings_editor.fields['snow_password'])
    memory = ui.findChild(QWidget, 'memory.section')
    assert memory.isVisible()
    assert memory.mapTo(ui,QPoint()).y()+memory.height()<ui.retry.mapTo(ui,QPoint()).y()
    assert not ui.tabs.usesScrollButtons()
    assert ui.tabs.tabRect(2).right()<ui.tabs.width()
    ui.show_page('qq');qtapp.processEvents()
    assert not memory.isVisible()
    assert not any(picker.isVisible() for picker in ui.pickers.values())
    for key in ('qq_id','qq_config','snow_api','qq_url','qq_enabled','wechat_enabled'):
        assert not ui.settings_editor.fields[key].isVisible()
    assert not ui.settings_editor.snow_accounts.isVisible()
    assert not ui.settings_editor.snow_endpoints.isVisible()
    assert not ui.settings_editor.fields['snow_directory'].isVisible()
    assert not ui.settings_editor.fields['snow_password'].isVisible()
    assert not ui.connection_options.isVisible()
    ui.show_page('wechat');qtapp.processEvents()
    assert not any(picker.isVisible() for picker in ui.pickers.values())
    ui.show_page('server');qtapp.processEvents()
    assert ui.server_apply.isVisible()
    assert ui.findChild(QWidget,'server.save') is None
    assert ui.findChild(QWidget,'qq.account.apply') is None
    assert ui.findChild(QWidget,'wechat.account.apply') is None
    assert ui.server_address.isVisible() and ui.server_test_button.isVisible()
    assert ui.connection_options.isVisible() and ui.settings_editor.snow_endpoints.isVisible()
    positions=[label.mapTo(ui,QPoint()).x() for label in ui.phases.values()]
    assert len(set(positions))==1
    assert ui.findChild(QWidget,'qq.transport') is None
    assert not list((ui.root/'data/gateway-commands').glob('*.json'))


def test_short_connection_page_keeps_snow_fields_separate_and_footer_visible(window,qtapp):
    ui,_=window
    editor=ui.settings_editor
    editor.fields['snow_directory'].setText(r'D:\Tools\SnowLuma\runtime')
    editor.fields['snow_password'].setText('fake-password-for-layout')
    editor.snow_endpoints.setText('管理：http://127.0.0.1:5099  ·  QQ：ws://127.0.0.1:3001/')
    ui.notice.setText('连接暂未就绪，请检查账号和服务端。')
    ui.notice.show()
    ui.resize(600,440)
    qtapp.processEvents();qtapp.processEvents()
    scroll=ui.findChild(QScrollArea,'connections.scroll')
    panel=ui.findChild(QWidget,'snow.settings.panel')
    controls=(editor.fields['snow_directory'].parentWidget(),editor.snow_password_row,editor.snow_endpoints)
    for previous,following in zip(controls,controls[1:]):
        assert previous.mapTo(panel,QPoint()).y()+previous.height()<following.mapTo(panel,QPoint()).y()
    assert panel.rect().contains(editor.snow_endpoints.geometry())
    assert scroll.verticalScrollBar().maximum()>0
    assert ui.retry.isVisible()
    assert ui.retry.mapTo(ui,QPoint()).y()+ui.retry.height()<=ui.height()


def test_commit_pressure_notifies_once_per_level_and_recovers(window,monkeypatch):
    ui,_ = window
    messages = []
    gib = 1024**3
    samples = iter([None, *(MemorySample(12*gib,16*gib,percent*gib//5,20*gib)
        for percent in (79,80,85,90,89,92,74,80))])
    monkeypatch.setattr('phoeyain_cli.ui.system_memory',lambda:next(samples))
    monkeypatch.setattr(ui.tray,'showMessage',lambda title,*args:messages.append(title))
    assert ui.memory_timer.interval() == 15_000
    for _ in range(9):
        ui.check_commit_pressure()
    assert messages == ['虚拟内存使用偏高','虚拟内存即将用尽','虚拟内存使用偏高']
    assert '80%' in ui.tray.toolTip()
    physical, physical_bar = ui.memory_metrics['physical']
    commit, commit_bar = ui.memory_metrics['commit']
    assert '75.0%' in physical.text() and '12.0 / 16.0 GiB' in physical.text()
    assert '80.0%' in commit.text() and '16.0 / 20.0 GiB' in commit.text()
    assert (physical_bar.value(), commit_bar.value()) == (75,80)


def test_background_account_refresh_preserves_unsubmitted_choice(window,qtapp):
    ui,state=window;ui.show_page('connections')
    ui.pickers['qq'].setCurrentIndex(1)
    assert 'PID：20' in ui.pickers['qq'].toolTip()
    state['qq_accounts'][0]['status']='available'
    (ui.root/'data/gateway-status.json').write_text(json.dumps(state),encoding='utf-8')
    ui.tick();qtapp.processEvents()
    assert ui.pickers['qq'].currentData()['uin']=='987654321'
    assert 'PID' not in ui.pickers['qq'].currentText()
    assert not list((ui.root/'data/gateway-commands').glob('*.json'))


def test_server_apply_and_qq_activation_submit_separate_operations(window,qtapp):
    import tomllib
    from phoeyain_cli.connection_settings import load_settings
    ui,state=window
    path=ui.root/'desktop.local.toml'
    path.write_text('[server]\nurl="ws://127.0.0.1:8710"\ntoken="old"\n[qq]\nenabled=true\n',encoding='utf-8')
    ui.server_address.setText('ws://127.0.0.1:18710')
    ui.settings_editor.fields['server_token'].setText('example-test-new-token')
    ui.settings_editor.fields['snow_password'].setText('unsaved-other-section')
    result=ui.apply_server()
    commands=ui.root/'data/gateway-commands'
    command=json.loads(next(commands.glob('*.json')).read_text())
    assert command['section']=='server' and 'example-test-new-token' not in json.dumps(command)
    assert tomllib.loads(path.read_text())['qq']=={'enabled':True}
    assert load_settings(ui.root)['snow_password']==''
    ui.state['configuration']={'request_id':result['request_id'],'phase':'done'}
    ui.configuration_tick()
    ui.pickers['qq'].setCurrentIndex(1)
    ui.pickers['qq'].activated.emit(1)
    queued=[json.loads(p.read_text()) for p in sorted(commands.glob('*.json'))]
    assert [c['section'] for c in queued]==['server','qq']
    assert queued[-1]['choice']=={'uin':'987654321','pid':20}


@pytest.mark.parametrize('platform,ids',[
    ('qq',('123456789','234567890')),
    ('wechat',('123456789@chatroom','234567890@chatroom')),
])
def test_add_row_stays_in_place_and_footer_clears_table(window,qtapp,platform,ids):
    ui,_=window
    ui.setMinimumSize(0,0);ui.resize(465,345);ui.show_page(platform)
    ui.notice.setText('接入频道已更新，未选频道不会上报。');ui.notice.show()
    picker=getattr(ui.settings_editor,platform+'_channels')
    picker.add_row({'id':ids[0],'name':'已有频道','kind':'group'})
    qtapp.processEvents();qtapp.processEvents()
    initial_table=picker.table.geometry()
    assert picker.result_box.isVisible() and not picker.add.isEnabled()
    picker.results([{'id':ids[1],'name':'新频道','kind':'group'}]);picker.add.click()
    qtapp.processEvents();qtapp.processEvents()
    assert picker.table.geometry()==initial_table
    assert picker.table.mapTo(ui,QPoint()).y()+picker.table.height()<=picker.remove_button.mapTo(ui,QPoint()).y()
    assert picker.table.rowCount()*picker.ROW_HEIGHT<=picker.table.viewport().height()
    assert picker.table.item(picker.table.currentRow(),1).text()==ids[1]
    picker.invalidate_results()
    assert picker.result_box.isVisible() and not picker.add.isEnabled()


def test_window_close_only_hides_and_does_not_stop_connections(window,qtapp):
    ui,_=window
    ui.close();qtapp.processEvents()
    assert not ui.isVisible() and not ui.quitting
    assert ui.timer.isActive() and ui.debug.server.isListening()
    assert not list((ui.root/'data/gateway-commands').glob('*.json'))
    ui.show_window();qtapp.processEvents()
    assert ui.isVisible()


def test_transient_status_read_failure_retains_last_snapshot(window,qtapp):
    ui,_=window;previous=ui.state
    (ui.root/'data/gateway-status.json').unlink()
    ui.tick()
    assert ui.state==previous and ui.state['components']['server']['phase']=='online'


def test_password_only_apply_is_masked_and_does_not_restart_connections(window,qtapp):
    from phoeyain_cli.portable_config import bind,read,update
    ui,_=window
    bind(ui.root,ui.root/'PhoeyainCli.json')
    ui.settings_editor.fields['snow_directory'].setText(r'D:\Test\SnowLuma')
    ui.settings_editor.original=ui.settings_editor.values()
    update(ui.root,settings=ui.settings_editor.original)
    ui.settings_editor.fields['snow_password'].setText('test-do-not-display')
    assert ui.apply_snow()['accepted']
    assert read(ui.root)['settings']['snow_password']=='test-do-not-display'
    assert 'test-do-not-display' not in json.dumps(ui.widget_state(ui))
    commands=[json.loads(path.read_text()) for path in (ui.root/'data/gateway-commands').glob('*.json')]
    assert len(commands)==1 and commands[0]['section']=='snow-password'
    assert 'test-do-not-display' not in json.dumps(commands)
    assert not list(ui.root.glob('*.private.json'))


def test_channel_buttons_persist_only_the_channel_list_and_report_legacy(window,qtapp):
    from phoeyain_cli.portable_config import bind,read,update
    ui,_=window;bind(ui.root,ui.root/'PhoeyainCli.json')
    ui.settings_editor.original=ui.settings_editor.values();update(ui.root,settings=ui.settings_editor.original)
    ui.state['capabilities'].remove('channel.filter.v1')
    picker=ui.settings_editor.qq_channels
    ui.server_address.setText('ws://127.0.0.1:21990')
    picker.results([{'id':'123456789','name':'test group','kind':'group'}]);picker.add.click()
    assert '旧后台尚未过滤' in picker.note.text()
    assert read(ui.root)['settings']['qq_channels']==['123456789']
    ui.state['capabilities'].append('channel.filter.v1')
    picker.results([{'id':'987654321','name':'test friend','kind':'private'}]);picker.add.click()
    assert read(ui.root)['settings']['qq_contacts']==['987654321']
    assert read(ui.root)['settings']['server_url']!='ws://127.0.0.1:21990'
    picker.remove_button.click()
    assert read(ui.root)['settings']['qq_contacts']==[]
    assert not list((ui.root/'data/gateway-commands').glob('*.json'))


def test_switch_knob_accepts_click_across_its_full_width(window,qtapp):
    ui,_=window
    switch=ui.enabled['qq']
    assert switch.isChecked()
    # Native QCheckBox's default hit area can be narrower than a custom switch.
    # QtTest targets the offscreen widget, never the user's system pointer.
    QTest.mouseClick(switch,Qt.MouseButton.LeftButton,pos=QPoint(30,11))
    qtapp.processEvents()
    assert not switch.isChecked()
    commands=list((ui.root/'data/gateway-commands').glob('*.json'))
    assert len(commands)==2
    values=[json.loads(path.read_text(encoding='utf-8')) for path in sorted(commands)]
    value=values[0]
    assert value['action']=='settings' and value['preferences']['enabled']==dict(server=True,snow=False,qq=False,wechat=True)
    assert values[1]['action']=='snow.stop'


def test_long_error_is_available_in_details_without_expanding_list(window,qtapp):
    ui,state=window
    error='连接暂时失败；请查看具体原因。'*60
    state['components']['server']['error']=error;state['components']['server']['phase']='offline'
    (ui.root/'data/gateway-status.json').write_text(json.dumps(state),encoding='utf-8');ui.tick();qtapp.processEvents()
    assert ui.height()<=480
    assert ui.phases['server'].toolTip()==error
    ui.show_connection_details('server');qtapp.processEvents()
    assert ui.detail_windows[-1].findChild(QPlainTextEdit).toPlainText()==error
    assert not list((ui.root/'data/gateway-commands').glob('*.json'))


def test_snow_restart_waits_for_stop_before_start_and_keeps_wechat_enabled(window,qtapp):
    ui,state=window
    ui.restart_snow()
    def commands():return [json.loads(p.read_text())['action'] for p in sorted((ui.root/'data/gateway-commands').glob('*.json'))]
    assert commands()==['snow.stop']
    ui.lifecycle_tick();assert commands()==['snow.stop']
    ui.state['control']={'action':'snow.stop','phase':'done'}
    ui.lifecycle_tick();assert commands()==['snow.stop']  # Older ack while QQ is still enabled.
    ui.state['preferences']['enabled'].update(qq=False,snow=False)
    ui.lifecycle_tick();assert commands()==['snow.stop','snow.start']
    ui.state['control']={'action':'snow.start','phase':'done'}
    ui.lifecycle_tick();assert ui.lifecycle is None
    assert ui.state['preferences']['enabled']['wechat']


def test_unified_save_submits_all_settings_together_without_writing_config_in_ui(window,qtapp):
    ui,_=window
    config=ui.root/'desktop.local.toml';original='[server]\nurl="ws://127.0.0.1:18710"\ntoken="test-token"\n'
    config.write_text(original,encoding='utf-8')
    value=ui.save_server('https://example.test/')
    assert value['accepted'] and value['request_id']
    assert config.read_text(encoding='utf-8')==original
    assert not (ui.root/'data/server-address.json').exists()
    commands=list((ui.root/'data/gateway-commands').glob('*.json'))
    assert len(commands)==1
    command=json.loads(commands[0].read_text())
    assert command['action']=='configuration.apply'
    assert command['configuration']=={'server_url':'wss://example.test','qq':{'uin':'123456789','pid':10},'wechat':{'account':'wxid_test_abcd','pid':30}}
    assert ui.configuration_pending


def test_stale_alert_does_not_block_enable_or_reconnect(window,qtapp):
    ui,_=window
    value={'retry_seconds':30,'enabled':{key:True for key in ('server','qq','snow','wechat')}}
    ui.set_preferences(value)
    ui.connect_component('wechat')
    commands=[json.loads(p.read_text()) for p in (ui.root/'data/gateway-commands').glob('*.json')]
    assert any(c['action']=='wechat' for c in commands)
    assert all(c.get('preferences',{}).get('enabled',{}).get('wechat',True) for c in commands)


def test_quit_stops_snow_before_worker_and_remembers_enabled_settings(window,qtapp):
    ui,_=window;ui.attach_only=False
    ui.quit_gateway()
    commands=lambda:[json.loads(p.read_text())['action'] for p in sorted((ui.root/'data/gateway-commands').glob('*.json'))]
    assert commands()==['snow.stop'] and not ui.await_shutdown
    assert ui.restore_preferences['enabled']['qq']
    ui.state['control']={'action':'snow.stop','phase':'done'}
    ui.state['preferences']['enabled'].update(qq=False,snow=False)
    ui.lifecycle_tick()
    assert commands()==['snow.stop','stop'] and ui.await_shutdown


def test_server_probe_and_startup_helpers_are_async_and_do_not_send_gateway_commands(window,qtapp,monkeypatch):
    ui,_=window;calls=[]
    monkeypatch.setattr(ui,'start_local',lambda name,args:calls.append((name,args)) or True)
    ui.test_server('ws://127.0.0.1:18710');ui.startup_changed(True)
    assert {name for name,_ in calls}=={'server.settings','startup.settings'}
    assert not ui.server_test_button.isEnabled() and not ui.startup.isEnabled()
    for name in ('server','startup'):
        pending=ui.settings_pending[name]
        (ui.local_dir/(name+'-settings.json')).write_text(json.dumps({'request_id':pending['id'],'ok':True,'enabled':True}))
    ui.settings_tick()
    assert ui.server_note.text()=='服务可达' and ui.startup.isEnabled() and ui.startup.isChecked()
    assert not list((ui.root/'data/gateway-commands').glob('*.json'))


def test_qq_combined_list_keeps_same_number_as_two_types(window,qtapp):
    ui,_=window;picker=ui.settings_editor.qq_channels
    picker.add_row({'id':'123456789','name':'test group','kind':'group'})
    picker.add_row({'id':'123456789','name':'test friend','kind':'private'})
    picker.add_row({'id':'123456789','name':'renamed group','kind':'group'})
    assert len(picker.rows())==2
    value=ui.settings_editor.values()
    assert value['qq_channels']==value['qq_contacts']==['123456789']
    assert value['qq_channel_names']['group:123456789']=='renamed group'
    ui.settings_editor.qq_identity('987654321')
    assert picker.rows()==[]


def test_pages_keep_window_size_and_channel_tables_fill_remaining_space(window,qtapp):
    ui,_=window;original=ui.size()
    for page in ('server','qq','wechat','connections','qq'):
        ui.show_page(page);qtapp.processEvents();qtapp.processEvents()
        assert ui.size()==original
        if page in {'qq','wechat'}:
            picker=getattr(ui.settings_editor,page+'_channels')
            content=ui.pages.currentWidget()
            assert picker.width()>=content.width()-4
            assert picker.table.height()>=80
            assert picker.mapTo(content,QPoint(0,picker.height())).y()>=content.height()-4
            assert picker.mapTo(ui,QPoint(0,picker.height())).y()<=ui.settings_actions.mapTo(ui,QPoint()).y()
    ui.resize(700,650);qtapp.processEvents()
    large=ui.size();ui.show_page('server');qtapp.processEvents()
    assert ui.size()==large


def test_small_pages_fit_results_notices_and_pagination_without_growing(window,qtapp):
    ui,_=window;size=ui.size()
    for name in ('qq','wechat'):
        picker=getattr(ui.settings_editor,name+'_channels')
        rows=[{'id':str(123456789+i)+(('@chatroom') if name=='wechat' else ''),'name':f'频道 {i}','kind':'group'} for i in range(16)]
        for row in rows:picker.add_row(row)
        picker.results(rows[:2]);picker.note.setText('已加入名单，保存后生效。')
        ui.show_page(name);qtapp.processEvents();qtapp.processEvents()
        assert ui.size()==size
        assert picker.result_box.isVisible() and picker.add.isVisible()
        assert picker.table.height()>=80 and picker.page_count>1
        assert picker.note.mapTo(ui,QPoint(0,picker.note.height())).y()<=ui.settings_actions.mapTo(ui,QPoint()).y()
        assert picker.rows()==rows


def test_wechat_display_names_come_from_matching_selected_account_without_adding_channels(window,qtapp):
    ui,state=window;picker=ui.settings_editor.wechat_channels
    picker.add_row({'id':'123456789@chatroom','name':'123456789@chatroom','kind':'group'})
    display={'account':'wxid_test','profile':'wxid_other','pid':30,'nickname':'示例',
             'channel_names':{'123456789@chatroom':'演示频道','999999999@chatroom':'未接入'}}
    state['wechat_display']=display
    def refresh():
        (ui.root/'data/gateway-status.json').write_text(json.dumps(state),encoding='utf-8');ui.tick();qtapp.processEvents()
    refresh();assert ui.pickers['wechat'].currentText()=='wxid_test'
    assert picker.rows()[0]['name']=='123456789@chatroom'
    display['profile']='wxid_test_abcd';refresh()
    assert ui.pickers['wechat'].currentText()=='示例 (wxid_test)'
    assert picker.rows()==[{'id':'123456789@chatroom','name':'演示频道','kind':'group'}]
    assert not list((ui.root/'data/gateway-commands').glob('*.json'))


def test_password_eye_reveals_locally_but_not_in_debug_or_after_leaving_page(window,qtapp):
    from PySide6.QtWidgets import QLineEdit
    ui,_=window;ui.show_page('connections');qtapp.processEvents()
    field=ui.settings_editor.fields['snow_password'];field.setText('fake-eye-test-password')
    assert field.echoMode()==QLineEdit.EchoMode.Password
    assert not field.visibility.icon().pixmap(20,20).isNull()
    field.visibility.trigger();assert field.echoMode()==QLineEdit.EchoMode.Normal
    assert 'fake-eye-test-password' not in json.dumps(ui.widget_state(ui))
    field.visibility.trigger();assert field.echoMode()==QLineEdit.EchoMode.Password
    field.visibility.trigger();ui.show_page('wechat');qtapp.processEvents()
    assert field.echoMode()==QLineEdit.EchoMode.Password
    assert not list((ui.root/'data/gateway-commands').glob('*.json'))
