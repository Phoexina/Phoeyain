"""Password visibility is local UI state; diagnostics always redact the value."""
from pathlib import Path
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QLineEdit


class PasswordEdit(QLineEdit):
    def __init__(self,parent=None,*,noun='密码'):
        super().__init__(parent);self.noun=noun;self.setProperty('secret',True)
        self.setEchoMode(QLineEdit.EchoMode.Password)
        self.visibility=self.addAction(QIcon(),QLineEdit.ActionPosition.TrailingPosition)
        self.visibility.setCheckable(True);self.visibility.toggled.connect(self.set_revealed)
        self.set_revealed(False)

    def set_revealed(self,revealed):
        self.setEchoMode(QLineEdit.EchoMode.Normal if revealed else QLineEdit.EchoMode.Password)
        icon=Path(__file__).with_name('assets')/('eye-off.svg' if revealed else 'eye.svg')
        self.visibility.setIcon(QIcon(str(icon)))
        text=('隐藏' if revealed else '显示')+self.noun
        self.visibility.setText(text);self.visibility.setToolTip(text)

    def hide_secret(self):self.visibility.setChecked(False)

    def hideEvent(self,event):
        self.hide_secret();super().hideEvent(event)
