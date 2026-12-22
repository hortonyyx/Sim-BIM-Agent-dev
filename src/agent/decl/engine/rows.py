"""正射图窗排。坐标沿 X（南北面）或 Y（东西面）递增，标高向上，单位米。"""
from pathlib import Path
import json, math, time, warnings
import numpy as np
from scipy import ndimage as nd
def find_peaks(*args,**kwargs):
    from scipy.signal import find_peaks as peaks
    return peaks(*args,**kwargs)
from concurrent.futures import ThreadPoolExecutor
from PIL import Image, ImageDraw, ImageFont

SIDES=('South','North','East','West')

def runs(mask):
    return np.flatnonzero(np.diff(np.r_[False,mask,False])).reshape(-1,2)

def chains(c,low,high,tol,minlen):
    """在有缺项的有序中心线上找等差段。"""
    choices=[]
    for i,x in enumerate(c):
        for j in range(i+1,len(c)):
            d=c[j]-x
            if d>high: break
            if d<low: continue
            ids=[i,j]
            for k in range(j+1,len(c)):
                delta=c[k]-x
                if delta>d*len(ids)+tol: break
                if abs(delta-d*len(ids))<=tol:
                    d=delta/len(ids)
                    ids.append(k)
            if len(ids)>=minlen: choices.append(ids)
    used=set()
    for ids in sorted(choices,key=len,reverse=True):
        if used.isdisjoint(ids):
            used.update(ids)
            yield np.array(ids)

def lattice(v):
    i=np.arange(len(v))
    if len(v)==1:return v[0],0
    step=np.dot(v-v.mean(),i-i.mean())/np.dot(i-i.mean(),i-i.mean())
    return v.mean()-step*i.mean(),step

