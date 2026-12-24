import io
import subprocess
from types import SimpleNamespace

from PIL import Image

import base64
from desktop_gateway.wechat_video import WeChatVideos,sample_frames




def test_scoped_cover_and_missing_cache(tmp_path):
    folder=tmp_path/'msg'/'video'/'2026-11';folder.mkdir(parents=True)
    name='a'*32;group='123456@chatroom'
    row=dict(type='视频',local_id=2,sort_seq=5,create_time=4,sender_username='wxid_mom',shard='a',
             content='<msg><videomsg playlength="16"/></msg>')
    raw=dict(local_type=43,sort_seq=5,create_time=4,_sender='wxid_mom',_shard='a',packed_info_data=name.encode())
    reader=SimpleNamespace(account_dir=str(tmp_path),_run_msg_query=lambda *a:[raw])
    videos=WeChatVideos(reader,{'groups':[group]})
    assert videos.video('other',row) is None
    assert videos.video(group,{**row,'shard':'b'}) is None
    assert videos.video(group,row)[1]==[]
    Image.new('RGB',(100,100)).save(folder/(name+'_thumb.jpg'))
    text,images=videos.video(group,row)
    assert '16秒' in text and '仅封面' in text
    assert images[0]['source_label'].startswith('视频封面')
    assert images[0]['mime']=='image/jpeg'


def test_actual_mp4_samples_in_order(tmp_path):
    import imageio_ffmpeg
    path=tmp_path/'sample.mp4'
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(),'-v','error','-f','lavfi','-i',
        'testsrc=duration=3:size=160x120:rate=3','-pix_fmt','yuv420p',str(path)],check=True,
        capture_output=True,timeout=30)
    frames=sample_frames(path,3)
    assert len(frames)==3
    assert [f['source_label'] for f in frames]==[
        f'视频抽帧 {s:.1f} 秒（无音频）' for s in (0,1,2)]
    for frame in frames:
        with Image.open(io.BytesIO(base64.b64decode(frame['data_b64']))) as image:
            assert max(image.size)<=960
