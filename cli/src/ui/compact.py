"""Compact desktop layout with explicit connection and account controls."""
from pathlib import Path
from PySide6.QtCore import Qt,QSize,QRectF
from PySide6.QtGui import QColor,QIcon,QPainter,QPen
from PySide6.QtWidgets import (QCheckBox,QComboBox,QDialog,QDialogButtonBox,QFormLayout,QFrame,
    QHBoxLayout,QLabel,QLayout,QLineEdit,QPlainTextEdit,QProgressBar,QPushButton,QScrollArea,QSizePolicy,QStackedWidget,QTabBar,
    QVBoxLayout,QWidget)

ASSETS=Path(__file__).with_name('assets')
COMPONENTS=('server','snow','qq','wechat')
TITLES={'server':'服务端','snow':'SnowLuma','qq':'QQ','wechat':'微信'}


class ConnectionSwitch(QCheckBox):
    """A compact, keyboard-accessible checkbox painted as a two-state switch."""
    def __init__(self,parent=None):
        super().__init__(parent);self.setFixedSize(34,22);self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggled.connect(self.update)
    def sizeHint(self):return QSize(34,22)
    def hitButton(self,pos):return self.rect().contains(pos)
    def paintEvent(self,event):
        painter=QPainter(self);painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():painter.setOpacity(.38)
        painter.setPen(Qt.PenStyle.NoPen);painter.setBrush(QColor('#626fa8' if self.isChecked() else '#c4c9d2'))
        painter.drawRoundedRect(QRectF(2,3,30,16),8,8)
        painter.setBrush(QColor('#ffffff'));painter.drawEllipse(QRectF(18 if self.isChecked() else 4,5,12,12))
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush);painter.setPen(QPen(QColor('#6674af'),1,Qt.PenStyle.DotLine))
            painter.drawRoundedRect(QRectF(.5,.5,33,21),10,10)


