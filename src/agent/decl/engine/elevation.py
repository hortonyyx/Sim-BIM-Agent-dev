"""立面只存一份可引用的组。每组保留实测的独立矩形，落地时才分层。"""
import math
import numpy as np
from PIL import ImageDraw, ImageFont
import holes


def uncertain_entries(side,info,accepted):
    """靠端头或有反光的宽口，两侧突变并有过梁时提供待认框。"""
    from scipy import ndimage as nd
    s=info['scale']
    if s<3:return
    base=max(0,round(info['street']*s))
    a=info['rgb'][base:base+round(7*s)].astype(float)
    if len(a)<3*s:return
    g=a.mean(2)
    valid=info['valid'][base:base+len(a)]
    k=max(1,round(.4*s))
    band=g[round(.65*s):round(2.55*s)]
    profile=nd.uniform_filter1d(band.mean(0),k)
    light=nd.maximum_filter1d(profile,round(12*s))
    dark=(profile<np.minimum(112,light*.82)) & (valid[:round(2.4*s)].mean(0)>.55)
    dark=nd.binary_closing(dark,np.ones(round(.8*s)),border_value=1)
    for l,r in holes._runs(dark):
        if r-l<2.65*s:continue
        if any(b['kind']=='opening' and min(r/s,b['x'][1])-max(l/s,b['x'][0])>.45*min((r-l)/s,holes._width(b)) for b in accepted):continue
        section=nd.uniform_filter1d(g[:,l:r].mean(1),k)
        rise=section[k:]-section[:-k]
        low=round(2.2*s)
        if len(rise)<=low:continue
        j=low+int(rise[low:].argmax())
        if rise[j]<10 or valid[k:j,l:r].mean()<.64:continue
        if r-l>4*(j+k):continue
        b=holes._box(side,'opening',l/s,r/s,base/s,(base+j+k/2)/s,.48)
        b['default']='待认'
        yield b


def combine(side, measured, old, info):
    s=info['scale']
    rgb=info['rgb']
    valid=info['valid']
    def crop(b):
        x,X,z,Z=[max(0,round(m*s)) for m in (*b['x'],*b['z'])]
        return np.s_[z:Z,x:X]
    def area(b):
        return (b['x'][1]-b['x'][0])*(b['z'][1]-b['z'][0])
    def duplicate(b,c):
        share=1
        for k in ('x','z'):
            share*=max(0,min(b[k][1],c[k][1])-max(b[k][0],c[k][0]))
        return share>.38*min(area(b),area(c))
    def ground(b):
        if b['kind']!='opening':
            if b['kind']=='curtain' or abs(b['z'][0]-info['street'])>.28 or b['z'][1]-b['z'][0]<1.9:return
            b['kind']='opening'
        pixels=rgb[crop(b)].astype('f')
        glass=(pixels[:,:,2]-pixels[:,:,0]>13).mean()>.44 and pixels.mean()>50
        b['default']='door' if holes._width(b)<3 else '待认' if glass or pixels.mean()>77 else 'open'
    # 浅色层间墙带重复穿过整片反光时，优先保留有多层证据的通窗列。
    # 只从大块玻璃中扣对应的横坐标，邻接的玻璃不受影响。
    raw=[]
    for b in measured:
        if b['kind']!='curtain':
            raw.append(b)
            continue
        strips=[b['x']]
        z,Z=b['z']
        for r in old:
            if r['kind']!='band' or r['confidence']<.76 or r['repeat']<5:continue
            if min(r['z'][1],Z)-max(r['z'][0],z)<.48*(Z-z):continue
            x,X=r['start'],r['stop']
            u,v=b['x']
            if min(X,v)-max(x,u)<.7*(X-x):continue
            strips=[(l,h) for a,c in strips for l,h in ((a,min(x,c)),(max(X,a),c)) if h-l>1.2]
        raw.extend(dict(b,x=list(pair)) for pair in strips)
    
    for row in old:
        if row['kind'] not in ('window','band','curtain','vertical'):continue
        if row['confidence']<.55 and not (row['repeat']>=5 and row['kind']=='band'):continue
        for j in range(row['repeat']):
            for i in range(row['count']):
                x=row['start']+row['pitch']*i
                z=row['sill']+row['rise']*j
                kind='curtain' if row['kind']=='vertical' else row['kind']
                b=holes._box(side,kind,x,x+row['width'],z,z+row['head']-row['sill'],row['confidence'])
                ink=valid[crop(b)]
                if ink.size and ink.mean()>.88 and area(b)>.12:
                    b['supplement']=True
                    raw.append(b)
    accepted=[]
    weak=[]
    for b in sorted(raw,key=lambda b:(b.get('supplement',False),-b['confidence'])):
        if any(duplicate(b,c) for c in accepted):continue
        ground(b)
        q=b['confidence']
        if b['kind']=='opening' or (b['kind']=='curtain' and q>=.57) or q>=.7:
            accepted.append(b)
        else:weak.append(b)
    undecided=[]
    for b in weak:
        if any(duplicate(b,c) for c in accepted):continue
        # 弱边缘要有邻排同列佐证，推断的孤窗留给复核。
        if b['confidence']>=.6 and any(c['kind']==b['kind'] and
            max(abs(a-d) for a,d in zip(b['x'],c['x']))<.42 and
            2.3<abs(b['z'][0]-c['z'][0])<5.8 for c in accepted):
            accepted.append(b)
        else:undecided.append(b)
    # 拥挤的立面把孤立、低对比的散窗交给 missed；不裁掉有依据的组。
    accepted.extend(uncertain_entries(side,info,accepted))
    result=groups(side,accepted)
    if sum('default' not in t for t in result)>12:
        single=[r['boxes'][0] for r in result if len(r['boxes'])==1
                and r['kind'] in ('window','band') and r['confidence']<.82]
        undecided.extend(single)
        result=groups(side,[b for b in accepted if b not in single])
    return result,undecided


