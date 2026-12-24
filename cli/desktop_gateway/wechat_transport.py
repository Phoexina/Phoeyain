"""WeChat 4.2 local DB reader and version-pinned native text sender; no UI input."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit


def wechat_version_profiles():
    from phoeyain_cli.runtime import BUNDLE_ROOT

    return json.loads((BUNDLE_ROOT/'phoeyain_cli/assets/wechat-profiles.json').read_text(encoding='utf-8'))


def sticker_images(row):
    """Use only the native sticker CDN; never treat arbitrary message links as images."""
    if row.get('type') not in {'动画表情','表情'}:return []
    try:
        emoji=ET.fromstring(row.get('content') or '').find('.//emoji')
        if emoji is None:return []
        url=emoji.get('cdnurl','')
        parsed=urlsplit(url)
        if (parsed.scheme not in {'http','https'} or parsed.hostname!='wxapp.tc.qq.com'
                or parsed.username or parsed.password or parsed.port not in {None,80,443}
                or len(url)>4096):return []
        return [{'url':parsed._replace(scheme='https',netloc='wxapp.tc.qq.com',fragment='').geturl()}]
    except (ET.ParseError,ValueError):return []


def system_notice(row):
    kind=row.get('native_type')
    if isinstance(kind,int) and kind&0xffffffff in {10000,10002}:return True
    if row.get('type')!='文件/链接/卡片':return False
    try:return ET.fromstring(row.get('content') or '').findtext('.//appmsg/type')=='62'
    except ET.ParseError:return False


def mention_targets(source,include_all=False):
    if isinstance(source,bytes) and source.startswith(b'\x28\xb5\x2f\xfd'):
        import zstandard
        try:source=zstandard.ZstdDecompressor().decompress(source,max_output_size=32000)
        except zstandard.ZstdError:return []
    if isinstance(source,bytes):source=source.decode('utf-8',errors='replace')
    if not isinstance(source,str) or len(source)>32000:return []
    try:
        root=ET.fromstring(source)
        return list(dict.fromkeys(v.strip() for v in (root.findtext('.//atuserlist') or '').split(',') if v.strip() and (include_all or v.strip()!='notify@all')))[:100]
    except ET.ParseError:return []


def message_body(row, source, bot_id):
    content=str(row.get('content') or '')
    kind=row.get('type')
    if kind in {'图片','动画表情','表情'}:
        content='[表情包：暂未取得图像，含义未知]' if kind!='图片' else '[图片：暂未取得图像]'
    elif kind=='语音':content='[语音：暂未转写]'
    elif kind in {'视频','文件'}:content='['+kind+']'
    elif content.lstrip().startswith('<'):
        try:
            root=ET.fromstring(content)
            title=root.findtext('.//appmsg/title')
            content='[分享或引用] '+title if title else '[消息附件]'
        except ET.ParseError:content='[消息附件]'
    mentioned=bot_id in mention_targets(source)
    return content[:8000],mentioned


def find_main_pid(executable):
    # Read the actual process command line; OCR/helper processes aren't the account host.
    command="[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); Get-CimInstance Win32_Process -Filter \"Name='Weixin.exe'\" | Select-Object ProcessId,ExecutablePath,CommandLine | ConvertTo-Json -Compress"
    raw=subprocess.check_output(['powershell','-NoProfile','-NonInteractive','-Command',command],stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if not raw.strip():raise RuntimeError('WeChat process query returned no account process')
    values=json.loads(raw.decode('utf-8-sig'))
    if isinstance(values,dict):values=[values]
    rows=[v for v in values or [] if str(v.get('ExecutablePath','')).casefold()==str(executable).casefold()
          and '--type=' not in (v.get('CommandLine') or '') and '--user-lib-dir' not in (v.get('CommandLine') or '')]
    if len(rows)!=1:raise RuntimeError('Expected one logged-in WeChat account process')
    return int(rows[0]['ProcessId'])


def build_reader(config, pid, work):
    from .vendor.replica_db import WeChatDB
    class Reader(WeChatDB):
        def _find_weixin_pids(self):return [pid]
        def _save_keys(self):pass  # Keep database keys only in process memory.
        def _stable_key_dirs(self):return []
        def _try_other_accounts(self):return False
        def _select_account_by_keys(self,candidates):return False
        def _shard_rows(self,tables,*args,**kwargs):
            rows=[]
            for connection,table in tables:
                mapping=dict(connection.execute('SELECT rowid,user_name FROM Name2Id'))
                shard=Path(connection.execute('PRAGMA database_list').fetchone()[2]).name
                for row in super()._shard_rows([(connection,table)],*args,**kwargs):
                    value=dict(row);value['_sender']=mapping.get(value['real_sender_id'],'');value['_shard']=shard
                    rows.append(value)
            return rows
        def _msg_row_to_dict(self,row):
            value=super()._msg_row_to_dict(row)
            value['native_type']=int(row['local_type'])
            value['sender_username']=row.get('_sender','')
            value['shard']=row['_shard']
            value['source']=row.get('source','')
            server_id = row.get('server_id')
            if type(server_id) is int and 0 < server_id < 2**64:
                value['wechat_server_id'] = str(server_id)
            prefix=value['sender_username']+':\n'
            if value['sender_username'] and isinstance(value['content'],str) and value['content'].startswith(prefix):
                value['content']=value['content'][len(prefix):]
            return value
        def verified_quote(self,target,row):
            if (row.get('native_type',0)&0xffffffff)!=49:return None
            try:
                root=ET.fromstring(row.get('content') or '')
                if root.findtext('.//appmsg/type')!='57':return None
                server_id=root.findtext('.//refermsg/svrid') or ''
                if not server_id.isdecimal() or len(server_id)>20:return {'verified':False,'error':'unavailable'}
                original=self._run_msg_query(target,lambda tables:self._shard_rows(tables,'WHERE server_id=?',(server_id,)))
                if len(original)!=1 or not original[0].get('_sender'):return {'verified':False,'error':'unavailable'}
                record=self._msg_row_to_dict(original[0])
                text,_=message_body(record,record.get('source'),config['bot_id'])
                from datetime import datetime,timezone
                return {'verified':True,'author_id':record['sender_username'],
                    'time':datetime.fromtimestamp(record['create_time'],timezone.utc).isoformat(),'content':text[:2000]}
            except (ET.ParseError,ValueError,TypeError):return {'verified':False,'error':'unavailable'}
    reader=Reader(db_dir=config['db_root'],account=config['account'],workdir=str(work/'cache'))
    if not reader._keys or not all(reader._key_works(rel) for rel in reader._keys):
        raise RuntimeError('No authenticated database keys')
    return reader


class NativeSender:
    def __init__(self,config,pid,reader):
        import frida

        dll=Path(config['dll_path']).resolve()
        profile=wechat_version_profiles().get(dll.parent.name)
        with dll.open('rb') as stream:
            actual=hashlib.file_digest(stream,'sha256').hexdigest()
        if not profile or actual!=profile['sha256'] or actual!=config['dll_sha256']:
            raise RuntimeError('WeChat DLL changed; native sender needs version adaptation')
        script=Path(__file__).with_name('wechat_native.js').read_text(encoding='utf-8')
        script=script.replace('__NATIVE_PROFILE__',json.dumps({**profile,'dll_path':str(dll)}))
        script=script.replace('__ALLOWED_TARGETS__',json.dumps(config['groups']))
        self.config,self.reader=config,reader
        self.lock=threading.Lock()
        self.session=frida.attach(pid)
        self.alive=True
        self.session.on('detached',lambda *args:setattr(self,'alive',False))
        try:
            self.agent=self.session.create_script(script)
            self.agent.load()
            if self.agent.exports_sync.ready() is not True:
                raise RuntimeError('WeChat native profile initialization did not finish')
        except BaseException:
            self.session.detach();raise

    def set_targets(self,targets):
        from .channel_policy import channel_ids
        groups=[v for v in targets if v.endswith('@chatroom')];contacts=[v for v in targets if not v.endswith('@chatroom')]
        targets=channel_ids(groups,'wechat')+channel_ids(contacts,'wechat','private')
        with self.lock:
            if not self.alive:raise RuntimeError('Native session detached')
            self.agent.exports_sync.settargets(targets)
            self.config['groups']=targets

    def send(self,target,text):
        with self.lock:
            policy=getattr(self,'policy',None)
            if policy is not None and not policy.allows('wechat',self.config['bot_id'],target,'group' if target.endswith('@chatroom') else 'private'):
                raise ValueError('Channel not selected')
            if target not in self.config['groups']:raise ValueError('Unconfigured WeChat destination')
            before={(m['shard'],m['local_id']) for m in self.reader.get_messages(target,limit=30)}
            try:
                self.agent.exports_sync.prepare(target,text)
                self.agent.exports_sync.sendonce()
                deadline=time.monotonic()+12
                while time.monotonic()<deadline:
                    for message in self.reader.get_messages(target,limit=30):
                        if ((message['shard'],message['local_id']) not in before and message['content']==text
                                and message['sender_username']==self.config['bot_id']):
                            raw=self.reader.get_message_row(target,message['local_id'],local_type=1)
                            if raw and raw['server_id']:
                                return {'success':True,'server_id':str(raw['server_id'])}
                    time.sleep(.5)
                return {'success':False,'error':'receipt_unconfirmed_do_not_retry'}
            finally:
                try:self.agent.exports_sync.finish()
                except Exception:
                    self.alive=False

    def close(self):
        # Keep generated native code resident until this WeChat process exits.
        # Unloading it during a gateway restart can invalidate code still known
        # to the client's native runtime (Windows fast-fail 0xc0000409).
        with self.lock:
            if not self.alive:return
            try:
                self.agent.eternalize()
                self.session.detach()
            finally:self.alive=False
