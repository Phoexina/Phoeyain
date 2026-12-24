"""Native Qt tray UI. UI upgrades never require reconnecting desktop clients."""
from __future__ import annotations
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from PySide6.QtCore import Qt,QTimer,QObject
from PySide6.QtGui import QAction,QCloseEvent,QFont,QIcon,QPalette,QColor
from PySide6.QtNetwork import QLocalServer,QLocalSocket
from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QVBoxLayout,QHBoxLayout,QFrame,QLabel,
    QPushButton,QComboBox,QCheckBox,QLineEdit,QScrollArea,QSizePolicy,QSystemTrayIcon,QMenu,QTableWidget)
from desktop_gateway.debug import pipe_name
from desktop_gateway.local_tools import save as save_json
from desktop_gateway.server_settings import configured_address,normalize_address
from .compact import CompactLayout
from .memory_pressure import CommitPressure, system_memory
from .runtime import BUNDLE_ROOT,default_runtime_root,frozen,installation_root
from .service import GatewayService,start_helper

APP_ROOT=BUNDLE_ROOT
APP_ICON=APP_ROOT/'phoeyain_cli/assets/app.ico'
INTERVALS=[(30,'30 秒'),(60,'1 分钟'),(300,'5 分钟'),(1800,'30 分钟'),(3600,'1 小时'),(0,'不自动重试')]
COMPONENTS=('server','snow','qq','wechat')


def read_json(path,default=None):
    try:return json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError,ValueError):return {} if default is None else default


def apply_theme(app):
    palette=QPalette()
    for role,color in [(QPalette.ColorRole.Window,'#fafbfc'),(QPalette.ColorRole.WindowText,'#273247'),
                       (QPalette.ColorRole.Base,'#ffffff'),(QPalette.ColorRole.AlternateBase,'#f4f6fa'),
                       (QPalette.ColorRole.Text,'#273247'),(QPalette.ColorRole.Button,'#ffffff'),
                       (QPalette.ColorRole.ButtonText,'#273247'),(QPalette.ColorRole.Highlight,'#596ab0'),
                       (QPalette.ColorRole.HighlightedText,'#ffffff')]:palette.setColor(role,QColor(color))
    app.setPalette(palette);app.setStyleSheet((APP_ROOT/'phoeyain_cli/theme.qss').read_text(encoding='utf-8').replace('@ASSETS@',(APP_ROOT/'phoeyain_cli/assets').as_posix()))


def process_alive(pid):
    if type(pid) is not int or pid<=0:return False
    if sys.platform=='win32':
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.OpenProcess.argtypes=[ctypes.c_ulong,ctypes.c_int,ctypes.c_ulong];kernel.OpenProcess.restype=ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes=[ctypes.c_void_p,ctypes.c_ulong];kernel.CloseHandle.argtypes=[ctypes.c_void_p]
        handle=kernel.OpenProcess(0x100000,False,pid)
        if not handle:return False
        try:return kernel.WaitForSingleObject(handle,0)==258
        finally:kernel.CloseHandle(handle)
    try:os.kill(pid,0);return True
    except OSError:return False


class Instance:
    """Also claims old WinForms names, preventing old/new UI coexistence."""
    def __init__(self,root):
        self.handles=[];self.key=hashlib.sha256(str(root).lower().encode()).hexdigest().upper()
        if sys.platform!='win32':return
        self.kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        self.kernel.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_wchar_p];self.kernel.CreateMutexW.restype=ctypes.c_void_p
        self.kernel.CreateEventW.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_int,ctypes.c_wchar_p];self.kernel.CreateEventW.restype=ctypes.c_void_p
        self.kernel.SetEvent.argtypes=[ctypes.c_void_p];self.kernel.WaitForSingleObject.argtypes=[ctypes.c_void_p,ctypes.c_ulong]
        self.events=[];self.primary=True
        for prefix in ('PhoeyainCliUI-','PhoeyainGatewayUI-'):
            handle=self.kernel.CreateMutexW(None,False,'Local\\'+prefix+self.key)
            if not handle:raise OSError('UI mutex unavailable')
            exists=ctypes.get_last_error()==183;self.handles.append(handle)
            if exists:self.primary=False
        for prefix in ('PhoeyainCliActivate-','PhoeyainGatewayActivate-'):
            self.events.append(self.kernel.CreateEventW(None,False,False,'Local\\'+prefix+self.key))
    def activate(self):
        for event in getattr(self,'events',[]):self.kernel.SetEvent(event)
    def activated(self):
        return any(self.kernel.WaitForSingleObject(event,0)==0 for event in getattr(self,'events',[]))


class DebugServer(QObject):
    def __init__(self,root,dispatch,parent=None):
        super().__init__(parent);self.dispatch=dispatch;self.clients={};self.server=QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not self.server.listen(pipe_name(root)):raise RuntimeError('Debug pipe already in use')
        self.server.newConnection.connect(self.accept)
    @staticmethod
    def same_session(socket):
        if sys.platform!='win32':return True
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.GetNamedPipeClientProcessId.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_ulong)];kernel.GetNamedPipeClientProcessId.restype=ctypes.c_int
        kernel.ProcessIdToSessionId.argtypes=[ctypes.c_ulong,ctypes.POINTER(ctypes.c_ulong)];kernel.ProcessIdToSessionId.restype=ctypes.c_int
        pid=ctypes.c_ulong();client=ctypes.c_ulong();own=ctypes.c_ulong()
        return bool(kernel.GetNamedPipeClientProcessId(ctypes.c_void_p(int(socket.socketDescriptor())),ctypes.byref(pid))
            and kernel.ProcessIdToSessionId(pid.value,ctypes.byref(client)) and kernel.ProcessIdToSessionId(os.getpid(),ctypes.byref(own)) and client.value==own.value)
    def accept(self):
        while self.server.hasPendingConnections():
            socket=self.server.nextPendingConnection()
            if len(self.clients)>=32 or not self.same_session(socket):socket.abort();socket.deleteLater();continue
            self.clients[socket]=bytearray()
            socket.readyRead.connect(lambda s=socket:self.read(s));socket.disconnected.connect(lambda s=socket:self.remove(s))
            QTimer.singleShot(5000,lambda s=socket:s.abort() if s in self.clients else None)
    def remove(self,socket):self.clients.pop(socket,None);socket.deleteLater()
    def read(self,socket):
        data=self.clients.get(socket)
        if data is None:return
        data.extend(bytes(socket.readAll()))
        if len(data)>65536:socket.abort();return
        if b'\n' not in data:return
        try:
            value=json.loads(data.split(b'\n',1)[0]);result=self.dispatch(value['method'],value.get('params',{}))
            response={'ok':True,'result':result}
        except Exception as exc:response={'ok':False,'error':str(exc) if isinstance(exc,ValueError) else 'invalid_request'}
        socket.write((json.dumps(response,ensure_ascii=False)+'\n').encode());socket.flush();socket.disconnectFromServer()


