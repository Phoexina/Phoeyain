"""Local search confirmation and a paginated list of explicitly selected channels."""
from PySide6.QtCore import QEvent,Qt,QTimer,Signal
from PySide6.QtWidgets import (QAbstractItemView,QComboBox,QHeaderView,QHBoxLayout,QLabel,
    QLineEdit,QPushButton,QSizePolicy,QTableWidget,QTableWidgetItem,QVBoxLayout,QWidget)


class ChannelNotice(QLabel):
    def setText(self,text):
        super().setText(text);self.setToolTip(text)


class WeChatChannels(QWidget):
    search=Signal(str)
    ROW_HEIGHT=28

    def __init__(self,parent=None,*,platform='wechat'):
        super().__init__(parent);self.platform=platform;self._rows=[];self.page=0;self.page_size=5
        self._fit_pending=False;self._rendering=False;self.apply_rows=None
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding)
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0);layout.setSpacing(4)
        line=QHBoxLayout();line.setSpacing(6)
        heading=QLabel('接入频道');heading.setProperty('role','row-title');line.addWidget(heading)
        self.query=QLineEdit();self.query.setObjectName(platform+'.channels.query')
        self.query.setPlaceholderText('输入 QQ 群号或个人 QQ 号' if platform=='qq' else '输入群名或联系人名称')
        self.find=QPushButton('查询' if platform=='qq' else '查找');self.find.clicked.connect(self.begin_search)
        self.query.returnPressed.connect(self.find.click);self.query.textEdited.connect(self.invalidate_results)
        line.addWidget(self.query,1);line.addWidget(self.find);layout.addLayout(line)

        self.result_box=QWidget();result_line=QHBoxLayout(self.result_box);result_line.setContentsMargins(0,0,0,0);result_line.setSpacing(6)
        self.matches=QComboBox();self.matches.setObjectName(platform+'.channels.matches');self.matches.setMinimumContentsLength(10)
        self.matches.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.matches.setPlaceholderText('查询结果' if platform=='qq' else '查找结果')
        self.matches.setAccessibleName('查询结果，确认后添加')
        self.add=QPushButton('添加');self.add.setObjectName(platform+'.channels.add');self.add.clicked.connect(self.add_match)
        result_line.addWidget(self.matches,1);result_line.addWidget(self.add);layout.addWidget(self.result_box)

        self.table=QTableWidget(0,3);self.table.setObjectName(platform+'.channels.selected')
        self.table.setHorizontalHeaderLabels(['名称','标识','类型']);self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setWordWrap(False);self.table.setShowGrid(False)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.table.verticalHeader().setDefaultSectionSize(self.ROW_HEIGHT)
        header=self.table.horizontalHeader();header.setMinimumSectionSize(55)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
        self.table.horizontalHeaderItem(2).setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        header.setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1,QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2,QHeaderView.ResizeMode.Fixed);self.table.setColumnWidth(2,64)
        row_area=header.sizeHint().height()+self.ROW_HEIGHT+2*self.table.frameWidth()
        self.table.setMinimumHeight(row_area);self.table.viewport().installEventFilter(self)
        layout.addWidget(self.table,1)

        footer=QHBoxLayout();footer.setSpacing(6)
        self.remove_button=QPushButton('移除');self.remove_button.setObjectName(platform+'.channels.remove')
        self.remove_button.clicked.connect(self.remove);footer.addWidget(self.remove_button)
        self.total=QLabel();self.total.setProperty('role','muted');footer.addWidget(self.total);footer.addStretch()
        self.previous=QPushButton('上一页');self.previous.setObjectName(platform+'.channels.previous')
        self.previous.clicked.connect(lambda:self.go_page(self.page-1))
        self.page_label=QLabel();self.page_label.setObjectName(platform+'.channels.page');self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_label.setMinimumWidth(55);self.page_label.setProperty('role','muted')
        self.next=QPushButton('下一页');self.next.setObjectName(platform+'.channels.next')
        self.next.clicked.connect(lambda:self.go_page(self.page+1))
        footer.addWidget(self.previous);footer.addWidget(self.page_label);footer.addWidget(self.next);layout.addLayout(footer)
        self.note=ChannelNotice();self.note.setText('');self.note.setObjectName(platform+'.channels.note')
        self.note.setProperty('role','muted')
        self.note.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.note.setFixedHeight(self.note.fontMetrics().height());layout.addWidget(self.note)
        self.table.itemSelectionChanged.connect(lambda:self.remove_button.setEnabled(bool(self.table.selectedItems())))
        self.results([]);self.render_page()

    @staticmethod
    def caption(row):
        name=row.get('name') or row['id']
        return (name+' · ' if name!=row['id'] else '')+row['id']+(' · 群聊' if row['kind']=='group' else ' · 私聊')

    def begin_search(self):
        self.results([]);self.search.emit(self.query.text())

    def invalidate_results(self):
        self.results([]);self.note.clear()

    def results(self,items):
        self.matches.clear()
        for row in items:
            self.matches.addItem(self.caption(row),dict(row))
            self.matches.setItemData(self.matches.count()-1,row['id'],Qt.ItemDataRole.ToolTipRole)
        self.matches.setCurrentIndex(0 if items else -1)
        self.add.setEnabled(bool(items));self.matches.setEnabled(bool(items))

    def add_row(self,row,*,reveal=False):
        key=(row['kind'],row['id'])
        index=next((i for i,item in enumerate(self._rows) if (item['kind'],item['id'])==key),len(self._rows))
        if index==len(self._rows):self._rows.append(dict(row))
        else:self._rows[index]=dict(row)
        if reveal:self.page=index//self.page_size
        self.render_page()
        if reveal:self.table.selectRow(index%self.page_size)

    def add_match(self):
        row=self.matches.currentData()
        if row:
            rows=self.rows()
            index=next((i for i,item in enumerate(rows) if (item['kind'],item['id'])==(row['kind'],row['id'])),len(rows))
            rows[index:index+1]=[row]
            if self.commit_rows(rows):self.add_row(row,reveal=True)

    def commit_rows(self,rows):
        try:
            text=self.apply_rows(rows) if self.apply_rows else '名单已更新。'
        except (OSError,ValueError) as exc:
            self.note.setText(str(exc) if isinstance(exc,ValueError) else '未能保存频道名单。');return False
        self.note.setText(text)
        return True

    def clear(self):
        self._rows=[];self.page=0;self.query.clear();self.results([]);self.render_page()

    def rows(self):return [dict(row) for row in self._rows]

    def update_names(self,names):
        changed=False
        for row in self._rows:
            name=names.get(row['id'])
            if isinstance(name,str) and name and row.get('name')!=name:
                row['name']=name;changed=True
        if changed:self.render_page()

    @property
    def page_count(self):return max(1,(len(self._rows)+self.page_size-1)//self.page_size)

    def go_page(self,page):
        self.page=max(0,min(page,self.page_count-1));self.render_page()

    def remove(self):
        row=self.table.currentRow()
        if row<0:return
        index=self.page*self.page_size+row
        if index>=len(self._rows):return
        rows=self.rows();rows.pop(index)
        if self.commit_rows(rows):self._rows=rows;self.render_page()

    def render_page(self):
        if self._rendering:return
        self._rendering=True
        try:
            self.page=max(0,min(self.page,self.page_count-1));start=self.page*self.page_size
            visible=self._rows[start:start+self.page_size]
            self.table.setRowCount(len(visible))
            for index,row in enumerate(visible):
                for col,text in enumerate((row.get('name') or row['id'],row['id'],'群聊' if row['kind']=='group' else '私聊')):
                    item=QTableWidgetItem(text);item.setToolTip(text)
                    if col==2:item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.table.setItem(index,col,item)
            self.table.clearSelection();self.table.setCurrentCell(-1,-1)
            self.total.setText(f'共 {len(self._rows)} 项')
            self.page_label.setText(f'{self.page+1} / {self.page_count}')
            self.page_label.setToolTip(f'每页 {self.page_size} 项，随表格高度调整')
            self.previous.setEnabled(self.page>0);self.next.setEnabled(self.page+1<self.page_count)
            self.remove_button.setEnabled(False)
        finally:self._rendering=False

    def eventFilter(self,source,event):
        if source is self.table.viewport() and event.type()==QEvent.Type.Resize and not self._fit_pending:
            self._fit_pending=True;QTimer.singleShot(0,self.fit_page)
        return super().eventFilter(source,event)

    def fit_page(self):
        self._fit_pending=False;capacity=max(1,self.table.viewport().height()//self.ROW_HEIGHT)
        if capacity!=self.page_size:
            selected=self.table.currentRow() if self.table.selectedItems() else -1
            anchor=self.page*self.page_size+max(0,selected)
            self.page_size=capacity;self.page=anchor//capacity;self.render_page()
            if selected>=0:self.table.selectRow(anchor%capacity)


class QQChannels(WeChatChannels):
    def __init__(self,parent=None):super().__init__(parent,platform='qq')
