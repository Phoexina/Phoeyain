"""Account-scoped cached video sampling; never drives the desktop or downloads URLs."""
from __future__ import annotations

import base64
import io
from pathlib import Path
import re
import subprocess
from phoeyain_cli.runtime import external_run
import xml.etree.ElementTree as ET

from PIL import Image
from .wechat_images import validated_image


def _header(path):
    with path.open("rb") as stream:return stream.read(32)


def sample_frames(path, duration):
    import imageio_ffmpeg
    if path.stat().st_size > 200_000_000 or b'ftyp' not in _header(path):
        raise ValueError('Unsupported video cache')
    frames=[]
    # Bounded, ordered samples, not a claim to have watched every frame.
    for second in (0, duration/3, duration*2/3):
        result=external_run([imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin','-v','error',
            '-protocol_whitelist','file,pipe','-ss',str(round(second,2)),'-i',str(path),
            '-frames:v','1','-vf','scale=960:960:force_original_aspect_ratio=decrease',
            '-f','image2pipe','-vcodec','mjpeg','-q:v','4','pipe:1'],
            capture_output=True,timeout=20,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode or not validated_image(result.stdout):continue
        frames.append({'data_b64':base64.b64encode(result.stdout).decode(),'mime':'image/jpeg',
                       'source_label':f'视频抽帧 {second:.1f} 秒（无音频）'})
    return frames


class WeChatVideos:
    def __init__(self,reader,config):
        self.reader=reader;self.root=Path(reader.account_dir).resolve()
        self.allowed=set(config['groups'])

    def video(self,group,row):
        if group not in self.allowed or row.get('type')!='视频':return None
        candidates=self.reader._run_msg_query(group,lambda tables:self.reader._shard_rows(
            tables,'WHERE local_id=? AND local_type=43',(row['local_id'],)))
        raw=next((v for v in candidates if v['local_type']==43 and v['sort_seq']==row['sort_seq']
            and v['create_time']==row['create_time'] and v.get('_sender')==row['sender_username']
            and v.get('_shard')==row['shard']),None)
        if not raw:return None
        packed=raw.get('packed_info_data')
        if not isinstance(packed,bytes):return None
        names=set(re.findall(rb'(?<![a-fA-F0-9])[a-fA-F0-9]{32}(?![a-fA-F0-9])',packed))
        if len(names)!=1:return None
        name=names.pop().decode().lower();duration=0
        # get_messages has already decoded native compressed message text.
        try:
            xml=ET.fromstring(row.get('content',''))
            node=xml if xml.tag=='videomsg' else xml.find('.//videomsg')
            if node is not None:duration=min(3600,max(0,float(node.get('playlength','0'))))
        except (ET.ParseError,ValueError,TypeError):pass
        folder=self.root/'msg'/'video'
        for path in folder.glob('*/'+name+'.mp4'):
            if not path.resolve().is_relative_to(self.root):continue
            try:frames=sample_frames(path,duration or 3)
            except (OSError,ValueError,subprocess.SubprocessError):frames=[]
            if frames:return f'[视频附件；时长约{duration:g}秒；以下{len(frames)}张图为按时间顺序抽帧，未识别音频]',frames
        for path in folder.glob('*/'+name+'_thumb.jpg'):
            if not path.resolve().is_relative_to(self.root) or path.stat().st_size>2_000_000:continue
            data=path.read_bytes()
            if not validated_image(data):continue
            with Image.open(io.BytesIO(data)) as image:
                image.thumbnail((960,960));out=io.BytesIO();image.convert('RGB').save(out,'JPEG',quality=85)
            return f'[视频附件；时长约{duration:g}秒；仅封面可用，未观看视频、未识别音频]',[
                {'data_b64':base64.b64encode(out.getvalue()).decode(),'mime':'image/jpeg',
                 'source_label':'视频封面（不是视频内容；无音频）'}]
        return '[视频附件；完整视频和封面尚未缓存，无法判断画面或声音]',[]
