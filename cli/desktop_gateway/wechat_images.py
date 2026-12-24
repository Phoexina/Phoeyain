"""Read account-scoped WeChat photo caches without UI input or native calls.

V2 layout and account derivation were cross-checked against wx-cli and
wechatauto-replica; every candidate is verified against real encrypted data.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
from pathlib import Path
import re
import struct
import subprocess
from phoeyain_cli.runtime import external_run
import time

from cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes
from PIL import Image

MAX_WECHAT_IMAGE_BYTES=10_000_000
V2=b'\x07\x08V2\x08\x07'


def derive_key(uin,wxid):
    return hashlib.md5((str(uin)+wxid).encode()).hexdigest()[:16].encode()


def decrypt_v2(data,key,xor):
    if len(data)<31 or data[:6]!=V2 or len(data)>MAX_WECHAT_IMAGE_BYTES+64:raise ValueError('Unsupported photo cache')
    aes_length,xor_length=struct.unpack_from('<II',data,6)
    block_length=(aes_length//16+1)*16
    end=15+block_length
    if not aes_length or end>len(data) or xor_length>len(data)-end:raise ValueError('Truncated photo cache')
    dec=Cipher(algorithms.AES(key),modes.ECB()).decryptor()
    head=dec.update(data[15:end])+dec.finalize()
    padding=head[-1]
    if not 1<=padding<=16 or head[-padding:]!=bytes([padding])*padding:raise ValueError('Invalid photo key')
    head=head[:-padding]
    if len(head)!=aes_length:raise ValueError('Photo header length mismatch')
    tail_start=len(data)-xor_length
    return head+data[end:tail_start]+bytes(value^xor for value in data[tail_start:])


def validated_image(data, *, decode=False):
    if not data or len(data)>MAX_WECHAT_IMAGE_BYTES:return None
    try:
        with Image.open(io.BytesIO(data)) as image:
            mime={'JPEG':'image/jpeg','MPO':'image/jpeg','PNG':'image/png','GIF':'image/gif','WEBP':'image/webp'}.get(image.format)
            if not mime or image.width*image.height>50_000_000:return None
            if decode:
                image.load()
            else:
                image.verify()
        return mime
    except (OSError,ValueError,Image.DecompressionBombError):return None


def decode_wxgf(data):
    """Decode a bounded WXGF still from its HEVC stream; no GUI or native calls."""
    if not data.startswith(b'wxgf') or len(data)>MAX_WECHAT_IMAGE_BYTES:return None
    start=data.find(b'\x00\x00\x00\x01')
    if start<0:return None
    import imageio_ffmpeg
    try:
        result=external_run([imageio_ffmpeg.get_ffmpeg_exe(),'-nostdin','-v','error',
            '-protocol_whitelist','pipe','-f','hevc','-i','pipe:0','-frames:v','1',
            '-f','image2pipe','-vcodec','mjpeg','-q:v','2','pipe:1'],input=data[start:],
            capture_output=True,timeout=20,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    except (OSError,subprocess.SubprocessError):return None
    if result.returncode==0 and validated_image(result.stdout):return result.stdout
    return None


class WeChatImages:
    def __init__(self,reader,config,work,downloader=None):
        self.reader=reader
        self.downloader=downloader;self.uin=None
        self.root=Path(reader.account_dir).resolve()
        self.wxid=config['bot_id'];self.account=config['account']
        self.allowed=set(config['groups']);self.work=Path(work)
        self.hint=self.work/'image-derivation.json'
        self.key=None;self.xor=None;self.retry_at=0

    def _templates(self):
        # Only the configured groups; never scan unrelated accounts or chats.
        result=[]
        for group in self.allowed:
            folder=self.root/'msg'/'attach'/hashlib.md5(group.encode()).hexdigest()
            result.extend(folder.glob('*/*/*_t.dat'))
        return sorted(result,key=lambda p:p.stat().st_mtime,reverse=True)[:20]

    def _verify(self,uin,template):
        try:return validated_image(decrypt_v2(template,derive_key(uin,self.wxid),uin&255)) is not None
        except ValueError:return False

    def ensure_key(self):
        if self.key:return True
        if time.monotonic()<self.retry_at:return False
        self.retry_at=time.monotonic()+300
        templates=self._templates()
        if not templates:return False
        data=templates[0].read_bytes()
        try:
            hint=json.loads(self.hint.read_text())
            uin=hint['uin']
            if hint['account']==self.account and type(uin) is int and 0<=uin<2**32 and self._verify(uin,data):
                self.key=derive_key(uin,self.wxid);self.xor=uin&255;self.uin=uin;return True
        except (OSError,ValueError,KeyError,TypeError):pass
        tails=[p.read_bytes()[-2:] for p in templates]
        possible={v[0]^255 for v in tails if len(v)==2 and v[0]^255==v[1]^217}
        suffix=self.account.rsplit('_',1)[-1]
        if not re.fullmatch('[a-f0-9]{4}',suffix) or len(possible)!=1:return False
        xor=possible.pop()
        deadline=time.monotonic()+45
        for number,uin in enumerate(range(xor,2**32,256)):
            if number%65536==0 and time.monotonic()>deadline:return False
            if hashlib.md5(str(uin).encode()).hexdigest()[:4]!=suffix:continue
            if not self._verify(uin,data):continue
            self.key=derive_key(uin,self.wxid);self.xor=xor;self.uin=uin
            # Account derivation material remains in the protected bridge data folder.
            temporary=self.hint.with_suffix('.tmp')
            temporary.write_text(json.dumps({'account':self.account,'uin':uin}))
            temporary.replace(self.hint)
            return True
        return False

    def photo(self,group,row):
        if group not in self.allowed or row.get('type')!='图片':return None
        # local_id overlaps shards; match both verified sender and exact timestamp.
        candidates=self.reader._run_msg_query(group,lambda tables:self.reader._shard_rows(
            tables,'WHERE local_id=? AND local_type=3',(row['local_id'],)))
        raw=next((v for v in candidates if v['local_type']==3 and v['sort_seq']==row['sort_seq']
                  and v['create_time']==row['create_time'] and v.get('_sender')==row['sender_username']
                  and v.get('_shard')==row['shard']),None)
        if not raw:return None
        if not self.ensure_key():return None
        packed=raw.get('packed_info_data')
        names=re.findall(rb'(?<![a-fA-F0-9])[a-fA-F0-9]{32}(?![a-fA-F0-9])',packed) if isinstance(packed,bytes) else []
        if len(names)==1:
            filename=names[0].decode().lower()+'.dat'
            folder=self.root/'msg'/'attach'/hashlib.md5(group.encode()).hexdigest()
            for file in folder.glob('*/*/'+filename):
                if not file.resolve().is_relative_to(self.root):continue
                try:
                    if file.stat().st_size>MAX_WECHAT_IMAGE_BYTES+64:continue
                    data=decrypt_v2(file.read_bytes(),self.key,self.xor)
                except (ValueError,OSError):continue
                if data.startswith(b'wxgf'):
                    data=decode_wxgf(data)
                mime=validated_image(data,decode=True)
                if mime:
                    return {'data_b64':base64.b64encode(data).decode(),'mime':mime,'quality':'cached',
                            'source_label':'微信标准图（本地缓存）'}
        if self.downloader:
            return self.downloader.photo(group,row,raw,self.uin)
        return None
