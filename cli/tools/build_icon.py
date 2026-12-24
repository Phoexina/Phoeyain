"""Export the supplied transparent mascot as Windows multi-resolution icons."""
import argparse
from pathlib import Path
import struct

from PySide6.QtCore import QBuffer,QByteArray,QIODevice,Qt
from PySide6.QtGui import QImage,QPainter


ROOT=Path(__file__).resolve().parents[1]
ASSETS=ROOT/'phoeyain_cli/assets'
SIZES=(16,20,24,32,40,48,64,96,128,256)


def fit_source(path):
    source=QImage(str(path)).convertToFormat(QImage.Format.Format_RGBA8888)
    if source.isNull():raise ValueError('Cannot open the mascot PNG')
    # Ignore isolated alpha 1-3 pixels in the transparent margin, preserving
    # the actual drawing and its antialiased outline without repainting it.
    data=source.constBits();stride=source.bytesPerLine();width=source.width()
    left,top,right,bottom=width,source.height(),0,0
    for y in range(source.height()):
        alpha=data[y*stride+3:y*stride+width*4:4]
        if max(alpha,default=0)<4:continue
        first=next(x for x,a in enumerate(alpha) if a>=4)
        last=width-next(x for x,a in enumerate(alpha[::-1]) if a>=4)
        left=min(left,first);right=max(right,last);top=min(top,y);bottom=y+1
    if right<=left or bottom<=top:raise ValueError('Mascot PNG is empty')
    cropped=source.copy(left,top,right-left,bottom-top)
    extent=max(cropped.width(),cropped.height());padding=round(extent*.04)
    square=QImage(extent+padding*2,extent+padding*2,QImage.Format.Format_ARGB32_Premultiplied)
    square.fill(Qt.GlobalColor.transparent)
    painter=QPainter(square)
    painter.drawImage((square.width()-cropped.width())//2,(square.height()-cropped.height())//2,cropped)
    painter.end()
    return square


def png_bytes(image):
    data=QByteArray();buffer=QBuffer(data);buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer,'PNG'):raise RuntimeError('Cannot encode icon PNG')
    return bytes(data)


def build(source):
    fitted=fit_source(source);frames=[]
    for size in SIZES:
        scaled=fitted.scaled(size,size,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation)
        frames.append((size,png_bytes(scaled)))
    offset=6+16*len(frames);entries=[]
    for size,png in frames:
        entries.append(struct.pack('<BBBBHHII',size if size<256 else 0,size if size<256 else 0,0,0,1,32,len(png),offset))
        offset+=len(png)
    icon=struct.pack('<HHH',0,1,len(frames))+b''.join(entries)+b''.join(png for _,png in frames)
    ASSETS.mkdir(exist_ok=True)
    (ASSETS/'app.ico').write_bytes(icon)
    master=fitted.scaled(512,512,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation)
    master.save(str(ASSETS/'app-icon.png'))
    print('Built app.ico:',', '.join(str(size) for size in SIZES),'px; transparent PNG: 512 px')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--source',type=Path,default=ASSETS/'mascot-round-v2.png')
    build(parser.parse_args().source)
