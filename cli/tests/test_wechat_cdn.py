import base64
from hashlib import md5
import io
import json
import struct
from types import SimpleNamespace

from cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes
from PIL import Image
import pytest

from desktop_gateway.wechat_cdn import CdnConfig,CdnError,download,frame,pack_fields,unpack_fields,exchange
from desktop_gateway.wechat_images import WeChatImages
from desktop_gateway.wechat_originals import WeChatOriginals


def jpeg():
    stream=io.BytesIO();Image.new('RGB',(128,96),'blue').save(stream,format='JPEG');return stream.getvalue()


def test_frame_and_dictionary_reject_corruption():
    fields={'seq':b'1','fileid':b'opaque'};body=pack_fields(fields);message=frame(body,123)
    assert message[:7]==b'\xab'+struct.pack('>IH',len(body)+25,20000)
    assert struct.unpack_from('<I',message,7)[0]==123
    assert unpack_fields(message[25:])==fields
    with pytest.raises(CdnError):unpack_fields(body[:-1])
    with pytest.raises(CdnError):unpack_fields(body+pack_fields({'seq':b'2'}))
    with pytest.raises(CdnError):exchange('127.0.0.1',b'',123,1)
    with pytest.raises(CdnError):exchange('example.com',b'',123,1)


def replies(plain,*,damage=None):
    key=bytes.fromhex('a'*32);pad=16-len(plain)%16
    enc=Cipher(algorithms.AES(key),modes.ECB()).encryptor();cipher=enc.update(plain+bytes([pad])*pad)+enc.finalize()
    def wire(ip,body,uin,timeout):
        request=unpack_fields(body);start=int(request['rangestart']);end=int(request['rangeend'])
        reply={'retcode':b'0','seq':request['seq'],'rangestart':request['rangestart'],
               'totalsize':str(len(cipher)).encode(),'filedata':cipher[start:end+1],
               'rawfilemd5':md5(plain).hexdigest().encode(),'substituteftype':b'1'}
        if damage:damage(reply)
        return reply
    return wire


def test_download_decrypts_multi_chunk_original_and_checks_integrity():
    # Payload exceeds one chunk, exercising sequence/range assembly.
    plain=jpeg()+b'x'*300000
    config=CdnConfig(1,123,b'private-key',('1.1.1.1',))
    result,tier=download(config,'b'*194,'a'*32,wire=replies(plain))
    assert result==plain and tier==1
    for damage in [lambda r:r.update(seq=b'99'),lambda r:r.update(rawfilemd5=b'0'*32),
                   lambda r:r.update(totalsize=b'999999999'),lambda r:r.update(filedata=b''),
                   lambda r:r.update(substituteftype=b'3')]:
        with pytest.raises(CdnError):download(config,'b'*194,'a'*32,wire=replies(plain,damage=damage))
    assert 'private-key' not in repr(config)


def test_standard_download_without_digest_needs_consistent_cdn_size():
    plain=jpeg()+b'x'*300000
    config=CdnConfig(1,123,b'private-key',('1.1.1.1',))
    def standard(reply):
        reply.pop('rawfilemd5')
        reply.update(substituteftype=b'2',srcsize=reply['totalsize'])
    delegate=replies(plain,damage=standard)
    def wire(ip,body,uin,timeout):
        assert unpack_fields(body)['filetype']==b'2'
        return delegate(ip,body,uin,timeout)
    assert download(config,'b'*194,'a'*32,filetype=2,wire=wire)==(plain,2)
    with pytest.raises(CdnError,match='missing_image_digest'):
        download(config,'b'*194,'a'*32,wire=delegate)


def test_standard_reference_succeeds_on_third_attempt(tmp_path):
    native='<msg><img cdnbigimgurl="'+('b'*194)+'" cdnmidimgurl="'+('c'*194)+'" aeskey="'+('a'*32)+'"/></msg>'
    reader=SimpleNamespace(_msg_row_to_dict=lambda raw:{'content':native})
    settings={'groups':['12345@chatroom'],'dll_sha256':'unrecognized'}
    endpoints=('1.1.1.1','8.8.8.8','9.9.9.9')
    configs=lambda *args:[CdnConfig(1,123,b'auth',(endpoint,)) for endpoint in endpoints]
    requests=[]
    def fetch(config,reference,key,*,filetype,timeout):
        requests.append((filetype,reference[0],config.server_ips[0]))
        if len(requests)<3:
            raise TimeoutError()
        return jpeg(),2
    images=WeChatOriginals(reader,settings,1,tmp_path,provider=configs,fetch=fetch)
    result=images.photo('12345@chatroom',{'local_id':1},{},123)
    assert result['quality']=='cached' and '标准档' in result['source_label']
    assert requests==[(2,'c',endpoint) for endpoint in endpoints]