class Window(CompactLayout,QMainWindow):
    def __init__(self,root,instance,attach_only=False):
        super().__init__();self.root=root;self.local_dir=root/'data/phoeyaincli-ui';self.instance=instance;self.attach_only=attach_only
        self.state={};self.worker=None;self.pending_preferences=None;self.pending_instance='';self.syncing=False
        self.last_launch=0;self.last_probe=0;self.probes={};self.quitting=False;self.await_shutdown=False
        self.lifecycle=None;self.restore_preferences=None;self.settings_pending={};self.startup_loaded=False;self.startup_state={};self.configuration_pending=None
        self.last_command_stamp=0
        self.setObjectName('PhoeyainCli.Main');self.setWindowTitle('PhoeyainCli');self.setWindowIcon(QIcon(str(APP_ICON)))
        area=self.screen().availableGeometry();self.resize(min(620,area.width()-40),min(480,area.height()-40));self.setMinimumSize(min(600,area.width()-40),min(440,area.height()-40))
        self.phases={};self.errors={};self.enabled={};self.buttons={};self.pickers={};self.versions={}
        self.build();self.make_tray();self.debug=DebugServer(root,self.command,self)
        self.commit_pressure = CommitPressure()
        self.memory_timer = QTimer(self)
        self.memory_timer.timeout.connect(self.check_commit_pressure)
        self.memory_timer.start(15_000)
        self.check_commit_pressure()
        try:self.server_address.setText(configured_address(root/'desktop.local.toml'))
        except (OSError,ValueError,KeyError,TypeError):pass
        self.timer=QTimer(self);self.timer.timeout.connect(self.tick);self.timer.start(750);self.tick()
    def open_connection_settings(self):
        return self.show_page('server')

    def require_idle_configuration(self):
        if self.configuration_pending or self.lifecycle or self.pending_preferences:
            raise ValueError('连接正在更新，请稍候')

    def save_channel_rows(self,platform,rows):
        from .connection_settings import CHANNEL_FIELDS,load_settings,save_portable_fields
        from desktop_gateway.channel_policy import channel_ids
        from desktop_gateway.channel_history import update_requests
        from .portable_config import read
        self.require_idle_configuration()
        key=platform+'_id'
        saved=load_settings(self.root)
        if not saved.get(key) or self.settings_editor.fields[key].text()!=saved[key]:
            raise ValueError('请先在连接页应用对应账号。')
        group=channel_ids([row['id'] for row in rows if row['kind']=='group'],platform)
        direct=channel_ids([row['id'] for row in rows if row['kind']=='private'],platform,'private')
        names={(row['kind']+':' if platform=='qq' else '')+row['id']:row['name'] for row in rows}
        values=(group if platform=='qq' else '\n'.join(group),direct,names)
        changes=dict(zip(CHANNEL_FIELDS[platform],values))
        before=(read(self.root) or {}).get('settings', saved)
        changes['channel_history_requests']=update_requests(before,{**saved,**changes},platform)
        self.settings_editor.original=save_portable_fields(self.root,changes)
        if self.fresh() and 'channel.filter.v1' not in self.state.get('capabilities',[]):
            return '名单已保存，当前旧后台尚未过滤；切换新版后生效。'
        return '接入名单已更新。'

    def apply_server(self):
        return self.write_connection_section('server')

    def apply_snow(self):
        from .connection_settings import CONNECTION_FIELDS,load_settings,point_snow_settings,save_portable_fields
        self.require_idle_configuration()
        saved=load_settings(self.root)
        editor=self.settings_editor
        directory=editor.fields['snow_directory']
        if directory.text()!=saved['snow_directory']:editor.discover_snow()
        values=editor.values()
        changed={key for key in CONNECTION_FIELDS['snow'] if values.get(key)!=saved.get(key)}
        if changed=={'snow_password'} and saved.get('snow_directory'):
            if not values['snow_password']:raise ValueError('请填写 Snow 管理密码')
            editor.original=save_portable_fields(self.root,{'snow_password':values['snow_password']})
            point_snow_settings(self.root)
            if self.fresh() and 'configuration.section' in self.state.get('capabilities',[]):
                return self.start_section('snow-password')
            self.configuration_note.setText('SnowLuma 管理密码已更新')
            return {'accepted':True}
        return self.write_connection_section('snow')

    def write_connection_section(self,scope,changes=None):
        from .connection_settings import CONNECTION_FIELDS,write_section
        self.require_idle_configuration()
        fresh=self.fresh() and self.state.get('components',{}).get('server',{}).get('phase')!='stopped'
        if fresh and 'configuration.section' not in self.state.get('capabilities',[]):
            raise ValueError('请重新打开新版 PhoeyainCli 后应用该配置')
        editor=self.settings_editor;values=editor.values()
        selected={key:values[key] for key in CONNECTION_FIELDS[scope]}
        selected.update(changes or {})
        editor.original=write_section(self.root,scope,selected)
        if scope=='server':self.server_address.setText(editor.original['server_url'])
        if scope=='wechat':
            for key in ('wechat_account','wechat_id'):editor.fields[key].setText(editor.original[key])
        if scope in {'snow','wechat'}:self.restore_channel_rows('qq' if scope=='snow' else 'wechat')
        if fresh:return self.start_section(scope)
        self.last_launch=0;self.ensure_worker();self.configuration_note.setText('已应用，正在连接…')
        return {'accepted':True}

    def start_section(self,section,**kwargs):
        self.require_idle_configuration()
        if not self.fresh() or 'configuration.section' not in self.state.get('capabilities',[]):
            raise ValueError('请确认新版网关已启动')
        request_id=uuid.uuid4().hex
        self.queue('configuration.section',request_id=request_id,section=section,**kwargs)
        self.configuration_pending={'id':request_id,'since':time.monotonic(),'stage':'section','section':section}
        self.configuration_note.setText('正在应用…')
        return {'accepted':True,'request_id':request_id}

    def restore_channel_rows(self,platform):
        from .connection_settings import CHANNEL_FIELDS
        from desktop_gateway.channel_policy import channel_ids
        editor=self.settings_editor;rows=getattr(editor,platform+'_channels')
        group,direct,names=(editor.original.get(key) for key in CHANNEL_FIELDS[platform])
        rows.clear()
        for kind,ids in (('group',channel_ids(group or [],platform)),('private',direct or [])):
            for uid in ids:
                key=(kind+':' if platform=='qq' else '')+uid
                rows.add_row({'id':uid,'name':(names or {}).get(key,uid),'kind':kind})
    def named(self,widget,name):widget.setObjectName(name);return widget
    def label(self,text='',role='muted',name=''):
        label=QLabel(text);label.setProperty('role',role)
        if name:label.setObjectName(name)
        return label
    def button(self,name,text,callback,primary=False):
        button=self.named(QPushButton(text),name);button.setCursor(Qt.CursorShape.PointingHandCursor);
        def safe_click(*args):
            try:callback()
            except Exception as exc:self.notice.setText(str(exc) if isinstance(exc,ValueError) else '操作未完成，请查看日志')
        button.clicked.connect(safe_click)
        if primary:button.setProperty('role','primary')
        return button
    def make_tray(self):
        self.tray=QSystemTrayIcon(self.windowIcon(),self);self.tray.setToolTip('PhoeyainCli')
        menu=QMenu();menu.addAction('打开 PhoeyainCli',self.show_window);menu.addSeparator();menu.addAction('查看日志',self.open_log);menu.addAction('退出网关',self.quit_gateway)
        self.tray.setContextMenu(menu);self.tray.activated.connect(lambda reason:self.show_window() if reason==QSystemTrayIcon.ActivationReason.DoubleClick else None);self.tray.show()
    def check_commit_pressure(self):
        try:
            sample = system_memory()
        except OSError:
            sample = None
        if sample is None:
            for value, bar in self.memory_metrics.values():
                value.setText('暂不可用')
                bar.setValue(0)
            return
        gib = 1024**3
        for key, used, total in (
            ('physical', sample.physical_used, sample.physical_total),
            ('commit', sample.committed, sample.commit_limit),
        ):
            value, bar = self.memory_metrics[key]
            usage = used / total
            value.setText(f'{usage:.1%}  ·  {used/gib:.1f} / {total/gib:.1f} GiB')
            bar.setValue(max(0, min(100, round(usage * 100))))
        used, limit = sample.committed, sample.commit_limit
        usage = used / limit
        remaining = max(0, limit - used) / gib
        detail = f'系统提交内存已用 {usage:.0%}，距离当前上限约 {remaining:.1f} GiB'
        self.tray.setToolTip(f'PhoeyainCli\n{detail}' if usage >= .80 else 'PhoeyainCli')
        level = self.commit_pressure.update(used, limit)
        if level:
            title = '虚拟内存即将用尽' if level == 2 else '虚拟内存使用偏高'
            self.tray.showMessage(title, detail + '。', QSystemTrayIcon.MessageIcon.Warning, 10_000)
    def show_window(self):self.showNormal();self.raise_();self.activateWindow()
    def closeEvent(self,event:QCloseEvent):
        if self.quitting:event.accept()
        else:event.ignore();self.hide()
    def close_ui(self):
        self.quitting=True
        self.memory_timer.stop()
        for job in self.probes.values():job.cancel.set()
        if self.worker and self.worker.poll() is None:
            self.worker.stop();self.await_shutdown=True;return
        if any(job.poll() is None for job in self.probes.values()):
            self.await_shutdown=True;return
        self.timer.stop();self.tray.hide();self.debug.server.close();QApplication.instance().quit()
    def start_local(self,name,args):
        previous=self.probes.get(name)
        if previous and previous.poll() is None:return False
        if len(args)<2 or args[0]!='-m':raise ValueError('Unsupported helper')
        self.probes[name]=start_helper(args[1],args[2:]);return True
    def queue(self,action,**params):
        if not self.fresh():raise ValueError('后台尚未就绪')
        directory=self.root/'data/gateway-commands';directory.mkdir(parents=True,exist_ok=True)
        self.last_command_stamp=max(time.time_ns(),self.last_command_stamp+1)
        path=directory/(str(self.last_command_stamp).zfill(20)+'-'+uuid.uuid4().hex+'.json')
        temporary=path.with_suffix('.tmp');temporary.write_text(json.dumps({'instance':self.state['instance'],'action':action,**params},ensure_ascii=False),encoding='utf-8');os.replace(temporary,path)
        self.notice.setText('请求已提交，正在等待后台确认…');self.audit(action)
    def fresh(self):return self.state.get('root','').lower()==str(self.root).lower() and -10<time.time()-self.state.get('updated_at',0)<5
    def audit(self,method):
        directory=self.local_dir;directory.mkdir(parents=True,exist_ok=True);path=directory/'ui-events.jsonl'
        if path.exists() and path.stat().st_size>2_000_000:
            backup=path.with_suffix('.jsonl.1');backup.unlink(missing_ok=True);path.replace(backup)
        with path.open('a',encoding='utf-8') as file:file.write(json.dumps({'time':time.time(),'method':method,'summary':'requested'})+'\n')
    def health(self):return read_json(self.local_dir/'security-health.json')
    def profiles(self):return read_json(self.local_dir/'wechat-profiles.json')
    def ensure_worker(self):
        if self.quitting or self.attach_only or (self.worker and self.worker.poll() is None):return
        # Preserve an existing legacy runtime until a safe migration is possible.
        if self.state.get('pid')!=os.getpid() and process_alive(self.state.get('pid')):return
        if time.monotonic()-self.last_launch<5:return
        self.last_launch=time.monotonic()
        if not (self.root/'desktop.local.toml').is_file():self.notice.setText('首次使用，请在连接页应用服务端配置。');return
        self.worker=GatewayService(self.root/'desktop.local.toml')
    def tick(self):
        snapshot=read_json(self.root/'data/gateway-status.json')
        if isinstance(snapshot.get('components'),dict):self.state=snapshot
        fresh=self.fresh();rows=self.state.get('components',{})
        if self.await_shutdown:
            if (self.worker and self.worker.poll() is not None) or (not self.worker and rows.get('server',{}).get('phase')=='stopped' and fresh) or self.quitting:
                if self.restore_preferences:save_json(self.root/'data/gateway-preferences.json',self.restore_preferences)
                self.close_ui()
            return
        if self.instance.activated():self.show_window()
        if not fresh or rows.get('server',{}).get('phase')=='stopped':self.ensure_worker()
        preferences=self.state.get('preferences',{});active=preferences.get('enabled',{});available=preferences.get('available',{})
        if self.pending_preferences:
            if all(preferences.get(k)==v for k,v in self.pending_preferences.items()):
                from .portable_config import update
                update(self.root,preferences=self.pending_preferences)
                for key in ('qq','wechat'):
                    enabled=self.pending_preferences['enabled'][key]
                    self.settings_editor.fields[key+'_enabled'].setChecked(enabled);self.settings_editor.original[key+'_enabled']=enabled
                self.pending_preferences=None;self.notice.setText('设置已保存')
            elif self.state.get('preferences_error'):self.notice.setText(self.state['preferences_error']);self.pending_preferences=None
            elif fresh and self.pending_instance!=self.state.get('instance'):self.queue('settings',preferences=self.pending_preferences);self.pending_instance=self.state.get('instance')
        self.syncing=True
        if not self.pending_preferences:
            for name,switch in self.enabled.items():
                switch.setChecked(bool(active.get(name)) if available.get(name) else self.settings_editor.fields[name+'_enabled'].isChecked())
                switch.setEnabled(True)
            index=self.retry.findData(preferences.get('retry_seconds',30));self.retry.setCurrentIndex(max(0,index))
        self.syncing=False
        labels={'online':'已连接','connecting':'连接中','starting':'启动中','offline':'未连接','disabled':'已关闭','blocked':'挂接已暂停','stopping':'停止中','stopped':'已停止','unconfigured':'未配置'}
        online=0
        for key in COMPONENTS:
            row=rows.get(key,{});phase=row.get('phase','starting') if fresh else 'starting';online+=phase=='online'
            if not fresh and not (self.root/'desktop.local.toml').is_file():phase='unconfigured'
            if phase=='disabled' and not available.get(key):label='未配置'
            else:label=labels.get(phase,'等待连接')
            text='● '+label
            if self.phases[key].text()!=text or self.phases[key].property('phase')!=phase:
                self.phases[key].setText(text);self.phases[key].setProperty('phase',phase);self.phases[key].style().unpolish(self.phases[key]);self.phases[key].style().polish(self.phases[key])
            error=row.get('error','') if fresh else '等待后台状态'
            if not error:error={'server':'消息统一转发至 Phoeyain 服务端','snow':'管理服务与 QQ 消息接口分别检查','qq':'通过 SnowLuma 接收、发送消息','wechat':'本机消息读取与后台发送'}[key]
            self.phases[key].setToolTip(error);self.rows[key].setAccessibleDescription(error)
            if key in self.buttons:self.buttons[key].setEnabled(bool(fresh and active.get('qq' if key=='snow' else key)))
        control=self.state.get('control',{})
        if control.get('phase')=='failed':self.notice.setText(control.get('error','操作失败'))
        elif control.get('phase')=='done' and self.notice.text().startswith('请求已提交'):self.notice.setText('操作已完成')
        if time.monotonic()-self.last_probe>60:
            self.last_probe=time.monotonic()
            if available.get('wechat') or self.settings_editor.fields['wechat_enabled'].isChecked():self.refresh_accounts('wechat')
        self.populate('qq',self.state.get('qq_accounts',[]),str(self.state.get('selected_qq','')),self.state.get('selected_qq_pid'))
        profile=self.profiles()
        if profile.get('ok'):
            for key,source in [('wechat_exe','exe_path'),('wechat_root','db_root')]:
                if profile.get(source):self.settings_editor.fields[key].setText(profile[source])
            self.settings_editor.update_wechat_paths()
        display=self.state.get('wechat_display',{});items=[]
        for row in profile.get('items',[]):
            row=dict(row)
            if (row.get('account')==display.get('profile') and row.get('bot_id')==display.get('account')
                    and row.get('pid')==display.get('pid')):row['nickname']=display.get('nickname','')
            items.append(row)
        self.populate('wechat',items,profile.get('selected',''),profile.get('selected_pid'))
        self.lookup_tick();self.qq_lookup_tick()
        if (display.get('account')==self.settings_editor.fields['wechat_id'].text()
                and display.get('profile')==self.settings_editor.fields['wechat_account'].text()):
            self.settings_editor.wechat_channels.update_names(display.get('channel_names',{}))
        self.lifecycle_tick();self.settings_tick();self.configuration_tick()
        self.layout_tick(online,fresh,available)
    def populate(self,platform,items,selected,pid):
        if platform=='qq':
            editor=self.settings_editor
            configs={editor.snow_accounts.itemText(i):editor.snow_accounts.itemData(i) for i in range(editor.snow_accounts.count())}
            items=[dict(row) for row in items if not configs or row.get('uin') in configs]
            present={row.get('uin') for row in items}
            items.extend({'uin':uin,'pid':None,'status':'configured'} for uin in configs if uin not in present)
            if not selected:selected=editor.fields['qq_id'].text()
        version=json.dumps([items,selected,pid],sort_keys=True)
        if self.versions.get(platform)==version:return
        picker=self.pickers[platform];old=picker.currentData()
        configured=(selected,pid)
        if not hasattr(self,'configured_accounts'):self.configured_accounts={}
        preserve=self.configured_accounts.get(platform)==configured and old is not None
        target=(old.get('uin','') if platform=='qq' else old.get('account',''),old.get('pid')) if preserve else configured
        picker.blockSignals(True);picker.clear();chosen=None
        for row in items:
            if platform=='qq':
                uin=row.get('uin','');nickname=row.get('nickname','')
                label=f'{nickname} ({uin})' if nickname and uin and nickname!=uin else nickname or uin or '未识别的 QQ 实例'
                identity=uin
                if not uin:label+=' · PID '+str(row['pid'])
            else:
                identity=row['account'];bot_id=row.get('bot_id') or identity;nickname=row.get('nickname')
                label=f'{nickname} ({bot_id})' if nickname and nickname!=bot_id else bot_id
            picker.addItem(label,row);index=picker.count()-1
            picker.setItemData(index,'账号资料：'+str(row.get('account') or identity)+'\n进程 PID：'+str(row.get('pid') or '未登录'),Qt.ItemDataRole.ToolTipRole)
            if identity==target[0] and (not target[1] or row.get('pid')==target[1]):chosen=index
        if not items:picker.addItem('未发现账号，登录后刷新',None)
        fallback=-1 if platform=='qq' and len(items)>1 and not target[0] else 0
        picker.setCurrentIndex(chosen if chosen is not None else fallback);picker.blockSignals(False)
        picker.setToolTip(picker.itemData(picker.currentIndex(),Qt.ItemDataRole.ToolTipRole) or '登录账号后刷新')
        self.configured_accounts[platform]=configured;self.versions[platform]=version
    def preferences_changed(self,*args):
        if self.syncing:return
        active=self.state.get('preferences',{}).get('enabled',{})
        available=self.state.get('preferences',{}).get('available',{})
        unconfigured=False
        for key,switch in self.enabled.items():
            if not available.get(key):
                self.settings_editor.fields[key+'_enabled'].setChecked(switch.isChecked());unconfigured=True
        if unconfigured and (not self.fresh() or any(self.enabled[key].isChecked() for key in self.enabled if not available.get(key))):
            self.notice.setText('请在连接页应用 SnowLuma 配置或选择微信账号。');return
        enabled={key:bool(active.get(key)) for key in COMPONENTS};enabled.update({key:box.isChecked() for key,box in self.enabled.items()})
        enabled['snow']=bool(enabled['qq'] and self.state.get('preferences',{}).get('available',{}).get('snow'))
        value={'retry_seconds':self.retry.currentData(),'enabled':enabled}
        try:
            self.set_preferences(value)
            if active.get('qq') and not enabled['qq'] and self.state.get('preferences',{}).get('available',{}).get('snow'):
                self.begin_snow_operation('disable')
        except ValueError as exc:self.notice.setText(str(exc));QTimer.singleShot(0,self.tick)
    def set_preferences(self,value):
        if not isinstance(value,dict) or set(value)!={'retry_seconds','enabled'} or type(value['retry_seconds']) is not int or value['retry_seconds'] not in {s for s,_ in INTERVALS}:raise ValueError('无效重试设置')
        if not isinstance(value['enabled'],dict) or set(value['enabled'])!=set(COMPONENTS) or any(type(v) is not bool for v in value['enabled'].values()):raise ValueError('无效连接开关')
        available=self.state.get('preferences',{}).get('available',{})
        if any(enabled and not available.get(name) for name,enabled in value['enabled'].items()):raise ValueError('该连接尚未配置')
        self.queue('settings',preferences=value);self.pending_preferences=value;self.pending_instance=self.state.get('instance','')
    def connect_component(self,key):
        if key not in COMPONENTS:raise ValueError('无效连接')
        if key!='snow' and not self.state.get('preferences',{}).get('enabled',{}).get(key):raise ValueError('connection_disabled')
        self.queue('snow.start' if key=='snow' else key)
    def refresh_accounts(self,key):
        if key=='qq':self.queue('qq.accounts')
        else:
            args=['-m','desktop_gateway.wechat_accounts','--desktop',str(self.root/'desktop.local.toml'),'--output',str(self.local_dir/'wechat-profiles.json')]
            for field,flag in (('wechat_exe','--exe'),('wechat_root','--db-root')):
                value=self.settings_editor.fields[field].text().strip()
                if value:args.extend((flag,value))
            self.start_local('profiles',args)
    def lookup_qq_channels(self,query):
        if not isinstance(query,str) or not re.fullmatch(r'[1-9][0-9]{4,11}',query.strip()):raise ValueError('请输入有效的 QQ 群号或个人 QQ 号')
        if getattr(self,'qq_channel_lookup',None):raise ValueError('正在查询，请稍候')
        editor=self.settings_editor;account=editor.fields['qq_id'].text()
        if not account:raise ValueError('请先选择 QQ 账号')
        rid=uuid.uuid4().hex
        if not self.start_local('qq.lookup',['-m','desktop_gateway.qq_lookup','--config',editor.fields['qq_config'].text(),
                '--account',account,'--query',query.strip(),'--output',str(self.local_dir/'qq-lookup-result.json'),'--request-id',rid]):raise ValueError('正在查询，请稍候')
        editor.qq_channels.query.setText(query.strip())
        self.qq_channel_lookup={'id':rid,'account':account,'query':query.strip(),'time':time.monotonic()}
        editor.qq_channels.find.setEnabled(False);editor.qq_channels.results([]);editor.qq_channels.note.setText('仅在本机查询中…')
        return {'accepted':True}
    def qq_lookup_tick(self):
        pending=getattr(self,'qq_channel_lookup',None)
        if not pending:return
        result=read_json(self.local_dir/'qq-lookup-result.json')
        if result.get('request_id')!=pending['id']:
            if time.monotonic()-pending['time']<40:return
            result={'ok':False,'error':'查询超时，请确认 QQ 接口已连接'}
        self.qq_channel_lookup=None;picker=self.settings_editor.qq_channels;picker.find.setEnabled(True)
        if pending['account']!=self.settings_editor.fields['qq_id'].text() or picker.query.text().strip()!=pending['query']:return
        if result.get('ok'):
            picker.results(result['items']);picker.note.setText('确认后点击添加。' if result['items'] else '未找到该号码，请确认已加入该群或已添加好友。')
        else:picker.note.setText(result.get('error','查询失败'))
    def lookup_wechat_channels(self,query):
        if not isinstance(query,str) or not query.strip() or len(query)>80:raise ValueError('请输入要查找的名称')
        if getattr(self,'channel_lookup',None):raise ValueError('正在查找，请稍候')
        editor=self.settings_editor;choice=self.pickers['wechat'].currentData()
        if not choice or not choice.get('pid'):raise ValueError('请先选择已登录的微信账号')
        draft={'exe_path':editor.fields['wechat_exe'].text(),'db_root':editor.fields['wechat_root'].text(),
            'account':choice['account'],'bot_id':choice.get('bot_id') or choice['account'],'process_id':choice['pid']}
        rid=uuid.uuid4().hex;path=self.local_dir/('wechat-lookup-'+rid+'.json');save_json(path,draft)
        if not self.start_local('wechat.lookup',['-m','desktop_gateway.wechat_lookup','--root',str(self.root),'--draft',str(path),
            '--query',query.strip(),'--output',str(self.local_dir/'wechat-lookup-result.json'),'--request-id',rid]):
            path.unlink(missing_ok=True);raise ValueError('正在查找，请稍候')
        editor.wechat_channels.query.setText(query.strip())
        self.channel_lookup={'id':rid,'account':draft['bot_id'],'query':query.strip(),'time':time.monotonic()}
        editor.wechat_channels.find.setEnabled(False);editor.wechat_channels.note.setText('仅在本机查找中…')
        return {'accepted':True}
    def lookup_tick(self):
        pending=getattr(self,'channel_lookup',None)
        if not pending:return
        result=read_json(self.local_dir/'wechat-lookup-result.json')
        if result.get('request_id')!=pending['id']:
            if time.monotonic()-pending['time']<180:return
            result={'ok':False,'error':'本机资料读取超时，请稍后重试'}
        self.channel_lookup=None;picker=self.settings_editor.wechat_channels;picker.find.setEnabled(True)
        if pending['account']!=self.settings_editor.fields['wechat_id'].text() or picker.query.text().strip()!=pending['query']:return
        if result.get('ok'):
            picker.results(result['items']);picker.note.setText('找到 '+str(len(result['items']))+' 项，确认后点击添加。')
        else:picker.note.setText(result.get('error','查找失败'))
    def account_activated(self,key):
        try:self.select_account(key)
        except (OSError,ValueError) as exc:
            self.notice.setText(str(exc) if isinstance(exc,ValueError) else '账号配置未能保存')

    def select_account(self,key,choice=None):
        self.require_idle_configuration()
        choice=choice or self.pickers[key].currentData()
        editor=self.settings_editor
        snow_changed=editor.fields['snow_directory'].text()!=editor.original.get('snow_directory','')
        qq_configured=self.state.get('preferences',{}).get('available',{}).get('qq')
        if key=='qq' and choice and (snow_changed or not qq_configured):
            self._picker_changed('qq');self.notice.setText('请应用 SnowLuma 配置以使用该账号。');return {'accepted':True}
        if not choice or type(choice.get('pid')) is not int or choice['pid']<=0:raise ValueError('请先登录并选择账号')
        if key=='qq':
            uin=choice.get('uin','')
            if not isinstance(uin,str) or (uin and not re.fullmatch(r'[1-9][0-9]{4,11}',uin)):raise ValueError('账号无效')
            if (uin,choice['pid'])==(self.state.get('selected_qq'),self.state.get('selected_qq_pid')):return {'accepted':True}
            return self.start_section('qq',choice={'uin':uin,'pid':choice['pid']})
        else:
            account=choice.get('account','')
            if not isinstance(account,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',account):raise ValueError('账号无效')
            current=self.state.get('selected_wechat',{})
            paths_changed=any(editor.fields[name].text()!=editor.original.get(name,'') for name in ('wechat_exe','wechat_root'))
            if not paths_changed and (account,choice['pid'])==(current.get('account'),current.get('pid')):return {'accepted':True}
            enabled=editor.fields['wechat_enabled'].isChecked()
            return self.write_connection_section('wechat',{'wechat_account':account,'wechat_id':choice.get('bot_id') or account,
                                                           'wechat_enabled':enabled,'process_id':choice['pid']})
    def open_snow(self):self.start_local('snow.browser',['-m','desktop_gateway.local_tools','--action','open','--config',str(self.root/'desktop.local.toml'),'--state',str(self.local_dir/'snow-probe.json')])
    def open_log(self):
        path=self.root/'data/gateway-desktop.log'
        if path.exists():subprocess.Popen(['notepad.exe',str(path)])
    def begin_snow_operation(self,kind):
        if self.lifecycle:raise ValueError('Snow 操作正在进行，请稍候')
        self.queue('snow.stop');self.lifecycle={'kind':kind,'stage':'stopping','since':time.monotonic(),'instance':self.state.get('instance')}
        self.notice.setText('正在停止 Snow…' if kind!='restart' else '正在重启 Snow…')
    def restart_snow(self):
        preferences=self.state.get('preferences',{})
        if not preferences.get('available',{}).get('snow') or not preferences.get('enabled',{}).get('qq'):raise ValueError('请先启用 QQ 连接')
        self.begin_snow_operation('restart')
    def lifecycle_tick(self):
        operation=self.lifecycle
        if not operation:return
        if operation['instance']!=self.state.get('instance') or time.monotonic()-operation['since']>225:
            self.lifecycle=None;self.restore_preferences=None;self.notice.setText('Snow 操作未完成，请检查连接状态后重试');return
        control=self.state.get('control',{});expected='snow.stop' if operation['stage']=='stopping' else 'snow.start'
        if control.get('action')!=expected:return
        if control.get('phase')=='failed':
            self.lifecycle=None;self.restore_preferences=None;self.notice.setText(control.get('error') or 'Snow 操作失败');return
        if control.get('phase')!='done':return
        if operation['stage']=='stopping':
            active=self.state.get('preferences',{}).get('enabled',{})
            if active.get('qq') or active.get('snow'):return  # Ignore an older stop acknowledgement.
            if operation['kind']=='restart':
                self.queue('snow.start');operation['stage']='starting';self.notice.setText('正在启动 Snow 并恢复 QQ 连接…');return
            if operation['kind']=='quit':
                self.queue('stop');self.await_shutdown=True
        self.lifecycle=None;self.notice.setText('操作已完成')
    def request_setting(self,name,args):
        request_id=uuid.uuid4().hex
        action={'startup':'startup','server':'server-test','configuration':'configuration-prepare'}[name]
        command=['-m','phoeyain_cli.settings','--action',action,
                 '--output',str(self.local_dir/(name+'-settings.json')),'--request-id',request_id,*args]
        if not self.start_local(name+'.settings',command):raise ValueError('设置操作正在进行，请稍候')
        self.settings_pending[name]={'id':request_id,'since':time.monotonic()}
    def startup_changed(self,checked):
        if self.syncing:return
        try:
            self.request_setting('startup',['--project',str(installation_root()),'--enabled',str(checked).lower()]);self.startup.setEnabled(False)
        except ValueError as exc:
            self.startup.blockSignals(True);self.startup.setChecked(bool(self.startup_state.get('enabled')));self.startup.blockSignals(False);self.notice.setText(str(exc))
    def test_server(self,url=None):
        address=normalize_address(self.server_address.text() if url is None else url)
        self.request_setting('server',['--url',address]);self.server_test_button.setEnabled(False);self.server_note.setText('正在测试…')
    def save_server(self,url=None):
        draft=self.configuration_draft(self.server_address.text() if url is None else url)
        return self.save_configuration(draft)
    def configuration_draft(self,server_url=None):
        available=self.state.get('preferences',{}).get('available',{})
        draft={'server_url':normalize_address(self.server_address.text() if server_url is None else server_url),'qq':None,'wechat':None}
        for key in ('qq','wechat'):
            if not available.get(key):continue
            choice=self.pickers[key].currentData()
            if not choice and not self.state.get('preferences',{}).get('enabled',{}).get(key):continue
            if not choice or type(choice.get('pid')) is not int or choice['pid']<=0:raise ValueError('请刷新并选择已登录的'+('QQ' if key=='qq' else '微信')+'账号')
            draft[key]={name:choice[name] for name in (('uin','pid') if key=='qq' else ('account','pid'))}
        return draft
    def save_configuration(self,draft=None):
        if self.lifecycle or self.pending_preferences or self.configuration_pending:raise ValueError('连接设置正在应用，请稍候')
        if not self.fresh():raise ValueError('后台尚未就绪')
        draft=self.configuration_draft() if draft is None else draft
        if not isinstance(draft,dict) or set(draft)!={'server_url','qq','wechat'}:raise ValueError('账号配置格式无效')
        draft={**draft,'server_url':normalize_address(draft['server_url'])}
        request_id=uuid.uuid4().hex
        pending={'id':request_id,'since':time.monotonic(),'instance':self.state.get('instance'),'stage':'applying','draft':draft}
        if 'configuration.apply' in self.state.get('capabilities',[]):
            self.queue('configuration.apply',request_id=request_id,configuration=draft)
        else:
            if self.attach_only:raise ValueError('当前后台需要更新，请从主网关窗口保存配置')
            path=self.local_dir/('configuration-draft-'+request_id+'.json');save_json(path,draft)
            try:self.request_setting('configuration',['--config',str(self.root/'desktop.local.toml'),'--draft',str(path)])
            except Exception:path.unlink(missing_ok=True);raise
            pending['stage']='preparing'
        self.configuration_pending=pending;self.configuration_note.setText('正在保存并重新连接…')
        self.notice.clear()
        return {'accepted':True,'request_id':request_id}
    def finish_configuration(self,ok,message=''):
        if ok and self.configuration_pending and self.configuration_pending.get('draft'):
            from .portable_config import read,update
            portable=read(self.root)
            if portable:
                values=portable['settings'];draft=self.configuration_pending['draft'];values['server_url']=draft['server_url']
                if draft['qq']:
                    if values.get('qq_id')!=draft['qq']['uin']:values.update(qq_channels=[],qq_contacts=[],qq_channel_names={})
                    values['qq_id']=draft['qq']['uin']
                if draft['wechat']:
                    if values.get('wechat_account')!=draft['wechat']['account']:values.update(wechat_groups='',wechat_contacts=[],wechat_channel_names={})
                    values['wechat_account']=draft['wechat']['account']
                    from desktop_gateway.configuration import saved_configuration
                    chosen=saved_configuration(self.root).get('wechat') or {}
                    if chosen.get('bot_id'):values['wechat_id']=chosen['bot_id']
                update(self.root,settings=values);self.settings_editor.original=values
        self.configuration_pending=None
        self.configuration_note.setText('已保存，连接已更新' if ok else '应用失败')
        self.notice.setText('' if ok else message or '配置未应用，请检查连接状态')
        if ok:
            self.versions.clear();self.server_note.clear()
            self.server_address.setText(configured_address(self.root/'desktop.local.toml'))
    def configuration_tick(self):
        pending=self.configuration_pending
        if not pending:return
        if time.monotonic()-pending['since']>225:
            self.finish_configuration(False,'应用超时，请检查连接状态；未自动重复切换账号');return
        if pending['stage']=='section':
            result=self.state.get('configuration',{})
            if result.get('request_id')!=pending['id'] or result.get('phase') not in {'done','failed'}:return
            ok=result['phase']=='done'
            if ok:
                from .connection_settings import load_settings
                editor=self.settings_editor;editor.original=load_settings(self.root)
                for key in ('qq_id','qq_config','qq_url','wechat_account','wechat_id'):
                    editor.fields[key].setText(editor.original[key])
                if pending['section'] in {'qq','snow','wechat'}:
                    self.restore_channel_rows('wechat' if pending['section']=='wechat' else 'qq')
            self.finish_configuration(ok,result.get('error',''))
            return
        if pending['stage']=='applying':
            result=self.state.get('configuration',{})
            if result.get('request_id')!=pending['id']:return
            if result.get('phase') in {'done','failed'}:self.finish_configuration(result['phase']=='done',result.get('error',''))
        elif pending['stage']=='restarting' and self.fresh() and self.state.get('instance')!=pending['instance']:
            enabled=self.state.get('preferences',{}).get('enabled',{});rows=self.state.get('components',{})
            if all(not enabled.get(key) or rows.get(key,{}).get('phase')=='online' for key in COMPONENTS):self.finish_configuration(True)
            elif any(rows.get(key,{}).get('phase')=='blocked' for key in COMPONENTS):self.finish_configuration(False,'配置已保存，微信连接受到安全限制，请查看状态')
    def settings_tick(self):
        if not self.startup_loaded:
            self.startup_loaded=True
            try:self.request_setting('startup',['--project',str(installation_root())])
            except ValueError:pass
        for name,pending in list(self.settings_pending.items()):
            result=read_json(self.local_dir/(name+'-settings.json'))
            if result.get('request_id')!=pending['id']:
                if time.monotonic()-pending['since']<35:continue
                result={'ok':False,'message':'操作超时，请重试'}
            del self.settings_pending[name]
            if name=='startup':
                self.startup_state=result
                self.startup.blockSignals(True);self.startup.setChecked(bool(result.get('enabled')));self.startup.blockSignals(False);self.startup.setEnabled(True)
                self.startup.setToolTip('登录 Windows 后在托盘启动；关闭窗口仍在后台运行' if result.get('ok') else result.get('message','自启设置不可用'))
            elif name=='server':
                self.server_test_button.setEnabled(True);self.server_note.setText('服务可达' if result.get('ok') else '连接失败')
                self.server_note.setToolTip(result.get('message',''))
                if not result.get('ok'):self.notice.setText(result.get('message','连接测试失败'))
            elif name=='configuration':
                if not result.get('ok'):self.finish_configuration(False,result.get('message','配置未保存'))
                elif self.configuration_pending:
                    self.queue('stop');self.configuration_pending['stage']='restarting';self.configuration_note.setText('正在更新后台并重新连接…')
    def quit_gateway(self):
        if not self.fresh():self.close_ui();return
        if self.pending_preferences:self.notice.setText('设置正在保存，请稍候再退出');return
        if self.configuration_pending:self.notice.setText('配置正在应用，请稍候再退出');return
        if self.lifecycle:self.notice.setText('Snow 操作正在进行，请稍候再退出');return
        preferences=self.state.get('preferences',{})
        if preferences.get('available',{}).get('snow') and preferences.get('enabled',{}).get('qq'):
            value=self.state.get('preferences',{})
            self.restore_preferences={'retry_seconds':value.get('retry_seconds',30),'enabled':dict(value.get('enabled',{}))}
            self.begin_snow_operation('quit');return
        self.queue('stop');self.await_shutdown=True;self.notice.setText('正在排空消息并停止网关…')
    def widget_state(self,widget):
        if isinstance(widget,QAction):return {'name':widget.objectName(),'type':'QAction','text':widget.text(),'enabled':widget.isEnabled(),'visible':widget.isVisible(),'children':[]}
        value={'name':widget.objectName(),'type':type(widget).__name__,'enabled':widget.isEnabled(),'visible':widget.isVisible(),
               'bounds':{'x':widget.x(),'y':widget.y(),'width':widget.width(),'height':widget.height()},'children':[]}
        if isinstance(widget,(QLabel,QPushButton,QCheckBox,QLineEdit)):
            secret=isinstance(widget,QLineEdit) and (widget.property('secret') or widget.echoMode()!=QLineEdit.EchoMode.Normal)
            value['text']='••••' if secret and widget.text() else widget.text()
        if isinstance(widget,QCheckBox):value['checked']=widget.isChecked()
        if isinstance(widget,QComboBox):value.update(text=widget.currentText(),selected=widget.currentText(),items=[widget.itemText(i) for i in range(widget.count())])
        if isinstance(widget,QTableWidget):
            value.update(headers=[widget.horizontalHeaderItem(i).text() for i in range(widget.columnCount())],
                rows=[[widget.item(r,c).text() if widget.item(r,c) else '' for c in range(widget.columnCount())] for r in range(widget.rowCount())])
        for child in widget.children():
            if isinstance(child,(QWidget,QAction)):value['children'].append(self.widget_state(child))
        return value
    def command(self,method,params):
        if not isinstance(params,dict):raise ValueError('invalid_request')
        self.audit(method)
        if method=='ping':return {'app':'PhoeyainCli','ui_pid':os.getpid(),'framework':'PySide6 / Qt','version':'0.2.0','attach_only':self.attach_only,'pipe_protocol':1}
        if method=='status':self.tick();return {'worker':self.state,'snow':self.state.get('components',{}).get('snow',{}),'fresh':self.fresh(),'attach_only':self.attach_only,'security':self.health(),'wechat_profile':self.profiles()}
        if method=='theme.reload':apply_theme(QApplication.instance());return {'reloaded':True}
        if method=='ui.view':return self.show_page(params.get('page'))
        if method=='ui.snapshot':return self.widget_state(self)
        if method=='ui.render':
            directory=(self.root if frozen() else APP_ROOT)/'artifacts';directory.mkdir(exist_ok=True);path=directory/'ui-preview.png'
            revealed=[f for f in self.settings_editor.fields.values() if isinstance(f,QLineEdit) and f.property('secret') and f.echoMode()==QLineEdit.EchoMode.Normal]
            try:
                for field in revealed:field.setEchoMode(QLineEdit.EchoMode.Password)
                self.grab().save(str(path))
            finally:
                for field in revealed:field.setEchoMode(QLineEdit.EchoMode.Normal)
            return {'path':str(path)}
        if method=='ui.show':self.show_window();return {'visible':self.isVisible()}
        if method=='ui.hide':self.hide();return {'visible':False}
        if method=='ui.close':self.close();return {'visible':self.isVisible()}
        if method=='ui.detach':
            # Only a legacy observer can detach from another process. An embedded
            # runtime stays in the tray until explicitly exited.
            if not self.worker and self.state.get('pid')!=os.getpid():QTimer.singleShot(250,self.close_ui)
            else:self.hide()
            return {'accepted':True}
        if method=='app.exit':QTimer.singleShot(250,self.quit_gateway);return {'accepted':True}
        if method=='settings.set':self.set_preferences(params);return {'accepted':True}
        if method=='connection.connect':self.connect_component(params.get('target'));return {'accepted':True}
        if method in {'snow.start','snow.stop'}:self.queue(method);return {'accepted':True}
        if method=='snow.restart':self.restart_snow();return {'accepted':True}
        if method=='snow.open':self.open_snow();return {'accepted':True}
        if method=='qq.accounts':self.refresh_accounts('qq');return {'items':self.state.get('qq_accounts',[]),'selected':self.state.get('selected_qq'),'refresh_requested':True}
        if method=='qq.select':return self.select_account('qq',params)
        if method=='wechat.accounts':self.refresh_accounts('wechat');return self.profiles()
        if method=='qq.lookup':return self.lookup_qq_channels(params.get('query'))
        if method=='wechat.lookup':return self.lookup_wechat_channels(params.get('query'))
        if method=='wechat.select':return self.select_account('wechat',params)
        if method=='server.get':return {'url':self.server_address.text()}
        if method=='server.set':return self.save_server(params.get('url'))
        if method=='server.test':self.test_server(params.get('url'));return {'accepted':True}
        if method=='configuration.save':return self.save_configuration(params.get('configuration'))
        if method=='startup.get':return self.startup_state
        if method=='startup.set':
            if type(params.get('enabled')) is not bool:raise ValueError('无效自启选项')
            self.startup_changed(params['enabled']);return {'accepted':True}
        raise ValueError('invalid_request')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--runtime-root',type=Path);parser.add_argument('--tray',action='store_true');parser.add_argument('--attach-only',action='store_true');args=parser.parse_args()
    private=read_json(installation_root()/'client.private.json')
    portable_path=(args.runtime_root/'PhoeyainCli.json') if args.runtime_root else installation_root()/'PhoeyainCli.json'
    portable=read_json(portable_path)
    root_hint=portable.get('runtime_root') or private.get('runtime_root')
    configured=Path(root_hint) if root_hint else default_runtime_root()
    configured=configured if configured.is_absolute() else installation_root()/configured
    root=(args.runtime_root or configured).resolve()
    root.mkdir(parents=True,exist_ok=True)
    from .portable_config import bind
    portable=bind(root,portable_path,legacy_root=bool(root_hint))
    from .connection_settings import point_snow_settings
    point_snow_settings(root)
    old_status=read_json(root/'data/gateway-status.json')
    if not process_alive(old_status.get('pid')) and portable['settings'].get('server_token'):
        from .connection_settings import write_settings
        write_settings(root,portable['settings'])
    attach_only=args.attach_only or (not args.runtime_root and private.get('attach_only',False))
    app=QApplication(sys.argv);app.setApplicationName('PhoeyainCli');app.setStyle('Fusion');app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(QIcon(str(APP_ICON)))
    apply_theme(app)
    instance=Instance(root)
    if not getattr(instance,'primary',True):
        if not args.tray:instance.activate()
        return 0
    window=Window(root,instance,attach_only)
    if not args.tray:window.show_window()
    if not args.tray and not attach_only and not (root/'desktop.local.toml').is_file():
        window.show_page('accounts');QTimer.singleShot(0,window.open_connection_settings)
    return app.exec()


if __name__=='__main__':sys.exit(main())
