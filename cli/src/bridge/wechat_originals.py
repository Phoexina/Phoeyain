"""Scoped cache for standard photos downloaded from the WeChat CDN."""
from __future__ import annotations

import base64
from collections import OrderedDict
import hashlib
import json
import logging
from pathlib import Path
import threading
import time
import xml.etree.ElementTree as ET

from .wechat_cdn import CdnError,download,read_windows_configs
from .wechat_images import MAX_WECHAT_IMAGE_BYTES,decode_wxgf,validated_image

LOG=logging.getLogger('phoeyain.wechat')
STANDARD_TIER = 2
DOWNLOAD_ATTEMPTS = 3
ATTEMPT_TIMEOUT = 10


class WeChatOriginals:
    def __init__(self,reader,config,pid,work,*,provider=read_windows_configs,fetch=download,clock=time.monotonic):
        self.reader=reader;self.allowed=set(config['groups']);self.pid=pid
        self.enabled=config.get('background_originals',True)
        self.root=Path(work)/'originals';self.provider=provider;self.fetch=fetch;self.clock=clock
        self.configs=[];self.refreshed=-100000;self.failed=OrderedDict();self.lock=threading.Lock()

    def photo(self,group,row,raw,uin):
        if not self.enabled or group not in self.allowed or not uin:return None
        # Use the freshly queried native record, never body text supplied by a sender.
        native=self.reader._msg_row_to_dict(raw)
        try:
            tree=ET.fromstring(native['content']);node=tree if tree.tag=='img' else tree.find('.//img')
        except (ET.ParseError,KeyError,TypeError):return None
        if node is None:return None
        file_id=node.get('cdnmidimgurl')
        key=node.get('aeskey')
        if not file_id or not key:return None
        request_id=hashlib.sha256((group+'\0'+file_id+'\0'+key).encode()).hexdigest()
        failed_message = (request_id, row.get('shard'), row['local_id'])
        with self.lock:
            path=self.root/(request_id+'.bin');meta=self.root/(request_id+'.json')
            try:
                if 0<path.stat().st_size<=MAX_WECHAT_IMAGE_BYTES:
                    info=json.loads(meta.read_text());data=path.read_bytes()
                    if info['sha256']==hashlib.sha256(data).hexdigest() and info['tier']==STANDARD_TIER:
                        result=self._image(data)
                        if result:return result
            except (OSError,ValueError,KeyError,TypeError):pass
            if self.failed.get(failed_message,0)>self.clock():return None
            for attempt in range(DOWNLOAD_ATTEMPTS):
                try:
                    if not self.configs or self.clock()-self.refreshed>1800:
                        self.configs=self.provider(self.pid,uin);self.refreshed=self.clock()
                    if not self.configs:raise CdnError('no_current_cdn_configuration')
                    config=self.configs[attempt % len(self.configs)]
                    data,tier=self.fetch(config,file_id,key,filetype=STANDARD_TIER,timeout=ATTEMPT_TIMEOUT)
                    if tier!=STANDARD_TIER:raise CdnError('not_standard_image')
                    result=self._image(data)
                    if not result:raise CdnError('unsupported_standard_image')
                    self.root.mkdir(parents=True,exist_ok=True)
                    temporary=path.with_suffix('.tmp');temporary.write_bytes(data);temporary.replace(path)
                    temporary=meta.with_suffix('.tmp');temporary.write_text(json.dumps({
                        'sha256':hashlib.sha256(data).hexdigest(),'tier':tier}));temporary.replace(meta)
                    self.configs=[config]+[c for c in self.configs if c is not config]
                    LOG.info('Background standard image verified; local_id=%s attempt=%d bytes=%d',row['local_id'],attempt+1,len(data))
                    return result
                except (CdnError,OSError,ValueError) as exc:
                    reason=str(exc) if isinstance(exc,CdnError) else type(exc).__name__
                    LOG.warning('Background standard image failed; local_id=%s attempt=%d/%d reason=%s',
                                row['local_id'],attempt+1,DOWNLOAD_ATTEMPTS,reason)
            self.failed[failed_message]=self.clock()+60;self.failed.move_to_end(failed_message)
            while len(self.failed)>500:self.failed.popitem(last=False)
            self.configs=[]
            return None

    @staticmethod
    def _image(data):
        if data.startswith(b'wxgf'):data=decode_wxgf(data)
        if not data:return None
        mime=validated_image(data,decode=True)
        if not mime:return None
        return {'data_b64':base64.b64encode(data).decode(),'mime':mime,'quality':'cached',
                'source_label':'微信完整图片（后台下载，标准档）'}