def test_thumbnail_and_original_on_disk_are_not_returned(tmp_path,monkeypatch):
    from hashlib import md5
    group='12345@chatroom'
    filename='a'*32
    folder=tmp_path/'msg'/'attach'/md5(group.encode()).hexdigest()/'2026-11'/'Img'
    folder.mkdir(parents=True)
    (folder/(filename+'_t.dat')).write_bytes(b'thumbnail')
    (folder/(filename+'_h.dat')).write_bytes(b'original')
    raw={'local_type':3,'sort_seq':10,'create_time':9,'_sender':'sender','_shard':'shard',
         'packed_info_data':filename.encode()}
    reader=SimpleNamespace(account_dir=tmp_path,_run_msg_query=lambda group,query:query(None),
                           _shard_rows=lambda *args:[raw])
    photos=WeChatImages(reader,{'groups':[group],'bot_id':'self','account':'self'},tmp_path)
    monkeypatch.setattr(photos,'ensure_key',lambda:True)
    monkeypatch.setattr('desktop_gateway.wechat_images.decrypt_v2',lambda *args:jpeg())
    row={'type':'图片','local_id':1,'sort_seq':10,'create_time':9,'sender_username':'sender','shard':'shard'}
    assert photos.photo(group,row) is None
    (folder/(filename+'.dat')).write_bytes(b'standard')
    assert photos.photo(group,row)['quality']=='cached'


def test_scoped_standard_cache_survives_restart_without_network(tmp_path):
    calls=[];native='<msg><img cdnmidimgurl="'+('b'*194)+'" aeskey="'+('a'*32)+'"/></msg>'
    reader=SimpleNamespace(_msg_row_to_dict=lambda raw:{'content':raw['message_content']})
    config={'groups':['12345@chatroom']}
    provider=lambda *a:[CdnConfig(1,123,b'auth',('1.1.1.1',))]
    def fetch(*a,**kw):calls.append(1);return jpeg(),2
    helper=WeChatOriginals(reader,config,1,tmp_path,provider=provider,fetch=fetch)
    raw={'message_content':native};row={'local_id':1}
    assert helper.photo('other',row,raw,123) is None
    image=helper.photo('12345@chatroom',row,raw,123)
    assert image['quality']=='cached' and base64.b64decode(image['data_b64'])==jpeg()
    def forbidden(*a,**kw):raise AssertionError('cache should avoid network and auth scan')
    reopened=WeChatOriginals(reader,config,1,tmp_path,provider=forbidden,fetch=forbidden)
    assert reopened.photo('12345@chatroom',row,raw,123)==image
    assert len(calls)==1
    for path in tmp_path.rglob('*.json'):
        assert 'auth' not in path.read_text() and 'a'*32 not in path.read_text()


def test_failure_backoff_and_explicit_disable(tmp_path):
    native='<msg><img cdnmidimgurl="'+('b'*194)+'" aeskey="'+('a'*32)+'"/></msg>'
    reader=SimpleNamespace(_msg_row_to_dict=lambda raw:{'content':native})
    config={'groups':['12345@chatroom']};calls=[]
    def fail(*args):calls.append(1);raise CdnError('unavailable')
    helper=WeChatOriginals(reader,config,1,tmp_path,provider=fail,clock=lambda:100)
    for _ in range(3):assert helper.photo('12345@chatroom',{'local_id':1},{},123) is None
    assert len(calls)==3
    assert helper.photo('12345@chatroom',{'local_id':2},{},123) is None and len(calls)==6
    helper=WeChatOriginals(reader,{**config,'background_originals':False},1,tmp_path,provider=fail)
    assert helper.photo('12345@chatroom',{'local_id':1},{},123) is None and len(calls)==6
