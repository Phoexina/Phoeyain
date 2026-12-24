"""Bounded, out-of-process WeChat CDN downloads. Never invokes client code."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass,field
import hashlib
import ipaddress
import re
import socket
import struct
import time

from cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes

from .wechat_images import MAX_WECHAT_IMAGE_BYTES

MAX_FRAME=2_000_000
CHUNK=262144


class CdnError(RuntimeError):pass


@dataclass(repr=False)
class CdnConfig:
    version:int
    uin:int
    auth_key:bytes=field(repr=False)
    server_ips:tuple[str,...]=()


def pack_fields(fields):
    result=bytearray()
    for key,value in sorted(fields.items()):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',key):raise CdnError('invalid_field')
        for item in (key.encode('ascii'),value):
            if not isinstance(item,bytes) or len(item)>MAX_FRAME:raise CdnError('invalid_field')
            result.extend(struct.pack('>I',len(item)));result.extend(item)
        if len(result)>MAX_FRAME:raise CdnError('frame_too_large')
    return bytes(result)


def unpack_fields(data):
    if len(data)>MAX_FRAME:raise CdnError('frame_too_large')
    pos=0;result={}
    while pos<len(data):
        pair=[]
        for _ in range(2):
            if pos+4>len(data):raise CdnError('truncated_field')
            size=struct.unpack_from('>I',data,pos)[0];pos+=4
            if size>MAX_FRAME or pos+size>len(data):raise CdnError('truncated_field')
            pair.append(data[pos:pos+size]);pos+=size
        try:key=pair[0].decode('ascii')
        except UnicodeError:raise CdnError('invalid_field') from None
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',key) or key in result or len(result)>=256:
            raise CdnError('invalid_field')
        result[key]=pair[1]
    return result


def frame(body,uin):
    if len(body)>MAX_FRAME or not 0<uin<2**32:raise CdnError('invalid_frame')
    # Verified against 4.2.0.52's TaskPacker header (25 bytes, command 20000).
    return b'\xab'+struct.pack('>IH',len(body)+25,20000)+struct.pack('<I',uin)+b'\0'*10+struct.pack('>I',len(body)) + body


def _exact(sock,size,deadline=None):
    result=bytearray()
    while len(result)<size:
        if deadline is not None:
            remaining=deadline-time.monotonic()
            if remaining<=0:raise CdnError('download_deadline')
            sock.settimeout(remaining)
        piece=sock.recv(size-len(result))
        if not piece:raise CdnError('truncated_reply')
        result.extend(piece)
    return bytes(result)


def exchange(ip,body,uin,timeout):
    try:address=ipaddress.ip_address(ip)
    except ValueError:raise CdnError('invalid_endpoint') from None
    if address.version!=4 or not address.is_global:raise CdnError('invalid_endpoint')
    # A literal, validated public IPv4: no DNS rebinding, redirects or proxy.
    with socket.create_connection((str(address),443),timeout=timeout) as sock:
        deadline=time.monotonic()+timeout
        sock.sendall(frame(body,uin));header=_exact(sock,25,deadline)
        if header[0]!=0xab:raise CdnError('invalid_reply_header')
        total=struct.unpack_from('>I',header,1)[0];length=struct.unpack_from('>I',header,21)[0]
        if not 25<=total<=MAX_FRAME+25 or length!=total-25:raise CdnError('invalid_reply_size')
        return unpack_fields(_exact(sock,length,deadline))


def number(fields,key):
    value=fields.get(key,b'')
    if not re.fullmatch(rb'-?[0-9]{1,16}',value):raise CdnError('invalid_reply_number')
    return int(value)


def download(config,file_id,aes_key,*,filetype=1,timeout=24,wire=exchange):
    if filetype not in (1,2):
        raise ValueError('unsupported image tier')
    if not re.fullmatch(r'[0-9a-fA-F]{32}',aes_key) or not re.fullmatch(r'[0-9a-fA-F]{32,8192}',file_id):
        raise CdnError('invalid_descriptor')
    if not config.auth_key or not config.server_ips:raise CdnError('missing_authentication')
    deadline=time.monotonic()+timeout;encrypted=bytearray();total=None;digest=None;tier=None
    sequence=0;endpoint=config.server_ips[0]
    source_size = None
    while total is None or len(encrypted)<total:
        remaining=deadline-time.monotonic()
        if remaining<=0:raise CdnError('download_deadline')
        sequence+=1;start=len(encrypted)
        fields={k:str(v).encode() for k,v in dict(ver=config.version,weixinnum=config.uin,seq=sequence,
            clientversion=0xf4020034,nettype=1,acceptdupack=1,safeproto=1,filetype=filetype,
            wxchattype=0,lastretcode=0,ipseq=0,largesvideo=0,sourceflag=0,wxautostart=0,
            downpicformat=1,rangestart=start,rangeend=min(start+CHUNK-1,(total-1) if total else MAX_WECHAT_IMAGE_BYTES+15)).items()}
        fields.update(clientostype=b'Windows',authkey=config.auth_key,wxmsgflag=b'',fileid=file_id.encode())
        reply=wire(endpoint,pack_fields(fields),config.uin,min(8,remaining))
        retcode=number(reply,'retcode')
        if retcode!=0:raise CdnError(f'cdn_rejected:{retcode}')
        if number(reply,'seq')!=sequence or number(reply,'rangestart')!=start:raise CdnError('reply_out_of_order')
        size=number(reply,'totalsize')
        if not 0<size<=MAX_WECHAT_IMAGE_BYTES+16 or size%16 or (total is not None and total!=size):raise CdnError('invalid_total')
        total=size;piece=reply.get('filedata',b'')
        if not piece or len(piece)>CHUNK or start+len(piece)>total:raise CdnError('invalid_chunk')
        current_digest=reply.get('rawfilemd5',b'')
        if current_digest:
            if not re.fullmatch(rb'[a-fA-F0-9]{32}',current_digest) or (digest and digest!=current_digest.lower()):raise CdnError('digest_changed')
            digest=current_digest.lower()
        current_tier=number(reply,'substituteftype')
        if current_tier not in (1,2) or (tier is not None and tier!=current_tier):raise CdnError('not_full_image')
        if filetype==2 and current_tier==2 and reply.get('srcsize'):
            reported=number(reply,'srcsize')
            if source_size is not None and source_size!=reported:raise CdnError('source_size_changed')
            source_size=reported
        tier=current_tier;encrypted.extend(piece)
    dec=Cipher(algorithms.AES(bytes.fromhex(aes_key)),modes.ECB()).decryptor()
    plain=dec.update(bytes(encrypted))+dec.finalize();padding=plain[-1]
    if not 1<=padding<=16 or plain[-padding:]!=bytes([padding])*padding:raise CdnError('invalid_padding')
    plain=plain[:-padding]
    if not plain or len(plain)>MAX_WECHAT_IMAGE_BYTES:raise CdnError('invalid_image_size')
    if digest:
        if hashlib.md5(plain).hexdigest().encode()!=digest:raise CdnError('digest_mismatch')
    elif filetype!=2 or tier!=2 or source_size!=total:
        raise CdnError('missing_image_digest')
    return plain,tier


def read_windows_configs(pid,uin,*,seconds=4):
    """Read authenticated legacy CDN configurations using QUERY/READ rights only.

    4.2.0.52's LegacyCdnInfo layout is checked using the account UIN, four
    public IP strings and the bounded auth string. Returned secrets stay in RAM.
    """
    import ctypes
    from .vendor.replica_db import _k32,_MBI
    handle=_k32.OpenProcess(0x410,False,pid)
    if not handle:raise CdnError('client_memory_unavailable')
    def read(address,size):
        if not 0x10000<address<0x7fffffffffff or not 0<size<=0x400000:return b''
        buf=ctypes.create_string_buffer(size);count=ctypes.c_size_t()
        ok=_k32.ReadProcessMemory(handle,ctypes.c_void_p(address),buf,size,ctypes.byref(count))
        return buf.raw[:count.value] if ok else b''
    def string(data,offset):
        ptr,_,size,cap=struct.unpack_from('<4Q',data,offset)
        if size>4096 or cap<size or cap>65536:return None
        return data[offset:offset+size] if cap<16 else read(ptr,size)
    result=[];addr=0;deadline=time.monotonic()+seconds;needle=struct.pack('<I',uin)
    try:
        while time.monotonic()<deadline:
            mbi=_MBI()
            if not _k32.VirtualQueryEx(handle,ctypes.c_void_p(addr),ctypes.byref(mbi),ctypes.sizeof(mbi)):break
            base=int(mbi.BaseAddress or 0);length=mbi.RegionSize
            if mbi.State==0x1000 and mbi.Protect&0xff in (4,8,0x40,0x80) and not mbi.Protect&0x100:
                for offset in range(0,min(length,0x10000000),0x400000):
                    if time.monotonic()>deadline:break
                    data=read(base+offset,min(length-offset,0x400000));pos=-1
                    while True:
                        pos=data.find(needle,pos+1)
                        if pos<0:break
                        record=read(base+offset+pos-4,0xc0)
                        if len(record)!=0xc0 or struct.unpack_from('<I',record)[0]!=1:continue
                        auth=string(record,0x88)
                        if not auth or not 16<=len(auth)<=2048:continue
                        ips=[]
                        for loc in (8,0x28,0x48,0x68):
                            raw=string(record,loc)
                            if raw:
                                try:
                                    ip=ipaddress.ip_address(raw.decode('ascii'))
                                    if ip.version==4 and ip.is_global:ips.append(str(ip))
                                except (ValueError,UnicodeError):pass
                        if ips:result.append(CdnConfig(1,uin,auth,tuple(ips)))
            addr=base+length
        counts=Counter(v.auth_key for v in result)
        unique={ (v.auth_key,v.server_ips):v for v in result }
        return sorted(unique.values(),key=lambda v:counts[v.auth_key],reverse=True)[:3]
    finally:_k32.CloseHandle(handle)