def groups(side,boxes):
    def size(b):
        return holes._width(b),b['z'][1]-b['z'][0]
    def adjacent(a,b):
        if a['kind']!=b['kind'] or a['kind']=='opening':return False
        w,h=size(a)
        W,H=size(b)
        dx=abs(sum(a['x'])-sum(b['x']))/2
        dz=abs(sum(a['z'])-sum(b['z']))/2
        if a['kind']=='curtain':
            return ((dx<.32 and abs(w-W)<.45 and dz<(h+H)/2+1) or
                    (dz<.52 and abs(h-H)<.85 and dx<(w+W)/2+2))
        aligned=dx<max(.38,.08*w) and dz<max(5.6,2.6*h)
        same_row=dz<.55 and dx<(w+W)/2+max(3.2,1.1*w)
        if a['kind']=='band':
            # 同一长带被反光分成短段，仍按相邻层的覆盖范围分组。
            stacked=dx<.5*(w+W) and dz<5.5
            return (stacked or same_row) and abs(h-H)<max(.68,.45*max(h,H))
        return (aligned or same_row) and abs(h-H)<max(.54,.39*max(h,H)) and abs(w-W)<max(.6,.28*max(w,W))
    sets=[]
    for b in sorted(boxes,key=lambda a:(a['z'],a['x'])):
        hits=[i for i,g in enumerate(sets) if any(adjacent(a,b) for a in g)]
        if hits:
            sets[hits[0]].append(b)
            for i in hits[:0:-1]:sets[hits[0]].extend(sets.pop(i))
        else:sets.append([b])
    rows=[]
    counter={'g':0,'':0}
    for group in sets:
        first=group[0]
        tag='g' if first['kind']=='opening' else ''
        counter[tag]+=1
        name=side+tag+str(counter[tag])
        # 旧 row 字段描述第一段实测格，非规则组落地使用 boxes。
        r=holes.rows(group)[0]
        r.update(id=name,boxes=group,z=[min(b['z'][0] for b in group),max(b['z'][1] for b in group)],
                 extent=[min(b['x'][0] for b in group),max(b['x'][1] for b in group)])
        if tag:r['default']=first['default']
        rows.append(r)
    return rows


def paint(im,bounds,name,rows,prepare,angles=None,ground=False):
    pic=prepare.ruler(im,bounds,name,angles)
    _,axis,_,_,pixel=prepare.camera(bounds,name,max(pic.size))
    lo,hi=bounds
    draw=ImageDraw.Draw(pic,'RGBA')
    occupied=[]
    font=ImageFont.load_default(size=22 if ground else 20)
    labels=[]
    for row in rows:
        if row['side']!=name[0]:continue
        color={'opening':'#ae1646','curtain':'#006d8e','window':'#004496','band':'#006343'}[row['kind']]
        points=[]
        for bi,b in enumerate(row['boxes'],1):
            x,X=b['x']
            z,Z=b['z']
            x,X=max(x,lo[axis]),min(X,hi[axis])
            z,Z=max(z,lo[2]),min(Z,hi[2])
            if X<=x or Z<=z:continue
            l,v=pixel(x,z)
            r,u=pixel(X,Z)
            l,r=sorted([l,r])
            draw.rectangle((l,u,r,v),outline={'opening':'#ff4860','curtain':'#00eaf7'}.get(b['kind'],'#ffe141'),width=2)
            if row.get('measured') and len(row['boxes'])>1:
                draw.text((r-3,u+3),str(bi)+('*' if b.get('inferred') else ''),anchor='ra',
                          font=ImageFont.load_default(size=12),fill='white',stroke_width=1,stroke_fill='black')
            points.append(((l+r)/2,(u+v)/2))
        if points:
            center=np.mean(points,axis=0)
            pt=min(points,key=lambda p:math.dist(center,p))
            labels.append((row['id']+('?' if row.get('default')=='待认' else ''),color,pt))
    for text,color,(x,y) in labels:
        w=draw.textlength(text,font=font)/2+5
        def choices():
            for j in range(0,pic.height,28):
                for i in range(0,pic.width,round(2*w)+5):
                    for a in {i,-i}:
                        for b in {j,-j}:
                            u=min(pic.width-w-4,max(w+4,x+a))
                            v=min(pic.height-36,max(36,y+b))
                            if all(abs(u-h)>w+t+2 or abs(v-k)>27 for h,k,t in occupied):
                                yield u,v
                    if i>j+100:break
        u,v=next(choices(),(x,y))
        occupied.append((u,v,w))
        draw.line((x,y,u,v),fill='white',width=4)
        draw.line((x,y,u,v),fill=color,width=2)
        draw.rounded_rectangle((u-w,v-13,u+w,v+13),4,fill=color,outline='white')
        draw.text((u,v),text,font=font,anchor='mm',fill='white')
    return pic