def tracks(g,s):
    # 不同宽度的竖向采样线独立投票。谷宽取半高处，避免窗框把一排分成两排。
    hits=[]
    for span in (.72,2.6):
        k=max(2,round(span*s))
        a=nd.uniform_filter1d(g,k,axis=1)[:,k//2::max(2,k//2)]
        a=nd.gaussian_filter1d(a,.155*s,axis=0)
        for v in a.T:
            if np.ptp(v)<15:continue
            _,p=find_peaks(-v,distance=2.23*s,prominence=15,width=(.63*s,3.5*s),wlen=max(2,int(5*s)))
            c=(p['left_ips']+p['right_ips'])/2
            for ids in chains(c,2.5*s,5.3*s,.46*s,3):
                y,d=lattice(c[ids])
                hits.append((y,d,len(ids),np.median(p['widths'][ids]),np.mean(p['prominences'][ids])))
    groups=[]
    for y,d,n,h,q in sorted(hits,key=lambda a:-a[2]*a[4]**.42):
        best=None
        for group in groups:
            a,b,m,_,_=group[0]
            off=round((y-a)/b)
            if off>m or off+n<0 or abs(b-d)>.23*s:continue
            if max(abs(y-a-off*b),abs(y-a-off*b+(n-1)*(d-b)))<.62*s:
                best=group
                break
        if best is None:
            best=[]
            groups.append(best)
        best.append((y,d,n,h,q))
    for group in groups:
        if len(group)<2: continue
        a,b=group[0][:2]
        votes={}
        for y,d,n,h,q in group:
            for j in range(n):votes.setdefault(round((y-a)/b)+j,[]).append(y+j*d)
        ids=np.arange(min(votes),max(votes)+1)
        counts=np.array([len(votes.get(i,[])) for i in ids])
        for l,r in runs(counts>=max(2,counts.max()*.14)):
            if r-l<3:continue
            c=np.array([np.median(votes[i]) for i in ids[l:r]])
            y,d=lattice(c)
            if d<=0: continue
            yield y+np.arange(len(c))*d,d,np.median([v[3] for v in group])

def sample(prefix,lo,hi):
    a,b=np.rint([lo,hi]).astype(int).clip(0,len(prefix)-1)
    return (prefix[b]-prefix[a])/np.maximum(1,b-a)[:,None]

def bands(g,s):
    prefix=np.vstack([np.zeros((1,g.shape[1]),'f'),g.cumsum(0)])
    candidates=[]
    for c,d,h in tracks(g,s):
        h=np.clip(h,.25*d,.74*d)
        inner=sample(prefix,c-h*.36,c+h*.36)
        outer=(sample(prefix,c-d*.52,c-d*.4)+sample(prefix,c+d*.4,c+d*.52))/2
        diff=nd.gaussian_filter1d(outer-inner,.09*s,axis=1)
        score=np.median(diff,axis=0)
        # 同一列的多数楼层都须有实测明暗差。
        local=nd.maximum_filter1d(score,round(3*s))
        mask=(score>np.maximum(13,.37*local)) & ((diff>10).mean(0)>.57)
        mask=nd.binary_closing(mask,np.ones(max(2,round(.23*s))))
        for l,r in runs(mask):
            if r-l<.54*s:continue
            q=np.median(score[l:r])
            if q<17 or np.median(inner[:,l:r])>167:continue
            profile=g[:,l:r].mean(1)
            grad=nd.gaussian_filter1d(profile,max(.8,.07*s),order=1)
            def edge(sign):
                delta=np.arange(round(.2*h),round(min(.46*d,.78*h))+1)
                idx=np.rint(c[:,None]+sign*delta).astype(int).clip(0,len(g)-1)
                vals=grad[idx]*sign
                peak=vals.mean(0).argmax()
                close=abs(delta-delta[peak])<=.26*s
                col=np.argmax(np.where(close,vals,-np.inf),1)
                return idx[np.arange(len(c)),col]+.5,vals[np.arange(len(c)),col]
            bot,u=edge(-1)
            top,v=edge(1)
            good=(diff[:,l:r].mean(1)>max(9,.3*q))&(np.minimum(u,v)*s>29)
            good[1:-1]|=good[:-2]&good[2:]&(diff[1:-1,l:r].mean(1)>8)
            for i,j in runs(good):
                if j-i<3:continue
                lower=bot[i:j]
                upper=top[i:j]
                a,b=lattice((lower+upper)/2)
                height=np.median(upper-lower)
                if height<.65*s or height>.85*b:continue
                # 窄缝、栏杆和密百叶不能仅靠周期认窗。
                inside=inner[i:j,l:r]
                if np.std(inside,axis=1).mean()<2 and q<32:continue
                candidates.append([l,r,a,b,height,j-i,q])
    return candidates

def combine(boxes,s):
    # 多个投票序列可能解释同一片像素。优先长序列。
    keep=[]
    for t in sorted(boxes,key=lambda v:-v[5]*v[6]**.35):
        x,X,c,d,h,n,q=t
        if any(min(X,R)-max(x,L)>.45*min(X-x,R-L) and
               min(c+(n-1)*d,C+(N-1)*D)-max(c,C)>-.45*(h+H)
               for L,R,C,D,H,N,Q in keep):continue
        keep.append(t)
    groups=[]
    for t in sorted(keep):
        x,X,c,d,h,n,q=t
        for group in groups:
            L,R,C,D,H,N,Q=group[0]
            if n==N and max(abs(c-C),abs(c-C+(n-1)*(d-D)),abs(h-H),abs(X-x-R+L))<.32*s:
                group.append(t)
                break
        else: groups.append([t])
    for group in groups:
        data=np.array(group)
        centers=data[:,:2].mean(1)
        ids=list(chains(centers,.68*s,9*s,.24*s,2))
        ids.extend([np.array([i]) for i in range(len(data)) if all(i not in k for k in ids)])
        for k in ids:
            _,_,c,d,h,n,q=np.median(data[k],axis=0)
            w=np.median(data[k,1]-data[k,0])
            x,p=lattice(centers[k])
            if len(k)>1 and p<w:continue
            yield x-w/2,w,p,len(k),c-h/2,h,d,int(n),q

def maxrect(mask):
    best=(0,None)
    hist=np.zeros(mask.shape[1],int)
    for j,line in enumerate(mask):
        hist=(hist+1)*line
        stack=[]
        for i,h in enumerate(hist.tolist()+[0]):
            a=i
            while stack and stack[-1][1]>h:
                a,b=stack.pop()
                if b*(i-a)>best[0]:best=(b*(i-a),(a,i,j+1-b,j+1))
            if h and (not stack or stack[-1][1]<h):stack.append((a,h))
    return best

def curtains(rgb,g,s,taken):
    # 半米小格，玻璃须有连续的双向框线。以矩形覆盖，避开灰块和饱和广告。
    k=max(3,round(.55*s))
    m,n=np.array(g.shape)//k
    if min(m,n)<5:return
    def pool(v):
        return v[:m*k,:n*k].reshape(m,k,n,k).mean((1,3))
    r,a,b=[pool(t.astype('f')) for t in rgb.transpose(2,0,1)]
    valid=(pool(g)<169)&(b>=r-4)&(a>=r-6)&(np.abs(b-r)<86)
    def lines(axis):
        dif=np.diff(g,axis=axis,prepend=g.take([0],axis=axis))
        return pool(abs(nd.uniform_filter1d(dif,k,axis=1-axis))>4)
    def smooth(v):return nd.uniform_filter(v.astype('f'),9)
    vx,vy=map(smooth,(lines(1),lines(0)))
    tone=smooth(valid)
    cool=smooth(b-r>9)
    texture=(vx>.029)&(vy>.032)
    neutral=(vx>.085)&(vy>.095)
    mask=(tone>.54)&texture&((cool>.14)|neutral)
    mask=nd.uniform_filter(mask.astype('f'),13)>.3
    mask=nd.binary_closing(mask,np.ones((15,11)),border_value=1)&(tone>.46)
    mask&=nd.uniform_filter((texture & (tone>.55)).astype('f'),11)>.18
    mask&=smooth(pool(g==128)>.95)<.48
    mask=nd.uniform_filter(mask.astype('f'),9)>.32
    mask&=(smooth(pool(g>222))<.3)&(smooth(pool(g==128)>.95)<.35)
    for l,r0,z,Z in taken:
        mask[max(0,int(z/k)-1):int(Z/k)+1,max(0,int(l/k)-1):int(r0/k)+1]=False
    for _ in range(5):
        area,box=maxrect(mask)
        if area*(k/s)**2<85:break
        l,t,u,v=box
        mask[u:v,l:t]=False
        if (t-l)*k<3*s or (v-u)*k<7*s:continue
        if (v-u)*k<12*s and ((t-l)>2*(v-u) or np.mean(tone[u:v,l:t])<.73):continue
        if np.mean(tone[u:v,l:t])<.64:continue
        yield l*k,t*k,u*k,v*k,float(np.mean(cool[u:v,l:t]))

def panes(g,s):
    # 同层方窗。只保留有墙垛且横向等距的暗块。
    blur=nd.gaussian_filter(g,.07*s)
    zone=nd.maximum_filter(blur,max(3,round(2.6*s)))
    mask=(zone-blur>39)&(blur<148)
    labels,_=nd.label(mask)
    rect=[]
    for i,(y,x) in enumerate(nd.find_objects(labels),1):
        l,r=x.start,x.stop
        u,v=y.start,y.stop
        w,h=r-l,v-u
        if not (.56*s<w<5*s and .68*s<h<3.2*s and .32<w/h<3.8):continue
        if (labels[y,x]==i).mean()<.75:continue
        border=round(.22*s)
        if min(l,u)<border:continue
        frame=blur[u-border:v+border,l-border:r+border]
        q=min(t.mean() for t in (frame[:border],frame[-border:],frame[:,:border],frame[:,-border:]))-blur[y,x].mean()
        if q>=36 and min(frame[:border].mean(),frame[-border:].mean())>119:rect.append((l+w/2,u+h/2,w,h,q))
    while rect:
        a=rect.pop()
        group=[a]
        for t in rect.copy():
            if max(abs(x-y) for x,y in zip(t[1:4],a[1:4]))<.24*s:
                group.append(t)
                rect.remove(t)
        group=np.array(sorted(group))
        for ids in chains(group[:,0],.8*s,8*s,.18*s,3):
            _,z,w,h,q=np.median(group[ids],axis=0)
            x,p=lattice(group[ids,0])
            if p-w>.21*s:yield x-w/2,w,p,len(ids),z-h/2,h,0,1,q

def faces(meta,side,z):
    """在截面上做深度测试，取该视图可见、法向最接近的面。"""
    j=int(side in 'EW')
    sign=1 if side in 'NE' else -1
    edges=[]
    for section in meta.get('outlines',[]):
        if not section['z'][0]<=z<section['z'][1]:continue
        for item in section['polygons']:
            ring=item['outer']
            for a,b in zip(ring,ring[1:]+ring[:1]):
                if a[j]>b[j]:a,b=b,a
                if b[j]-a[j]<.02:continue
                slope=(b[1-j]-a[1-j])/(b[j]-a[j])
                edges.append((a[j],b[j],slope,a[1-j]-slope*a[j]))
    cuts=sorted(set(x for e in edges for x in e[:2]))
    parts=[]
    for l,r in zip(cuts,cuts[1:]):
        x=(l+r)/2
        e=max((e for e in edges if e[0]<x<e[1]),key=lambda e:sign*(e[2]*x+e[3]),default=None)
        if e is None:continue
        if parts and parts[-1][2]==e:parts[-1][1]=r
        else:parts.append([l,r,e])
    return parts

def split(meta,side,l,r,z):
    parts=faces(meta,side,z)
    if not parts:
        yield l,r,None
        return
    # 忽略细装饰线。45°附近按较大投影择一。
    for a,b,(_,_,m,c) in parts:
        x,X=max(a,l),min(b,r)
        if X-x<.42 or abs(m)>1 or (abs(m)==1 and side in 'EW'):continue
        def xy(v):return [v,m*v+c][::(-1 if side in 'EW' else 1)]
        yield x,X,[xy(x),xy(X)]

def stripes(g,s):
    if min(g.shape)<4:return False
    profile=g.mean(1)
    peaks=find_peaks(profile,prominence=8,distance=max(1,.08*s))[0]
    return len(peaks)>=4 and np.median(np.diff(peaks))<.33*s

def slots(g,s):
    """高窄连窗。两侧要有亮墙，内部要有横框。"""
    k=max(2,round(.18*s))
    blur=nd.uniform_filter(g,(k,k))
    mask=(blur<128)&(nd.maximum_filter1d(blur,round(5*s),axis=1)-blur>47)
    mask=nd.minimum_filter1d(nd.maximum_filter1d(mask,2*k,axis=0),2*k,axis=0)
    labels,_=nd.label(mask)
    for i,(y,x) in enumerate(nd.find_objects(labels),1):
        h,w=y.stop-y.start,x.stop-x.start
        if not (.7*s<w<4*s and h>max(3*w,6*s)):continue
        if (labels[y,x]==i).mean()<.84:continue
        if x.start<k or x.stop+k>g.shape[1]:continue
        profile=g[y,x].mean(1)
        if min(g[y,x.start-k:x.start].mean(),g[y,x.stop:x.stop+k].mean())<profile.mean()+32:continue
        if len(find_peaks(profile,prominence=12,distance=.45*s)[0])>=2:
            yield x.start,x.stop,y.start,y.stop

def grid_lines(gray,s):
    """幕墙内分格辅助读数。只返回方向一致的线，不能据此断言是独立窗。"""
    def lines(a):
        if min(a.shape)<4:return []
        detail=a-nd.gaussian_filter1d(a,max(1,s*.19),axis=1)
        profile=np.abs(detail.mean(0))+.4*np.abs(detail).mean(0)
        ids=find_peaks(profile,prominence=2,distance=max(1,.54*s))[0]
        return (ids+.5).tolist()
    return lines(gray),lines(gray.T)

def scan(pic,side,s,meta=None):
    """输入为向右递增、向下递减的净裁图。"""
    rgb=np.asarray(pic.convert('RGB'))[::-1]
    g=np.asarray(pic.convert('L'),dtype='f')[::-1]
    rows=[]
    taken=[]
    def add(kind,l,r,z,Z,conf,count=1,pitch=0,num=1,step=0,*,block=False):
        end=Z+(num-1)*step
        for x,X,xy in split(meta or {},side,l/s,r/s,(z+end)/(2*s)):
            if block and kind in ('curtain','vertical') and (X-x)*(end-z)/s<65:continue
            if kind=='band' and X-x<min(1.5,(r-l)*.4/s):continue
            p=pitch/s
            w=(r-l)/s-(count-1)*p
            ratio=math.dist(*xy)/(X-x) if xy else 1
            if count>1:
                i=max(0,math.ceil((x-l/s-.12)/p))
                j=min(count-1,math.floor((X-l/s-w+.12)/p))
                if j<i:continue
                x=l/s+i*p
                X=l/s+j*p+w
                n=j-i+1
            else:n=1
            if kind=='curtain' and X-x<1.4:continue

            row=dict(side=side,kind=kind,z=[z/s,end/s],start=x,stop=X,count=n,pitch=p if n>1 else 0,
                     width=X-x-(n-1)*p,sill=z/s,head=Z/s,repeat=num,rise=step/s,
                     confidence=conf)
            if xy and count>1:
                u,v=xy
                xy=[[a+(b-a)*(t-u[int(side in 'EW')])/(v[int(side in 'EW')]-u[int(side in 'EW')]) for a,b in zip(u,v)] for t in (x,X)]
            if xy:
                row['segment_xy']=xy
                if ratio>1.001:
                    row['along_width']=row['width']*ratio
                    row['along_pitch']=p*ratio
            rows.append(row)
    for group in (combine(bands(g,s),s),panes(g,s)):
        for x,w,p,n,z,h,d,m,q in group:
            r=x+(n-1)*p+w
            Z=z+(m-1)*d+h
            if any(min(r,b)-max(x,a)>.35*(r-x) and min(Z,v)-max(z,u)>.3*(Z-z) for a,b,u,v in taken):continue
            if m>1 and m<6 and (n<3 or q<36):continue
            if m==1 and n<4:continue
            if m>=6 and n==1 and w<.88*s and q<35:continue
            if m>=6 and m<10 and q<27:continue
            if m>1 and q<20:continue
            if m>1 and h<.28*d and w>3*h: q=min(q,19)
            kind='band' if w>3.1*h else 'window'
            tile=g[int(z):int(z+h),int(x):int(x+w)]
            if stripes(tile,s):kind='louver'
            blue=rgb[int(z):int(Z),int(x):int(r)]
            neutral=np.mean(blue[:,:,2].astype('f')-blue[:,:,0])<4
            conf=min(.94,.38+min(.26,q/210)+min(.22,m*.025)+.04*min(3,n))
            if m>1 and h<.28*d:conf=min(conf,.42)
            if neutral and n==1:conf=min(.48,conf)
            if kind=='louver':conf=.22
            if n==1 and m<10 and q<33:conf=min(conf,.52)
            add(kind,x,r,z,z+h,conf,n,p,m,d)
            taken.append((x,r,z,Z))
    for l,r,z,Z in slots(g,s):
        if any(min(r,b)>max(l,a) and min(Z,v)>max(z,u) for a,b,u,v in taken):continue
        kind='louver' if stripes(g[z:Z,l:r],s) else 'vertical'
        add(kind,l,r,z,Z,.22 if kind=='louver' else .57)
        taken.append((l,r,z,Z))
    for l,r,z,Z,cool in curtains(rgb,g,s,taken):
        kind='vertical' if r-l<4.5*s and Z-z>3*(r-l) else 'curtain'
        if stripes(g[z:Z,l:r],s):kind='louver'
        add(kind,l,r,z,Z,.22 if kind=='louver' else .43+.32*cool,block=True)
    for row in rows:
        # 玻璃上的楼影也有周期。检查窗排周边是否缺少亮墙或大面积偏蓝。
        x,X,z,Z=[round(v*s) for v in (row['start'],row['stop'],*row['z'])]
        pad=round(1.3*s)
        field=rgb[max(0,z-pad):Z+pad,max(0,x-pad):X+pad]
        tone=g[max(0,z-pad):Z+pad,max(0,x-pad):X+pad]
        reasons=[]
        if row['kind']=='louver': reasons.append('疑似百叶')
        if row['kind'] in ('curtain','vertical'): reasons.append('玻璃分界待核')
        elif field.size and ((tone>155).mean()<.18 or
                (field[:,:,2].astype(int)-field[:,:,0]>12).mean()>.62):
            reasons.append('暗面或反射楼影')
        if row['confidence']<.55 and not reasons: reasons.append('明暗证据弱')
        row.update(uncertain=bool(reasons),why='、'.join(reasons))
    def clean(v):
        if isinstance(v,list):return [clean(a) for a in v]
        return round(float(v),4) if isinstance(v,(np.integer,np.floating,float)) else v
    return [dict(id=side+str(i),**{k:clean(v) for k,v in row.items()}) for i,row in enumerate(rows,1)]

def draw(pic,side,s,rows,path,pad=44):
    im=pic.convert('RGB')
    pen=ImageDraw.Draw(im, "RGBA")
    font=ImageFont.load_default(size=15)
    used=[]
    def point(x,z):
        return round(im.width-pad-x*s if side in 'NW' else pad+x*s),round(im.height-pad-z*s)
    labels=[]
    for t in rows:
        color={'curtain':'#40edff','band':'#ffce41','window':'#90ff60','vertical':'#ff9fee','louver':'#ff765a'}[t['kind']]
        for j in range(t['repeat']):
            for i in range(t['count']):
                x=t['start']+i*t['pitch']
                y=j*t['rise']
                a,b=point(x,y+t['head'])
                c,d=point(x+t['width'],y+t['sill'])
                pen.rectangle((min(a,c),b,max(a,c),d),outline=color+"cc",width=1)
        # 标签放窗间或整排外沿，避开标尺。短引线指向首个框。
        x,y=point((t['start']+t['stop'])/2,t['head'])
        labels.append((x,y,color,t['id']+('?' if t['uncertain'] else '')))
    for x,y,color,name in labels:
        w=round(pen.textlength(name,font)/2)+4
        u=max(32+w,min(im.width-18-w,x))
        for delta in range(0,im.height*2,22):
            v=y-11+(delta//2 if delta%44==0 else -(delta+22)//2)
            if 34<=v<=im.height-36 and all(abs(v-b)>20 or abs(u-a)>w+r for a,b,r in used):break
        else: v=max(34,min(im.height-36,y-11))
        used.append((u,v,w))
        if abs(v-y)>13 or u!=x:pen.line((x,y,u,v),fill=color,width=1)
        pen.rounded_rectangle((u-w,v-10,u+w,v+10),3,fill='#081c2cdc',outline=color,width=1)
        pen.text((u,v),name,font=font,anchor='mm',fill='white')
    im.save(path,quality=82)

def raster(root,name):
    path=root/(name+'.webp')
    return path if path.exists() else root/(name+'.png')

def detect(pack,out=None,*,meta=None,views=None,ruler=None):
    """复用备料中的未标注图。独立运行也可从 pack 读 PNG 并重画原四张 JPG。"""
    root=Path(pack)
    if meta is None:meta=json.loads((root/'pack.json').read_bytes())
    if out:
        out=Path(out)
        out.mkdir(exist_ok=True,parents=True)
        if ruler is None:
            if __package__: from .prepare import ruler
            else: from prepare import ruler
    def side_rows(name):
        side=name[0]
        if views is None:
            with Image.open(raster(root,name)) as src: im=src.convert('RGB')
        else: im=views[name]
        s=(max(im.size)-88)/max(meta['bounds'][1][int(side in 'EW')],meta['bounds'][1][2])
        pic=im.crop((44,44,im.width-44,im.height-44))
        if side in 'NW':pic=pic.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        rows=scan(pic,side,s,meta)
        if out:draw(ruler(im,meta['bounds'],name,meta.get('bearings')),side,s,rows,out/(name+'.jpg'))
        return rows
    with warnings.catch_warnings(), ThreadPoolExecutor(max_workers=4) as pool:
        warnings.filterwarnings('ignore',message='some peaks have a prominence of 0')
        result=[row for group in pool.map(side_rows,SIDES) for row in group]
    if out:(out/'rows.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8-sig')
    return result

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('pack')
    parser.add_argument('out',nargs='?',default='.')
    args=parser.parse_args()
    start=time.perf_counter()
    found=detect(args.pack,args.out)
    print(len(found),round(time.perf_counter()-start,3),'s')
