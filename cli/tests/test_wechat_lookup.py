import json
import threading
from types import SimpleNamespace

from desktop_gateway.wechat_lookup import lookup
from desktop_gateway.wechat_transport import NativeSender


def test_lookup_checks_selected_identity_and_returns_only_names_ids_and_kind(tmp_path,monkeypatch):
    from desktop_gateway import wechat_accounts,wechat_transport
    from phoeyain_cli import connection_settings
    account=tmp_path/'db/wxid_bot_test';(account/'db_storage').mkdir(parents=True)
    config={'exe_path':'fake.exe','db_root':str(account.parent),'account':account.name,'bot_id':'wxid_bot','process_id':10}
    monkeypatch.setattr(wechat_accounts,'auto_paths',lambda draft:draft)
    monkeypatch.setattr(wechat_accounts,'instances',lambda _: [10])
    monkeypatch.setattr(connection_settings,'supported_wechat_dll',lambda _:('fake.dll','hash'))
    class Reader:
        def get_self_info(self):return {'username':'wxid_bot'}
        def search_contact(self,query):
            assert query=='家人'
            return [{'username':'123456789@chatroom','nick_name':'家人','remark':''},
                {'username':'wxid_friend','nick_name':'家人','remark':''},
                {'username':'wxid_bot','nick_name':'自己','remark':''}]
    monkeypatch.setattr(wechat_transport,'build_reader',lambda *args:Reader())
    rows=lookup(tmp_path,config,'家人')
    assert rows==[{'id':'123456789@chatroom','name':'家人','kind':'group'}, {'id':'wxid_friend','name':'家人','kind':'private'}]
    assert all(set(row)=={'id','name','kind'} for row in rows)


def test_channel_picker_keeps_same_names_separate_and_requires_explicit_add():
    from PySide6.QtWidgets import QApplication
    from phoeyain_cli.channel_picker import WeChatChannels
    app=QApplication.instance() or QApplication(['test','-platform','offscreen'])
    picker=WeChatChannels()
    try:
        rows=[{'id':'123456789@chatroom','name':'相同名称','kind':'group'},{'id':'wxid_friend','name':'相同名称','kind':'private'}]
        picker.results(rows);assert not picker.rows()
        picker.add_match();picker.matches.setCurrentIndex(1);picker.add_match()
        assert picker.rows()==rows
    finally:picker.deleteLater();app.processEvents()


def test_native_targets_are_updated_under_send_lock_and_keep_explicit_allowlist():
    sender=NativeSender.__new__(NativeSender);sender.lock=threading.Lock();sender.alive=True;sender.config={'groups':['123456789@chatroom']}
    recorded=[];sender.agent=SimpleNamespace(exports_sync=SimpleNamespace(settargets=lambda targets:recorded.append(targets)))
    sender.lock.acquire();started=threading.Event()
    def update():started.set();sender.set_targets(['wxid_friend'])
    thread=threading.Thread(target=update);thread.start()
    try:
        assert started.wait(2) and not recorded
    finally:sender.lock.release();thread.join(3)
    assert recorded==[['wxid_friend']] and sender.config['groups']==['wxid_friend']