class CompactLayout:
    def build(self):
        self.rows={};self.account_refresh={};self.detail_windows=[]
        self._notice_text='';self._notice_since=0
        page=self.named(QWidget(),'page');self.setCentralWidget(page)
        root=QVBoxLayout(page);root.setContentsMargins(14,10,14,10);root.setSpacing(6)

        top=QHBoxLayout();top.setSpacing(12)
        self.tabs=self.named(QTabBar(),'navigation');self.tabs.setExpanding(False);self.tabs.setDrawBase(False)
        self.tabs.setUsesScrollButtons(False);self.tabs.setElideMode(Qt.TextElideMode.ElideNone)
        self.tabs.setSizePolicy(QSizePolicy.Policy.Minimum,QSizePolicy.Policy.Fixed)
        for title in ('连接','QQ','微信'):self.tabs.addTab(title)
        self.tabs.setAccessibleName('页面');top.addWidget(self.tabs);top.addStretch();root.addLayout(top)

        self.pages=self.named(QStackedWidget(),'pages');self.pages.addWidget(self._connections_page())
        self._settings_pages()
        self.tabs.currentChanged.connect(self.pages.setCurrentIndex);root.addWidget(self.pages,1)

        actions=QHBoxLayout();actions.setContentsMargins(0,8,0,0);actions.setSpacing(10)
        self.connection_options=self._connection_options();actions.addWidget(self.connection_options)
        self.tabs.currentChanged.connect(lambda index:self.connection_options.setVisible(index==0))
        self.configuration_note=self.label('','muted','configuration.status')
        self.configuration_note.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);actions.addWidget(self.configuration_note,1)
        self.settings_actions=self.named(QFrame(),'settings.actions');self.settings_actions.setProperty('role','settings-footer')
        self.settings_actions.setLayout(actions);root.addWidget(self.settings_actions)
        self.notice=self.label('','notice','operation.notice');self.notice.setWordWrap(True);self.notice.hide();root.addWidget(self.notice)
        self.notice.setText(self.settings_editor.error.text());self.settings_editor.error=self.notice

    def _settings_pages(self):
        from .setup_dialog import SettingsEditor
        self.settings_editor=SettingsEditor(self.root,self);self.settings_editor.hide()
        editor=self.settings_editor
        for form in editor.forms.values():
            form.setContentsMargins(0,2,0,0);form.setHorizontalSpacing(12);form.setVerticalSpacing(6)
        def search(query):
            try:self.lookup_wechat_channels(query)
            except ValueError as exc:editor.wechat_channels.note.setText(str(exc))
        editor.wechat_channels.search.connect(search)
        editor.wechat_channels.apply_rows=lambda rows:self.save_channel_rows('wechat',rows)
        def qq_search(query):
            try:self.lookup_qq_channels(query)
            except ValueError as exc:editor.qq_channels.note.setText(str(exc))
        editor.qq_channels.search.connect(qq_search)
        editor.qq_channels.apply_rows=lambda rows:self.save_channel_rows('qq',rows)
        server=editor.tabs.widget(0);editor.tabs.removeTab(0);server.setObjectName('server.settings')
        self.connection_sections['server'].addWidget(server);server.show()
        for key in ('qq','wechat'):
            page=editor.tabs.widget(0);editor.tabs.removeTab(0);page.setObjectName('page.'+key);self.pages.addWidget(page)
            editor.client_layouts[key].setSpacing(6)
        self.server_address=editor.fields['server_url'];self.server_address.setObjectName('server.address')
        server_form=editor.forms['server'];server_form.labelForField(self.server_address).setText('地址')
        snow_settings=self.named(QWidget(),'snow.settings.panel')
        self.snow_form=QFormLayout(snow_settings);self.snow_form.setObjectName('snow.settings')
        self.snow_form.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        for title in ('目录','管理密码'):
            extracted=editor.forms['qq'].takeRow(0);field=extracted.fieldItem.widget()
            if extracted.labelItem:extracted.labelItem.widget().deleteLater()
            self.snow_form.addRow(title,field);field.show()
        editor.snow_password_label=self.snow_form.labelForField(editor.snow_password_row)
        self.snow_form.addRow(editor.snow_endpoints);editor.snow_endpoints.show()
        self.connection_sections['qq'].addWidget(snow_settings)
        editor.fields['snow_directory'].editingFinished.connect(self.refresh_qq_choices)

        for form in [*editor.forms.values(),self.snow_form]:self._style_form(form)

    def refresh_qq_choices(self):
        self.versions.pop('qq',None)
        if hasattr(self,'configured_accounts'):self.configured_accounts.pop('qq',None)
        self.populate('qq',self.state.get('qq_accounts',[]),self.settings_editor.fields['qq_id'].text(),None)

    def _connections_page(self):
        scroll=self.named(QScrollArea(),'connections.scroll')
        scroll.setProperty('role','connection-surface')
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page=self.named(QWidget(),'page.connections');layout=QVBoxLayout(page)
        page.setProperty('role','connection-surface')
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        layout.setContentsMargins(0,2,0,0);layout.setSpacing(7)
        self.connection_cards={};self.connection_sections={}
        for key in ('server','qq','wechat'):
            card=self.named(QFrame(),key+'.section');card.setProperty('role','connection-card')
            body=QVBoxLayout(card);body.setContentsMargins(10,6,10,6);body.setSpacing(5)
            body.addWidget(self._connection_row(key))
            if key=='qq':body.addWidget(self._connection_row('snow'))
            self.connection_cards[key]=card;self.connection_sections[key]=body;layout.addWidget(card)
        layout.addWidget(self._memory_card())
        layout.addStretch()
        scroll.setWidget(page)
        return scroll

    def _memory_card(self):
        card = self.named(QFrame(), 'memory.section')
        card.setProperty('role', 'connection-card')
        row = QHBoxLayout(card)
        row.setContentsMargins(10, 6, 10, 6)
        row.setSpacing(20)
        self.memory_metrics = {}
        for key, title, detail in (
            ('physical', '物理内存', '当前已用物理内存与系统可用的物理内存总量'),
            ('commit', '提交内存', 'Windows 已提交量与上限；使用率达到 80% 和 90% 时提醒'),
        ):
            column = QVBoxLayout()
            column.setSpacing(4)
            header = QHBoxLayout()
            header.addWidget(self.label(title, 'card-title', f'memory.{key}.title'))
            header.addStretch()
            value = self.label('—', 'muted', f'memory.{key}.value')
            header.addWidget(value)
            column.addLayout(header)
            bar = self.named(QProgressBar(), f'memory.{key}.bar')
            bar.setProperty('role', 'memory-meter')
            bar.setAccessibleName(title)
            bar.setTextVisible(False)
            bar.setFixedHeight(5)
            bar.setValue(0)
            bar.setToolTip(detail)
            value.setToolTip(detail)
            column.addWidget(bar)
            row.addLayout(column, 1)
            self.memory_metrics[key] = value, bar
        return card

    def _connection_row(self,key):
        has_account = key in ('qq','wechat')
        row=self.named(QWidget(),key+'.status.row');row.setFixedHeight(30 if has_account else 28)
        line=QHBoxLayout(row);line.setContentsMargins(14 if key=='snow' else 0,0,0,0);line.setSpacing(8)
        title=self.label(TITLES[key],'muted' if key=='snow' else 'card-title',key+'.title')
        line.addWidget(title)
        if key=='server':
            self.server_note=self.label('','muted','server.config.note');line.addWidget(self.server_note)
        if has_account:
            title.setFixedWidth(64)
            line.addWidget(self._connection_account(key),1)
        else:
            line.addStretch()
        phase=self.label('● 等待连接','status',key+'.phase');phase.setFixedWidth(88);self.phases[key]=phase;line.addWidget(phase)
        controls=QWidget();controls.setFixedWidth(146);actions=QHBoxLayout(controls);actions.setContentsMargins(0,0,0,0);actions.setSpacing(5)
        if key in {'qq','wechat'}:
            switch=self.named(ConnectionSwitch(),key+'.enabled');switch.setAccessibleName(TITLES[key]+'启用')
            switch.setToolTip('启用 QQ 接入，并随网关管理 Snow' if key=='qq' else '启用微信连接')
            switch.toggled.connect(self.preferences_changed);self.enabled[key]=switch;actions.addWidget(switch);actions.addStretch()
            primary=self.button(key+'.connect','重连',lambda k=key:self.connect_component(k));primary.setFixedWidth(62)
            self.buttons[key]=primary;actions.addWidget(primary)
        elif key=='snow':
            self.snow_restart=self.button('snow.restart','重启',self.restart_snow);self.snow_restart.setFixedWidth(42);actions.addWidget(self.snow_restart)
            primary=self.button('snow.open','管理页',self.open_snow);primary.setFixedWidth(50);self.buttons[key]=primary;actions.addWidget(primary)
            self.snow_apply=self.button('snow.apply','应用',self.apply_snow);self.snow_apply.setFixedWidth(44);actions.addWidget(self.snow_apply)
        else:
            actions.addStretch();self.server_test_button=self.button('server.test','测试连接',self.test_server)
            self.server_test_button.setFixedWidth(72);actions.addWidget(self.server_test_button)
            self.server_apply=self.button('server.apply','应用',self.apply_server);self.server_apply.setFixedWidth(54);actions.addWidget(self.server_apply)
        line.addWidget(controls);self.rows[key]=row;return row

    def _connection_account(self,key):
        container=QWidget();line=QHBoxLayout(container);line.setContentsMargins(0,0,0,0);line.setSpacing(6)
        picker=self.named(QComboBox(),key+'.account');picker.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon);picker.setMinimumContentsLength(10)
        picker.setAccessibleName(TITLES[key]+'账号')
        picker.setPlaceholderText('请选择 QQ 账号' if key=='qq' else '请选择微信账号')
        self.pickers[key]=picker;line.addWidget(picker,1)
        picker.currentIndexChanged.connect(lambda index:picker.setToolTip(
            picker.itemData(index,Qt.ItemDataRole.ToolTipRole) or '登录账号后刷新'))
        picker.activated.connect(lambda index:self.account_activated(key))
        refresh=self.button(key+'.accounts.refresh','',lambda:self.refresh_accounts(key));refresh.setIcon(QIcon(str(ASSETS/'refresh.svg')))
        refresh.setToolTip('刷新已登录账号');refresh.setAccessibleName('刷新'+TITLES[key]+'账号');refresh.setFixedWidth(28)
        self.account_refresh[key]=refresh;line.addWidget(refresh)
        return container

    def _connection_options(self):
        container=self.named(QWidget(),'connection.options');options=QHBoxLayout(container)
        options.setContentsMargins(0,0,0,0);options.setSpacing(6);options.addWidget(self.label('断线重试','muted'))
        self.retry=self.named(QComboBox(),'settings.retry_seconds');self.retry.setAccessibleName('自动重试间隔');self.retry.setFixedWidth(108)
        for seconds,label in [(30,'30 秒'),(60,'1 分钟'),(300,'5 分钟'),(1800,'30 分钟'),(3600,'1 小时'),(0,'不自动重试')]:self.retry.addItem(label,seconds)
        self.retry.currentIndexChanged.connect(self.preferences_changed);self.retry.setToolTip('所有启用的连接共用；启动或重新启用时先尝试一次')
        options.addWidget(self.retry);options.addSpacing(10)
        self.startup=self.named(QCheckBox('开机自启'),'settings.startup');self.startup.setAccessibleName('开机自启')
        self.startup.setToolTip('登录 Windows 后在托盘启动；关闭窗口仍在后台运行');self.startup.setEnabled(False)
        self.startup.toggled.connect(self.startup_changed);options.addWidget(self.startup)
        return container

    @staticmethod
    def _style_form(form):
        form.setContentsMargins(0,0,0,0);form.setHorizontalSpacing(10);form.setVerticalSpacing(6)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
        for index in range(form.rowCount()):
            label=form.itemAt(index,QFormLayout.ItemRole.LabelRole)
            if label and label.widget():
                label.widget().setFixedWidth(64);label.widget().setProperty('role','muted')

    def _picker_changed(self,key):
        picker=self.pickers[key]
        picker.setToolTip(picker.itemData(picker.currentIndex(),Qt.ItemDataRole.ToolTipRole) or '登录账号后刷新')
        if key=='qq':
            row=picker.currentData()
            if not row:return
            account=row.get('uin','');editor=self.settings_editor
            index=editor.snow_accounts.findText(account)
            if index>=0:editor.snow_accounts.setCurrentIndex(index)
            else:editor.qq_identity(account)
        elif key=='wechat':
            row=picker.currentData()
            if row:self.settings_editor.wechat_identity(row['account'],row.get('bot_id') or row['account'])

    def _divider(self):
        line=QFrame();line.setObjectName('divider');line.setFrameShape(QFrame.Shape.HLine);line.setFixedHeight(1);return line
    def show_page(self,name,focus=None):
        names={'connections':0,'server':0,'qq':1,'wechat':2,'accounts':1}
        if name not in names:raise ValueError('invalid_page')
        self.tabs.setCurrentIndex(names[name])
        if focus in self.pickers:self.pickers[focus].setFocus()
        return {'page':name}

    def _dialog(self,title,name):
        dialog=QDialog(self);dialog.setObjectName(name);dialog.setWindowTitle(title);dialog.setMinimumWidth(360);dialog.resize(410,250)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose);self.detail_windows.append(dialog)
        dialog.finished.connect(lambda:self.detail_windows.remove(dialog) if dialog in self.detail_windows else None)
        return dialog
    def show_connection_details(self,key):
        if key not in COMPONENTS:raise ValueError('invalid_connection')
        row=self.state.get('components',{}).get(key,{})
        dialog=self._dialog(TITLES[key]+'连接详情',key+'.details.dialog');layout=QVBoxLayout(dialog);layout.setSpacing(12)
        form=QFormLayout();form.addRow('状态',QLabel(self.phases[key].text()))
        if key=='qq':
            form.addRow('账号',QLabel(str(self.state.get('selected_qq','未知'))));form.addRow('进程 PID',QLabel(str(self.state.get('selected_qq_pid') or '未知')))
        elif key=='wechat':
            profile=self.profiles();form.addRow('配置资料',QLabel(profile.get('configured_account','未知')))
            if profile.get('selected')!=profile.get('configured_account'):form.addRow('待用资料',QLabel(profile.get('selected','未知')))
        layout.addLayout(form)
        description=row.get('error') or {'server':'与服务端建立统一消息连接。','snow':'管理服务与 QQ 消息接口独立检查。','qq':'通过 SnowLuma 接收、发送 QQ 消息。','wechat':'通过本地桥接读取消息并后台发送。'}[key]
        text=QPlainTextEdit(description);text.setReadOnly(True);text.setMinimumHeight(70);layout.addWidget(text)
        close=QDialogButtonBox(QDialogButtonBox.StandardButton.Close);close.rejected.connect(dialog.reject);layout.addWidget(close);dialog.open()
    def show_security_details(self):
        dialog=self._dialog('微信挂接提示','security.details.dialog');layout=QVBoxLayout(dialog);layout.setSpacing(12)
        message=self.health().get('message') or '目前未发现新的 Frida 相关检测记录。'
        body=QLabel(message);body.setWordWrap(True);layout.addWidget(body)
        note=QLabel('已有连接保持不变。账号选择可以保存，下一次连接前仍需核对身份和安全状态。\n网关不会修改 Defender 防护或恢复隔离文件。')
        note.setWordWrap(True);note.setProperty('role','muted');layout.addWidget(note);layout.addStretch()
        close=QDialogButtonBox(QDialogButtonBox.StandardButton.Close);close.rejected.connect(dialog.reject);layout.addWidget(close);dialog.open()

    def layout_tick(self,online,fresh,available):
        import time
        busy=bool(self.lifecycle or self.configuration_pending)
        if fresh and 'channel.filter.v1' not in self.state.get('capabilities',[]) and not self.configuration_pending:
            self.configuration_note.setText('旧后台：频道过滤尚未启用')
        elif self.configuration_note.text()=='旧后台：频道过滤尚未启用':self.configuration_note.clear()
        self.retry.setEnabled(not busy)
        self.snow_restart.setEnabled(bool(fresh and available.get('snow') and self.state.get('preferences',{}).get('enabled',{}).get('qq') and not busy))
        if busy:
            self.enabled['qq'].setEnabled(False);self.buttons['qq'].setEnabled(False);self.buttons['snow'].setEnabled(False)
        for apply in (self.server_apply,self.snow_apply):apply.setEnabled(not busy and not self.pending_preferences)
        self.server_address.setEnabled(not busy);self.server_test_button.setEnabled(not busy and 'server' not in self.settings_pending)
        for key,picker in self.pickers.items():
            picker.setEnabled(not busy);self.account_refresh[key].setEnabled(not busy)
        if self.configuration_pending:
            for switch in self.enabled.values():switch.setEnabled(False)
            for button in self.buttons.values():button.setEnabled(False)
        text=self.notice.text()
        if text!=self._notice_text:self._notice_since=time.monotonic();self._notice_text=text
        if text in {'操作已完成','设置已保存'} and time.monotonic()-self._notice_since>5:self.notice.clear();text=''
        self.notice.setVisible(bool(text))
