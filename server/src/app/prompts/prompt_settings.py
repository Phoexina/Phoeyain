"""Editable prompt text and formatting with fixed, named template variables."""

from hashlib import sha256
import json
from string import Formatter

from app.core.security import ConflictError


PREFIX = 'prompt.override.'


def prompt_snapshot(repo):
    if repo is None:
        return None
    with repo._connect() as db:
        return {key: json.loads(value) for key, value in db.execute(
            'SELECT key,value FROM settings WHERE key GLOB ?', (PREFIX + '*',))}


class Prompt(str):
    def __new__(cls, key, default, *, template=False):
        value = super().__new__(cls, default)
        value.key = key
        value.fields = tuple(dict.fromkeys(value._fields(default))) if template else ()
        return value

    def __getnewargs_ex__(self):
        return (self.key, str(self)), {'template': bool(self.fields)}

    @staticmethod
    def _fields(text):
        for _, field, spec, conversion in Formatter().parse(text):
            if field is not None:
                if not field.isidentifier() or spec or conversion:
                    raise ValueError('占位符只能使用原有名称，格式为 {name}')
                yield field

    @property
    def setting_key(self):
        return PREFIX + self.key

    def read(self, repo=None):
        if isinstance(repo, dict):
            return repo.get(self.setting_key, str(self))
        return repo.get_setting(self.setting_key, str(self)) if repo is not None else str(self)

    def render(self, repo=None, **variables):
        return self.read(repo).format(**variables) if self.fields else self.read(repo)

    def editor(self, repo):
        text = self.read(repo)
        return {'id': self.key, 'text': text, 'fields': list(self.fields),
                'customized': text != self, 'etag': sha256(text.encode()).hexdigest()}

    def save(self, repo, text, etag, now):
        if text is not None:
            if not text.strip() or len(text) > 32000:
                raise ValueError('提示词须为 1 至 32000 字')
            if self.fields:
                try:
                    fields = set(self._fields(text))
                except ValueError as error:
                    raise ValueError('占位符格式无效。普通花括号请成对写成 {{ 和 }}。') from error
                if fields != set(self.fields):
                    raise ValueError('请保留原有占位符：' + '、'.join('{' + field + '}' for field in self.fields))
        with repo._lock, repo._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            current = self.editor(repo)
            if etag != current['etag']:
                raise ConflictError('提示词已被修改，请刷新后再试。')
            if text is None or text == self:
                db.execute('DELETE FROM settings WHERE key=?', (self.setting_key,))
            else:
                repo.set_setting(self.setting_key, text, db)
            repo.audit(db, 'prompt.updated', {'id': self.key, 'reset': text is None or text == self}, now)
        return self.editor(repo)