def shutters(g,s,street):
    """首层卷闸：连片细密横纹，竖向明暗起伏远大于横向。g 第 0 行是地面，返回 (x0,x1,顶)。"""
    from scipy import ndimage as nd
    a=max(0,round((street+.35)*s))
    p=g[a:min(len(g),round((street+6)*s))].astype('f')
    if s<18 or len(p)<2.4*s:return []
    h=nd.uniform_filter1d(p,max(3,round(.45*s)),axis=1)
    v=nd.uniform_filter1d(p,max(3,round(.45*s)),axis=0)
    dz=abs(np.diff(h,axis=0,prepend=h[:1]))
    dx=abs(np.diff(v,axis=1,prepend=v[:,:1]))
    size=(round(.5*s),round(.3*s))
    # 招牌也有几道横线，看的是连续密布。
    dense=nd.uniform_filter((dz>1.2).astype('f'),size)
    ez,ex=nd.uniform_filter(dz,size),nd.uniform_filter(dx,size)
    m=(ez>1.6)&(ez>2*ex)&(dense>.55)
    m=nd.binary_closing(m,np.ones((round(.5*s),round(.5*s))))
    m=nd.binary_opening(m,np.ones((round(.7*s),round(.9*s))))
    # 下段常被车和路缘挡住，高一截再看一次。
    body=np.max([m[round(v*s):round((v+1.4)*s)].mean(0) for v in (.3,.6,1)],0)>.55
    body=nd.binary_opening(nd.binary_closing(body,np.ones(round(.5*s))),np.ones(round(1.7*s)))
    edge=np.flatnonzero(np.diff(np.r_[False,body,False]))
    out=[]
    for l,r in zip(edge[::2],edge[1::2]):
        rows=m[:,l:r].mean(1)>.45
        top=next((j for j in range(round(.8*s),len(rows)) if not rows[j:j+round(.25*s)].any()),len(rows))
        # 矮的是百叶。
        if a+top>=(street+2.4)*s:out.append((float(l/s),float(r/s),float((a+top)/s)))
    return out


def survey(root,pack,name,im,prepare,defer=False):
    import rows
    side=name[0]
    info={}
    boxes=holes.detect(root,side,meta=pack,im=im,info=info)
    pic=im.crop((44,44,im.width-44,im.height-44))
    if side in 'NW':
        from PIL import Image
        pic=pic.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    scale=(max(im.size)-88)/max(pack['bounds'][1][int(side in 'EW')],pack['bounds'][1][2])
    old=rows.scan(pic,side,scale,pack) if info['valid'].any() else []
    merged,weak=combine(side,boxes,old,info)
    result=merged,weak,info['grey'],old,info
    # 闸片只有七八厘米，要在原分辨率上看。
    info['shutters']=shutters(np.asarray(pic.convert('L'))[::-1],scale,info.get('street',0)) if info['valid'].any() else []
    if defer:return result
    return finish(root,pack,[result],{name:im},prepare)[0]


def finish(root,pack,results,views,prepare,resample=None):
    import regular
    raw={name[0]:result for name,result in zip(views,results)}
    walls=regular.regularize(pack,raw)
    import bays
    walls=bays.integrate(pack,walls,views,resample,root)
    out=[]
    for name,im in views.items():
        side=name[0]
        groups=walls[side]
        _,weak,grey,old,_=raw[side]
        paint(reduced(im),pack['bounds'],name,groups,prepare,pack.get('bearings')).save(root/(name+'.jpg'),quality=91)
        out.append((groups,weak,grey,old))
    return out


def reduced(im):
    from PIL import Image
    scale=1512/(max(im.size)-88)
    size=tuple(round((v-88)*scale) for v in im.size)
    out=Image.new('RGB',tuple(v+88 for v in size),'#eef2f6')
    out.paste(im.resize(size,Image.Resampling.BILINEAR,box=(44,44,im.width-44,im.height-44)),(44,44))
    return out
