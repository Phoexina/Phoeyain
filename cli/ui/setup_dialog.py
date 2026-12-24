"""First-use connection settings, with local client paths and masked secrets."""
import os
from pathlib import Path
import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox,QComboBox,QDialog,QDialogButtonBox,QFileDialog,QFormLayout,
    QHBoxLayout,QLabel,QLineEdit,QPlainTextEdit,QPushButton,QSizePolicy,QTabWidget,QVBoxLayout,QWidget)
from bridge.connection_settings import load_settings,write_settings


class SettingsEditor(QWidget):
    def __init__(self,root,parent=None):
        super().__init__(parent);self.root=Path(root);self.fields={};self.client_layouts={}
        self.original=load_settings(root);self._qq_channel_account=self.original.get('qq_id','');layout=QVBoxLayout(self);layout.setSpacing(12)
        tabs=QTabWidget();self.tabs=tabs;layout.addWidget(tabs,1)
        server=QWidget();form=QFormLayout(server);form.setSpacing(10);self.forms={'server':form}
        form.addRow('服务端地址',self.text('server_url','wss://你的服务端地址'))
        form.addRow('访问令牌',self.text('server_token','服务端配置的访问令牌',secret=True));tabs.addTab(server,'服务端')
        qq,form=self.client_page(tabs,'QQ','qq_enabled','启用 QQ 接入')
        self.forms['qq']=form
        self.internal('qq_id')
        form.addRow('SnowLuma 目录',self.path('snow_directory',folder=True))
        self.snow_accounts=QComboBox(self);self.snow_accounts.hide();self.snow_accounts.setObjectName('setup.snow_accounts')
        self.snow_accounts.currentIndexChanged.connect(self.select_snow_account)
        self.snow_password_row=self.path_password();form.addRow('管理密码',self.snow_password_row)
        self.snow_password_label=form.labelForField(self.snow_password_row)
        self.internal('snow_api');self.internal('qq_config');self.internal('qq_url')
        self.snow_endpoints=QLabel();self.snow_endpoints.setObjectName('qq.endpoints');self.snow_endpoints.setProperty('role','muted')
        self.snow_endpoints.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.snow_endpoints.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.fields['qq_config'].editingFinished.connect(self.import_snow)
        self.fields['snow_directory'].editingFinished.connect(self.discover_snow)
        self.fields['qq_id'].editingFinished.connect(self.match_snow_account)
        from .channel_picker import QQChannels
        self.qq_channels=QQChannels();self.client_layouts['qq'].addWidget(self.qq_channels,1)
        wx,form=self.client_page(tabs,'微信','wechat_enabled','启用微信接入')
        self.forms['wechat']=form
        self.wechat_fallback={}
        for key,title in [('wechat_exe','微信程序'),('wechat_root','资料根目录')]:
            container=self.path(key,folder=key=='wechat_root',filter='微信程序 (Weixin.exe)');form.addRow(title,container);self.wechat_fallback[key]=container
        self.internal('wechat_account');self.internal('wechat_id');self.internal('wechat_groups')
        from .channel_picker import WeChatChannels
        self.wechat_channels=WeChatChannels();self._channel_account=self.original.get('wechat_id','')
        self.client_layouts['wechat'].addWidget(self.wechat_channels,1)
        self.fields['wechat_root'].editingFinished.connect(self.refresh_wechat_accounts)
        self._auto_bot=''
        for key,field in self.fields.items():
            value=self.original.get(key,'')
            if isinstance(field,QCheckBox):field.setChecked(bool(value))
            elif isinstance(field,QComboBox):field.setEditText(value)
            elif isinstance(field,QPlainTextEdit):field.setPlainText('\n'.join(value) if isinstance(value,list) else value)
            else:field.setText(value)
        for kind,key in [('group','qq_channels'),('private','qq_contacts')]:
            for uid in self.original.get(key,[]):self.qq_channels.add_row({'id':uid,'name':self.original.get('qq_channel_names',{}).get(kind+':'+uid,uid),'kind':kind})
        names=self.original.get('wechat_channel_names',{})
        from bridge.channel_policy import channel_ids
        for kind,ids in [('group',channel_ids(self.original.get('wechat_groups',''),'wechat')),('private',self.original.get('wechat_contacts',[]))]:
            for uid in ids:self.wechat_channels.add_row({'id':uid,'name':names.get(uid,uid),'kind':kind})
        self.update_wechat_paths()
        self.error=QLabel();self.error.setWordWrap(True);self.error.setProperty('role','notice');layout.addWidget(self.error)
        if self.fields['snow_directory'].text():
            # Explicit overrides saved by older versions remain valid; directory
            # discovery is a default, not permission to replace a chosen file.
            overrides={key:self.original.get(key,'') for key in ('qq_config',)}
            self.discover_snow()
            for key,path in overrides.items():
                if path and Path(path).is_file():self.fields[key].setText(path)
            if any(overrides.values()):self.import_snow()
            for key in ('snow_directory','snow_api','qq_config','qq_url','qq_id'):
                self.original[key]=self.fields[key].text()
        for key in ('snow_api','qq_url'):self.fields[key].textChanged.connect(self.update_endpoints)
        self.update_endpoints()

    def internal(self,key):
        field=self.text(key);field.setParent(self);field.hide();return field

    def update_endpoints(self):
        self.snow_endpoints.setText('管理：'+(self.fields['snow_api'].text() or '未读取')+'  ·  QQ：'+(self.fields['qq_url'].text() or '未读取'))
        self.snow_endpoints.setToolTip(self.snow_endpoints.text())

    def path_password(self):
        return self.text('snow_password','首次填写后保存，之后自动登录',secret=True)

    def discover_snow(self):
        from bridge.snow_config import discover
        path=self.fields['snow_directory'].text().strip()
        if not path:return
        try:
            result=discover(path,self.fields['qq_id'].text().strip())
            self.fields['snow_directory'].setText(result['snow_directory'])
            self.fields['snow_api'].setText(result['snow_api'])
            self.snow_accounts.blockSignals(True);self.snow_accounts.clear();chosen=-1
            for row in result['accounts']:
                self.snow_accounts.addItem(row['qq_id'],row['path'])
                if row['qq_id']==result['selected']:chosen=self.snow_accounts.count()-1
            self.snow_accounts.setCurrentIndex(chosen);self.snow_accounts.blockSignals(False)
            self.fields['qq_config'].clear();self.fields['qq_url'].clear()
            if chosen>=0:self.select_snow_account(chosen)
            else:self.fields['qq_id'].clear()
            self.error.setText('；'.join(result['warnings']))
        except ValueError as exc:
            # A previous installation's paths must never remain active on a bad selection.
            for key in ('qq_config','qq_url','snow_api'):self.fields[key].clear()
            self.snow_accounts.clear();self.error.setText(str(exc))

    def select_snow_account(self,index):
        path=self.snow_accounts.itemData(index)
        if not path:return
        from bridge.snow_config import onebot
        try:
            info=onebot(path)
            for name,value in info.items():
                if name in self.fields:self.fields[name].setText(value)
            self.qq_identity(info.get('qq_id',self.fields['qq_id'].text()))
            self.error.clear()
        except ValueError as exc:self.error.setText(str(exc))

    def qq_identity(self,identity):
        if self._qq_channel_account and self._qq_channel_account!=identity:
            self.qq_channels.clear()
        self._qq_channel_account=identity;self.fields['qq_id'].setText(identity)

    def match_snow_account(self):
        index=self.snow_accounts.findText(self.fields['qq_id'].text().strip())
        if index>=0:self.snow_accounts.setCurrentIndex(index)

    def readonly(self,key):
        field=self.text(key);field.setReadOnly(True);field.setToolTip('从导入的 Snow 配置读取');return field

    def import_snow(self):
        from bridge.snow_config import onebot
        try:
            for key,reader in [('qq_config',onebot)]:
                path=self.fields[key].text().strip()
                if path:
                    for name,value in reader(path).items():
                        if name in self.fields:self.fields[name].setText(value)
            self.error.clear()
        except ValueError as exc:self.error.setText(str(exc))

    def client_page(self,tabs,title,key,caption):
        page=QWidget();layout=QVBoxLayout(page);layout.setContentsMargins(0,2,0,0);layout.setSpacing(10)
        self.client_layouts[key.removesuffix('_enabled')]=layout
        enabled=QCheckBox(self);enabled.setObjectName('setup.'+key);self.fields[key]=enabled;enabled.hide()
        body=QWidget();form=QFormLayout(body);form.setContentsMargins(0,0,0,0);form.setSpacing(8)
        layout.addWidget(body);tabs.addTab(page,title)
        return page,form

    def text(self,key,placeholder='',secret=False):
        if secret:
            from .password_edit import PasswordEdit
            field=PasswordEdit(noun='令牌' if key.endswith('token') else '密码')
        else:field=QLineEdit()
        field.setObjectName('setup.'+key);field.setPlaceholderText(placeholder)
        if secret:field.visibility.setObjectName('setup.'+key+'.visibility')
        self.fields[key]=field;return field

    def path(self,key,*,folder=False,filter='所有文件 (*)'):
        container=QWidget();layout=QHBoxLayout(container);layout.setContentsMargins(0,0,0,0);layout.setSpacing(6)
        field=self.text(key,'选择本机目录' if folder else '选择本机文件');layout.addWidget(field,1)
        browse=QPushButton('浏览');browse.setFixedWidth(48)
        def choose():
            chosen=QFileDialog.getExistingDirectory(self,'选择目录',field.text()) if folder else QFileDialog.getOpenFileName(self,'选择文件',field.text(),filter)[0]
            if chosen:field.setText(chosen);field.editingFinished.emit()
        browse.clicked.connect(choose);layout.addWidget(browse);return container

    def refresh_wechat_accounts(self):
        self.update_wechat_paths()

    def update_wechat_paths(self):
        for key,container in self.wechat_fallback.items():
            value=self.fields[key].text().strip();valid=bool(value) and (Path(value).is_file() if key=='wechat_exe' else Path(value).is_dir())
            self.forms['wechat'].setRowVisible(container,not valid)

    def wechat_identity(self,account,identity):
        if self._channel_account and self._channel_account!=identity:
            self.wechat_channels.clear()
        self._channel_account=identity;self.fields['wechat_account'].setText(account);self.fields['wechat_id'].setText(identity)

    def infer_wechat_id(self,account):
        value=re.sub(r'_[A-Za-z0-9]{4}$','',account)
        field=self.fields.get('wechat_id')
        if field is not None and field.text() in {'',self._auto_bot}:field.setText(value)
        self._auto_bot=value

    def values(self):
        result=dict(self.original)
        for key,field in self.fields.items():
            if isinstance(field,QCheckBox):result[key]=field.isChecked()
            elif isinstance(field,QComboBox):result[key]=field.currentText()
            elif isinstance(field,QPlainTextEdit):result[key]=field.toPlainText()
            else:result[key]=field.text()
        from bridge.channel_policy import channel_ids
        qq_rows=self.qq_channels.rows()
        for kind,key in [('group','qq_channels'),('private','qq_contacts')]:result[key]=channel_ids([v['id'] for v in qq_rows if v['kind']==kind],'qq',kind)
        result['qq_channel_names']={v['kind']+':'+v['id']:v['name'] for v in qq_rows if v['name']!=v['id']}
        rows=self.wechat_channels.rows()
        result['wechat_groups']='\n'.join(v['id'] for v in rows if v['kind']=='group')
        result['wechat_contacts']=[v['id'] for v in rows if v['kind']=='private']
        result['wechat_channel_names']={v['id']:v['name'] for v in rows if v['name']!=v['id']}
        return result


class ConnectionDialog(QDialog):
    """Compatibility wrapper for older debug clients; main UI embeds the editor."""
    def __init__(self,root,parent=None,before_save=None):
        super().__init__(parent);self.root=Path(root);self.before_save=before_save;self.did_save=False
        self.setObjectName('connection.setup');self.setWindowTitle('连接设置');self.resize(560,450)
        layout=QVBoxLayout(self);self.editor=SettingsEditor(root,self);layout.addWidget(self.editor)
        self.fields=self.editor.fields;self.original=self.editor.original;self.error=self.editor.error
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save);buttons.rejected.connect(self.reject);layout.addWidget(buttons)

    def values(self):return self.editor.values()

    def save(self):
        try:
            values=self.values()
            if values==self.original and (self.root/'desktop.local.toml').is_file():self.accept();return
            if self.before_save is not None:self.before_save()
            write_settings(self.root,values);self.did_save=True;self.accept()
        except Exception as exc:
            self.error.setText(str(exc) if isinstance(exc,ValueError) else '设置未保存，请检查路径和目录写入权限')
