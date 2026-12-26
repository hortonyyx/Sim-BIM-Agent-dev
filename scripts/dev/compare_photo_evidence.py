"""Photo / textured facade / before / after contact sheets from actual published openings."""
import argparse
from html import escape
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def read(path):return json.loads(path.read_bytes())


def overlay(image, published, pk, side):
    import prepare
    bounds=np.array(pk['bounds'],float)
    lo=max(0,bounds[0,2]);hi=min(bounds[1,2],max(lo+15,pk.get('ground_top',lo+4)+8))
    bounds[:,2]=[lo,hi]
    _,axis,_,_,pixel=prepare.camera(bounds,side,max(image.size))
    outside={}
    for face in published.get('faces',[]):
        points=np.array(face.get('polygon',{}).get('outer',[]))
        if len(points)<3:continue
        normal=np.cross(points[1]-points[0],points[2]-points[0])
        if abs(normal[2])>max(abs(normal[:2])):continue
        direction=('E'if normal[0]>0 else'W')if abs(normal[0])>=abs(normal[1])else('N'if normal[1]>0 else'S')
        for region in face.get('regions',[]):
            if region.get('boundary')=='outdoor':outside[region['id']]=direction
    out=image.copy();draw=ImageDraw.Draw(out)
    for op in published.get('openings',[]):
        if not any(outside.get(r)==side[0]for r in op.get('regions',[])):continue
        points=np.array(op.get('polygon',{}).get('outer',[]))
        if len(points)<3 or points[:,2].min()>=pk.get('ground_top',8):continue
        xy=[pixel(p[axis],p[2])for p in points]
        color={'door':'#ff3010','open':'#ff9900','window':'#0088ee'}.get(op['kind'],'#aaaaaa')
        draw.line([*xy,xy[0]],fill=color,width=4)
        if op['kind']=='door':draw.text(xy[0],op['id'],fill=color,stroke_width=1,stroke_fill='white')
    return out


def compare(source,after,output):
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'src/agent/decl/engine'))
    import readers as R
    pk=read(after/'pack/pack.json');before=read(source/'out/building.json');later=read(after/'out/building.json')
    output.mkdir(parents=True,exist_ok=True)
    variants=[]
    for caption,building in [('before',before),('after',later)]:
        paths=[]
        for side,name in R.SIDES.items():
            path=after/'read/assets'/f'photo-ground-{side}.jpg'
            with Image.open(path)as image:im=overlay(image.convert('RGB'),building,pk,name)
            path=output/f'{caption}-{side}.png';im.save(path);paths.append(path)
        variants.append(R.montage(paths,output/f'{caption}.jpg',2400))
    jobs=[j for j in read(after/'read/beat2.json')['jobs']if j['kind']=='photo']
    font_path=Path('C:/Windows/Fonts/msyh.ttc')
    font=ImageFont.truetype(str(font_path),22)if font_path.exists()else ImageFont.load_default(size=22)
    html=['<!doctype html><meta charset="utf-8"><title>照片落地对照</title>',
          '<style>body{font:16px sans-serif;margin:20px}.row{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}img{width:100%;max-height:850px;object-fit:contain}figure{margin:0}a{color:#167}h2{margin-top:40px}</style>',
          '<h1>'+escape(source.name)+'：Codex 手写答卷对照</h1>',
          '<p>非真模型输出。红线为发布包中的室外门，蓝线为窗，橙线为开放口。并排落地图取实际发布包，未按答卷画假门。点击图片查看原尺寸。</p>']
    reviewed=[]
    for n,job in enumerate(jobs,1):
        original=after/job['images'][0];facade=after/job['images'][1]
        paths=[original,facade,*variants]
        labels=['用户照片','四面首层实景＋米尺','落地前：实际发布开口','落地后：实际发布开口']
        copied=[]
        for i,path in enumerate(paths):
            target=output/f'{n}-{i}.jpg'
            with Image.open(path)as im:im.convert('RGB').save(target,quality=96)
            copied.append(target)
        board=Image.new('RGB',(3200,1050),'white');draw=ImageDraw.Draw(board)
        draw.text((15,12),source.name+' / '+job.get('photo_label',job['target'])+' / Codex 手写，非真模型输出',font=font,fill='black')
        for i,(path,label)in enumerate(zip(copied,labels)):
            draw.text((i*800+15,60),label,font=font,fill='black')
            with Image.open(path)as im:
                im=im.convert('RGB');im.thumbnail((790,910));board.paste(im,(i*800+(800-im.width)//2,110+(910-im.height)//2))
        board.save(output/f'并排-{n}.jpg',quality=95)
        html.append('<h2>'+escape(job.get('photo_label',job['target']))+'</h2><div class="row">')
        for path,label in zip(copied,labels):
            html.append(f'<figure><figcaption>{label}</figcaption><a href="{path.name}"><img src="{path.name}"></a></figure>')
        html.append('</div>')
        raw=read(after/'read/answers'/(job['id']+'.json'))
        html.append('<details><summary>手写答卷及出处</summary><pre>'+escape(raw['text'])+'</pre></details>')
        reviewed.append(dict(photo=job.get('photo_label',job['target']),board=f'并排-{n}.jpg',reviewed=False))
    (output/'index.html').write_text('\n'.join(html),encoding='utf8',newline='\n')
    (output/'visual-review.json').write_text(json.dumps(reviewed,ensure_ascii=False,indent=2),encoding='utf8',newline='\n')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,required=True);p.add_argument('--after',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();compare(a.source.resolve(),a.after.resolve(),a.output.resolve())


if __name__=='__main__':main()
