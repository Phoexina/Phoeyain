"""Fail-closed, account-bound channel consent. Never publish the local catalog."""
import json
from pathlib import Path
import re


def channel_ids(value,platform,kind='group'):
    if isinstance(value,str):value=re.split(r'[\s,，;；]+',value)
    if not isinstance(value,list):raise ValueError('频道选择格式无效')
    if len(value)>1000:raise ValueError('接入频道过多')
    pattern=r'[1-9][0-9]{4,11}' if platform=='qq' else (r'[1-9][0-9]{3,30}@chatroom' if kind=='group' else r'[A-Za-z0-9_-]{1,128}')
    if any(not isinstance(v,str) or not re.fullmatch(pattern,v) for v in value if v):raise ValueError('频道标识无效')
    return list(dict.fromkeys(v for v in value if v))


class ChannelPolicy:
    def __init__(self,root,settings_file=None):
        from phoeyain_cli.portable_config import path
        self.path=Path(settings_file) if settings_file else path(root) or Path(root)/'PhoeyainCli.json'
    def settings(self):
        try:
            value=json.loads(self.path.read_text(encoding='utf-8-sig'))['settings']
            return value if isinstance(value,dict) else {}
        except (OSError,ValueError,KeyError,TypeError):return {}
    def ids(self,platform,account,kind=None):
        if kind not in (None,'group','private'):return []
        values=self.settings();identity='qq_id' if platform=='qq' else 'wechat_id'
        if platform not in ('qq','wechat') or not account or str(values.get(identity,''))!=str(account):return []
        try:
            group=channel_ids(values.get('qq_channels' if platform=='qq' else 'wechat_groups',[]),platform)
            private=channel_ids(values.get('qq_contacts' if platform=='qq' else 'wechat_contacts',[]),platform,'private')
            return group if kind=='group' else private if kind=='private' else group+private
        except ValueError:return []
    def allows(self,platform,account,channel,kind='group'):
        return kind in ('group','private') and str(channel) in self.ids(platform,account,kind)
