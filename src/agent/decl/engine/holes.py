"""正射贴图洞口候选。S/N 沿 X、E/W 沿 Y 递增，Z 向上，单位米。"""
from pathlib import Path
import copy
import json
import math
import re
import numpy as np
from scipy import ndimage as nd
from PIL import Image

NAMES = {s[0]:s for s in ('South','North','East','West')}


def _box(side,kind,x,X,z,Z,q):
    return dict(side=side,kind=kind,x=[round(float(x),3),round(float(X),3)],
                z=[round(float(z),3),round(float(Z),3)],confidence=round(float(q),3))


def _read(pack,side,meta=None,im=None):
    root=Path(pack)
    name=NAMES[side]
    if meta is None:meta=json.loads((root/'pack.json').read_bytes())
    width,height=np.diff(meta['bounds'],axis=0)[0,[int(side in 'EW'),2]]
    if (root/(name+'.npz')).exists():
        with np.load(root/(name+'.npz')) as cache:grid,wall=cache['data']
    else:grid,wall=np.load(root/(name+'.npy'),allow_pickle=False)
    if im is None:
        from rows import raster
        with Image.open(raster(root,name)) as original:im=original.convert('RGB')
    if im is not None:
        scale=min(12,(max(im.size)-88)/max(width,height))
        size=tuple(max(1,round(v*scale)) for v in (width,height))
        pic=im.resize(size,Image.Resampling.BILINEAR,box=(44,44,im.width-44,im.height-44))
        rgb=np.asarray(pic.convert('RGB'))[::-1,::-1 if side in 'NW' else 1]
    street=(meta.get('street',{}).get(side) or {}).get('z_m',0) or 0
    return rgb,scale,grid,wall,street,width,height


def _parts(mask):
    labels,_=nd.label(mask)
    for i,(y,x) in enumerate(nd.find_objects(labels),1):
        yield x.start,x.stop,y.start,y.stop,(labels[y,x]==i).mean()


def _runs(mask):
    return np.flatnonzero(np.diff(np.r_[False,mask,False])).reshape(-1,2)


def _courses(gray,s):
    # 在很多窄条上测两侧半高处，聚合同标高的票，不要求连续三层。
    from scipy.signal import find_peaks
    stride=max(1,round(.25*s))
    v=nd.uniform_filter1d(gray,round(.6*s),axis=1)[:,::stride]
    v=nd.gaussian_filter1d(v,.14*s,axis=0)
    edges=[]
    for line in v.T:
        _,q=find_peaks(-line,prominence=14,width=(.48*s,3.25*s),distance=1.8*s)
        edges.extend(zip(q['left_ips'],q['right_ips'],q['prominences']))
    if not edges:return
    l,h,q=np.array(edges).T
    good=np.ones(len(q),bool)
    step=round(.25*s)
    votes=np.zeros((len(gray)//step+2,round(4*s/step)+2))
    index=(np.rint((l+h)/2/step).astype(int),np.rint((h-l)/step).astype(int))
    np.add.at(votes,index,np.sqrt(np.minimum(q,90)))
    votes=nd.uniform_filter(votes,3,mode='constant')*9
    for i in np.argsort(-votes.ravel()):
        a,b=np.unravel_index(i,votes.shape)
        if votes[a,b]<19:break
        if votes[a,b]<votes[max(0,a-1):a+2,max(0,b-1):b+2].max():continue
        use=good&(abs((l+h)/2-a*step)<.41*s)&(abs(h-l-b*step)<.54*s)
        if use.sum()*stride<1.05*s:continue
        u,v=np.rint(np.median([l[use],h[use]],axis=1)).astype(int)
        good[use]=False
        if u>.48*s and v<len(gray)-.48*s:yield u,v


def _windows(gray,valid,cool,s):
    k=round(.4*s)
    candidates=[]
    for u,v in _courses(gray,s):
        t=v-u
        mid=gray[u+t//6:v-t//6].mean(0)
        low=gray[u-k:u].mean(0)
        high=gray[v:v+k].mean(0)
        surround=(low+high)*.5
        diff=nd.uniform_filter1d(surround-mid,3)
        mask=(diff>np.maximum(9,nd.maximum_filter1d(diff,round(2.3*s))*.29))&(np.minimum(low,high)>mid+2)
        gap=max(1,round(.17*s))
        mask=nd.minimum_filter1d(nd.maximum_filter1d(mask,gap),gap)
        # 反射高光或细竖梃打断了长带；仅在断口没有亮墙垛时接回。
        spans=[]
        for l,r in _runs(mask):
            if spans:
                a,b=spans[-1]
                if (l-b<1.4*s and mid[b:l].mean()<.87*surround[max(a,b-k):l+k].mean()
                        and max(b-a,r-l)>1.6*t):
                    spans[-1]=(a,r)
                    continue
            spans.append((l,r))
        for l,r in spans:
            w=r-l
            if w<.63*s or valid[u-k:v+k,l:r].mean()<.97:continue
            q=diff[l:r].mean()
            light=surround[l:r].mean()
            blue=cool[u-k:v+k,l:r].mean()
            if q<11 or light<62 or blue < -35:continue
            left=mid[max(0,l-k):l]
            right=mid[r:r+k]
            jamb=min(left.mean() if left.size else 0,right.mean() if right.size else 0)-mid[l:r].mean()
            if w<2.6*t and (jamb<7 or jamb<.2*q):
                # 玻璃交界处一侧窗垛可能极窄，检查局部边峰。
                if q<48 or not left.size or not right.size:continue
                if min(left.max(),right.max())<mid[l:r].mean()+.32*q:continue
            candidates.append((l,r,u,v,q,light,blue,jamb))
    if not candidates:return
    L,R,U,V,*_=np.array(candidates).T
    scored=[]
    for l,r,u,v,q,light,blue,jamb in candidates:
        t,w=v-u,r-l
        tol=.32*s+.04*w
        match=(abs(V-U-t)<.37*s)&(abs(R-L-w)<tol)
        horizontal=match&(U==u)&(V==v)&(abs(L-l)<max(12*s,3*w))
        vertical=match&(abs(L-l)<tol)&(abs(U-u)<18*s)&(abs(U-u)>2.25*s)
        nh,nv=int(horizontal.sum()-1),int(vertical.sum())
        repeated=nh>=2 or nv>=2 or nh+nv>=2
        long=w>5*s and t>.8*s and q>21 and light>112
        if not repeated and not long and (q<38 or light<113 or (not nv and not nh and (jamb<33 or t<.86*s))):continue
        if light<99 and q<27 and not repeated:continue
        if blue>24 and q<48 and nv<2:continue
        if w>2.6*t and not nv and not nh and not long:continue
        if t<.83*s and not nv and (w<3*s or nh<2):continue
        if t>2.65*s and q<60 and not nv:continue
        if light<104 and blue>6 and (jamb<14 or w>2.6*t or q<22):continue
        conf=min(.97,.38+min(.29,q/190)+.09*min(3,nh+nv)+.05*(jamb>16))
        merit=conf+min(.24,.04*(nh+nv))+.12*min(2,t/s)+.06*min(5,w/s)
        scored.append((merit,l,r,u,v,conf))
    taken=np.zeros_like(valid)
    for _,l,r,u,v,q in sorted(scored,reverse=True):
        if taken[u:v,l:r].mean()>.17:continue
        taken[u:v,l:r]=True
        yield l,r,u,v,q


def _complete(gray,valid,s,windows):
    # 上下排提供左右边界，只有本排确有两条明暗边才可补。按宽度优先，消掉碎框。
    if not windows:return []
    groups={}
    for l,r,u,v,q in windows:groups.setdefault((u,v),[]).append((l,r,q))
    k=round(.43*s)
    out=[]
    for (u,v),items in groups.items():
        t=v-u
        mid=gray[u+t//6:v-t//6].mean(0)
        lo,hi=gray[u-k:u].mean(0),gray[v:v+k].mean(0)
        diff=(lo+hi)/2-mid
        proposals=[]
        for l,r,a,b,q in windows:
            if abs(b-a-t)>.42*s or (a!=u and abs(a-u)>12*s):continue
            if a!=u:
                if q<.74 or valid[u-k:v+k,l:r].mean()<.98:continue
                if any(min(h,r)-max(x,l)>.75*(r-l) for x,h,_ in items):continue
                contrast=diff[l:r].mean()
                if contrast<11 or min(lo[l:r].mean(),hi[l:r].mean())<mid[l:r].mean()+5:continue
                if (diff[l:r]>8).mean()<.52:continue
                if r-l<3*t:
                    if l<k or r+k>len(mid):continue
                    if min(mid[l-k:l].mean(),mid[r:r+k].mean())<mid[l:r].mean()+8:continue
                elif (lo[l:r]+hi[l:r]).mean()<198:continue
                q=.64
            proposals.append((q+.36*np.log((r-l)/s),l,r,q))
        used=np.zeros(len(mid),bool)
        for _,l,r,q in sorted(proposals,reverse=True):
            if used[l:r].any():continue
            used[l:r]=True
            out.append((l,r,u,v,q))
    return out


def _doors(gray,valid,s,street):
    # 由街面往上找暗入口，需两侧门垛和上沿同时成立。
    base=max(0,round(street*s))
    if len(gray)<base+2.4*s:return
    k=round(.46*s)
    line=nd.uniform_filter1d(gray[base+2*k:base+5*k].mean(0),k)
    threshold=np.minimum(105,nd.maximum_filter1d(line,round(10*s))*.73)
    dark=line<threshold
    # 在整体阴暗的门厅内，按局部亮度将各入口分开。
    dark&=(line<38)|(nd.uniform_filter1d(line,round(6*s))>49)
    gap=round(.5*s)
    dark=nd.minimum_filter1d(nd.maximum_filter1d(dark,gap),gap)
    spans=[]
    for l,r in _runs(dark):
        if r-l<1.48*s or l<k or r+k>len(line):continue
        if spans and l-spans[-1][1]<2.25*s and min(r-l,spans[-1][1]-spans[-1][0])>2.7*s:
            a,h=spans[-1]
            if line[h:l].mean()<95 and gray[base+5*k:base+7*k,h:l].mean()<86 and line[a:r].mean()>42:
                spans[-1]=(a,r)
                continue
        spans.append((l,r))
    for l,r in spans:
        # 收到洞内与墙面的半高线，避开暗檐和入口旁的阴影。
        mid=gray[base+3*k:base+6*k,l:r].mean(0)
        ranges=list(_runs(nd.uniform_filter1d(mid,k)<np.percentile(mid,25)+28))
        if ranges:
            a,h=max(ranges,key=lambda t:t[1]-t[0])
            if h-a>max(1.5*s,.65*(r-l)) and mid[a:h].mean()<line[l:r].mean()-9 and line[l:r].mean()<62:
                l,r=l+a,l+h
        shade=line[l:r].mean()
        edge=min(line[l-k:l].mean(),line[r:r+k].mean())-shade
        if edge<12 or shade>85:continue
        profile=gray[base:base+round(8*s),l:r].mean(1)
        jump=nd.uniform_filter1d(profile,k)
        strength=jump[k:]-jump[:-k]
        a=round(1.95*s)-k//2
        if a>=len(strength):continue
        i=a+np.argmax(strength[a:]*np.exp(-np.arange(len(strength)-a)/(3*s)))
        v=base+i+k//2
        if strength[i]<13 or valid[base:v,l:r].mean()<.92 or (profile[:k].mean()>shade+86 and r-l<4*s):continue
        yield l,r,base,v,min(.91,.42+min(edge,strength[i])/145+.09*(r-l>3*s))


def _maxrect(mask):
    # 每行维护柱状图的单调栈，找全为真的最大矩形。
    best=0,None
    heights=np.zeros(mask.shape[1],int)
    for z,row in enumerate(mask,1):
        heights=(heights+1)*row
        stack=[]
        for i,h in enumerate(heights.tolist()+[0]):
            x=i
            while stack and stack[-1][1]>h:
                x,t=stack.pop()
                if (i-x)*t>best[0]:best=(i-x)*t,(x,i,z-t,z)
            if h and (not stack or stack[-1][1]<h):stack.append((x,h))
    return best


def _glass(gray,valid,cool,s,grid,wall,windows):
    # 半米格上先扣掉成排窗，再连成玻璃大块。网格只提供证据，不作分格。
    size=tuple((np.array(grid.shape[::-1])+1)//2)
    def pool(a):
        return np.array(Image.fromarray(a.astype('f')).resize(size,Image.Resampling.BOX))
    def smooth(a,n=11):return nd.uniform_filter(a.astype('f'),n)
    dark=smooth(pool(gray<126))
    tone=smooth(pool(cool>6))
    neutral=smooth(pool(cool>-12))
    good=pool(valid)>.84
    texture=smooth(pool(abs(gray-nd.uniform_filter(gray,7))>5))
    mask=(dark>.64)&(tone>.33)&(smooth(pool(wall))<.14)
    grid_small=pool(grid)
    mask|=(smooth(grid_small)>.17)&(dark>.59)
    mask|=(neutral>.78)&(dark>.68)&(texture>.23)
    deep=smooth(pool((gray<78)&(cool>13)))
    mask&=(texture>.048)|(deep>.67)
    mask=smooth(mask,15)>.22
    hits=np.zeros_like(mask)
    k=round(.4*s)
    for l,r,u,v,q in windows:
        a,b=gray[u-k:u,l:r],gray[v:v+k,l:r]
        light=(a.mean()+b.mean())/2
        jamb=gray[u:v,max(l-k,0):l]
        repeated=sum(1 for a,b,c,d,_ in windows if c==u and abs((b-a)-(r-l))<.32*s and abs(a-l)<10*s)
        if repeated<3 or r-l>2.4*(v-u) or light<78:
            if light<103 and (not jamb.size or jamb.mean()<92):continue
            if light<118 and cool[u-k:v+k,l:r].mean()>11 and light-gray[u:v,l:r].mean()<32:continue
        if q>.62:
            hits[round(u*2/s):round(v*2/s),round(l*2/s):round(r*2/s)]=True
    mask&=(smooth(hits,9)<.135)&good
    # 反光造成局部不连贯时沿竖向接回，同一范围不能穿过窗排。
    mask|=(nd.minimum_filter1d(nd.maximum_filter1d(mask,35,axis=0),35,axis=0)
           &good&(smooth(hits,9)<.12)&(neutral>.58))
    used=np.zeros_like(mask)
    while True:
        area,box=_maxrect(mask)
        if area<4*86:break
        x,X,z,Z=box
        mask[z:Z,x:X]=False
        if X-x<7 or Z-z<14:continue
        if Z-z<25 and (tone[z:Z,x:X].mean()<.42 or dark[z:Z,x:X].mean()<.73):continue
        if texture[z:Z,x:X].mean()<.105 and deep[z:Z,x:X].mean()<.52 and grid_small[z:Z,x:X].mean()<.12:continue
        if X-x>2*(Z-z) and Z-z<25:continue
        # 吸收同一玻璃上的亮倒影，不能越过灰区、另一块玻璃或密集实窗。
        for dim in range(4):
            while True:
                l,r,u,v=x-(dim==0),X+(dim==1),z-(dim==2),Z+(dim==3)
                if l<0 or u<0 or r>size[0] or v>size[1]:break
                p,q,a,b=[(l,x,u,v),(X,r,u,v),(l,r,u,z),(l,r,Z,v)][dim]
                sl=np.s_[a:b,p:q]
                if (not good[sl].all() or used[sl].any() or hits[sl].mean()>.12 or neutral[sl].mean()<.58
                    or dark[sl].mean()<.46 or (tone[sl].mean()<.23 and texture[sl].mean()<.12)):break
                x,X,z,Z=l,r,u,v
        mask[z:Z,x:X]=False
        used[z:Z,x:X]=True
        yield x/2,X/2,z/2,Z/2,.58


def _slots(gray,valid,s):
    # 高窄连窗，两侧需持续有较亮的墙垛。
    k=round(.42*s)
    m=nd.uniform_filter(gray,(round(1.5*s),k))
    inside=(nd.maximum_filter1d(m,round(4*s),axis=1)-m>32)&(m<130)&valid
    for l,r,u,v,fill in _parts(inside):
        if fill<.81 or not .85*s<r-l<3.8*s or v-u<max(6*s,3*(r-l)):continue
        if l<k or r+k>gray.shape[1]:continue
        mid=m[u:v,l:r].mean(1)
        jamb=np.minimum(m[u:v,l-k:l].mean(1),m[u:v,r:r+k].mean(1))
        if (jamb>mid+24).mean()>.82:yield l,r,u,v,.68


def _join_glass(rects,gray,valid,s):
    # 同宽上下片若中间仍是有效暗面，合为一个包围框，不把倒影分成窗排。
    merged=[]
    for box in sorted(rects,key=lambda b:b[2]):
        l,r,u,v,q=box
        for i,(x,X,z,Z,_) in enumerate(merged):
            overlap=min(r,X)-max(l,x)
            if overlap<.63*max(r-l,X-x) or not -.1<=u-Z<.45*min(r-l,X-x):continue
            a,b=min(l,x),max(r,X)
            sl=np.s_[round(z*s):round(v*s),round(a*s):round(b*s)]
            if valid[sl].mean()<.974 or (gray[sl]<128).mean()<.74:continue
            merged[i]=(a,b,z,v,q)
            break
        else:merged.append(box)
    # 已被大块包住的细边不再输出。
    for l,r,u,v,q in sorted(merged,key=lambda t:-(t[1]-t[0])*(t[3]-t[2])):
        if any((X-x)>2.5*(r-l) and min(v,V)-max(u,U)>.82*(v-u) and
               min(r,X)-max(l,x)>=.5*(r-l) for x,X,U,V,_ in merged):continue
        yield l,r,u,v,q


def _join_bands(windows,gray,s):
    # 长带的倒影能使一段亮过墙面。跨多层汇总长带在横向的连续性。
    groups={}
    for l,r,u,v,q in windows:groups.setdefault((u,v),[]).append((l,r,q))
    for (u,v),line in groups.items():
        if not any(r-l>6*s for l,r,q in line):
            for l,r,q in line:yield l,r,u,v,q
            continue
        votes=np.zeros(gray.shape[1],int)
        for l,r,a,b,q in windows:
            if abs(a-u)<22*s and abs(b-a-v+u)<.39*s and r-l>4*s:votes[l:r]+=1
        dense=votes>=3
        for x,X in _runs(dense):
            if X-x<9*s:continue
            matching=[(l,r,q) for l,r,q in line if min(X,r)-max(x,l)>.45*(r-l)]
            if len(matching)<2:continue
            start=min(l for l,r,q in matching)
            end=max(r for l,r,q in matching)
            if sum(r-l for l,r,q in matching)<.57*(end-start):continue
            line=[t for t in line if t not in matching]
            line.append((start,end,min(t[2] for t in matching)))
        for l,r,q in line:yield l,r,u,v,q


def _tinted(cool,valid,s,measured):
    # 浅色反光和墙同亮时，改用蓝红差；需有暖墙、同层重复、邻层同列三种支持。
    k=max(1,round(.42*s))
    c=nd.uniform_filter(cool,3)
    if not measured or (c<-10).mean()<.02:return
    candidates=[]
    for l,r,u,v,q in _windows(105-1.8*c,valid,np.zeros_like(c),s):
        if r-l>2.6*(v-u) or c[u:v,l:r].mean()<5:continue
        surrounds=[c[max(0,u-2*k):u,l:r],c[v:v+2*k,l:r]]
        if min(min(t.mean(1)) for t in surrounds)>-7:continue
        if not any(2.3*s<abs(z-u)<5.4*s and abs((x+X-l-r)/2)<.38*s
                   and abs((X-x)-(r-l))<.72*s for x,X,z,Z,_ in measured):continue
        candidates.append((l,r,u,v,min(.69,q)))
    for l,r,u,v,q in candidates:
        if sum(z==u for x,X,z,Z,_ in candidates)>=3:yield l,r,u,v,q


def detect(pack,side,*,meta=None,im=None,info=None):
    """从 pack 的单面 PNG、布尔掩码、米制标尺提取独立洞框。"""
    side=side[0].upper()
    rgb,s,grid,wall,street,width,height=_read(pack,side,meta,im)
    r,g,b=rgb.astype('f').transpose(2,0,1)
    flat=(r==g)&(g==b)&(nd.maximum_filter(g,3)==nd.minimum_filter(g,3))
    valid=~(flat|((r==128)&(g==128)&(b==128))|((r==238)&(g==242)&(b==246)))
    gray=nd.uniform_filter((r+2*g+b)/4,3)
    if info is not None:
        # 一整段只有平灰色或背景时不给任何窗排猜测。
        covered=valid.mean(axis=1)>.048
        grey=nd.maximum_filter1d(covered,max(1,round(.5*s)))==0
        info['grey']=[[round(a/s,2),round(b/s,2)] for a,b in _runs(grey) if b-a>1.4*s]
        info.update(valid=valid,scale=s,rgb=rgb,street=street)
    if not valid.any() or min(grid.shape)<2 or s<3:return []
    measured=list(_windows(gray,valid,b-r,s))
    curtains=list(_join_glass(_glass(gray,valid,b-r,s,grid,wall,measured),gray,valid,s))
    windows=_join_bands(_complete(gray,valid,s,measured),gray,s)
    out=[_box(side,'curtain',*rect) for rect in curtains]
    taken=np.zeros_like(valid)
    for l,h,u,v,_ in curtains:
        taken[round(u*s):round(v*s),round(l*s):round(h*s)]=True
    for door,group in [(True,_doors(gray,valid,s,street)),(False,_slots(gray,valid,s)),
                       (False,windows),(False,_tinted(b-r,valid,s,measured))]:
        for l,h,u,v,q in group:
            if taken[u:v,l:h].mean()>.12 or valid[u:v,l:h].mean()<.94:continue
            if not door and v-u<6*s:
                # 顶部设备、招牌和玻璃侧梃的重复暗格不能当成一排洞。
                if v>len(gray)-1.8*s and not any(abs(l-x)<.4*s and abs(h-X)<.4*s
                    and 2.3*s<u-z<5.5*s for x,X,z,Z,_ in measured):continue
                if any((Z-z)>.45*height and min(h/s,X)-max(l/s,x)>-.11*(X-x)
                       and (z<u/s<Z or Z<=u/s and u/s-Z<.16*height)
                       and ((h-l<.2*(X-x)*s and (X-x)>.35*width and gray[u:v,l:h].mean()<85 and gray[u-4:v+4,l:h].mean()<84) or u/s>Z and (X-x)>.6*width)
                       for x,X,z,Z,_ in curtains):continue
            if not door and v-u>=6*s:
                # 邻接幕墙时裁到已占区域之外。
                cols=np.flatnonzero(~taken[u:v,l:h].any(0))
                if not len(cols):continue
                l,h=l+cols[0],l+cols[-1]+1
            kind='opening' if door else 'curtain' if v-u>=6*s else 'band' if h-l>3*(v-u) else 'window'
            out.append(_box(side,kind,l/s,h/s,u/s,v/s,q))
            taken[u:v,l:h]=True
    for b in out:
        b['x'][1]=min(b['x'][1],round(float(width),3))
        b['z'][1]=min(b['z'][1],round(float(height),3))
    return out


def _groups(values,similar):
    groups=[]
    for a in values:
        for group in groups:
            if similar(group[0],a):
                group.append(a)
                break
        else:groups.append([a])
    return groups


def _seq(values,coord,tolerance):
    # 只压缩实测等距段，空一格就另起一段。
    seq=[]
    for item in sorted(values,key=coord):
        if len(seq)>1:
            pitch=(coord(seq[-1])-coord(seq[0]))/(len(seq)-1)
            if abs(coord(item)-coord(seq[-1])-pitch)>tolerance:
                yield seq
                seq=[]
        seq.append(item)
    if seq:yield seq


def rows(boxes,*,stack=True):
    """v4 rows.json。无楼层表时用绝对标高、repeat、rise 明示每一层。"""
    result=[]
    for side in NAMES:
        horizontal=[]
        values=sorted((b for b in boxes if b['side']==side),key=lambda b:(b['z'],b['x']))
        def same(a,b):
            return (a['kind']==b['kind'] and a['kind'] in ('window','band')
                and max(abs(a['z'][i]-b['z'][i]) for i in range(2))<.16
                and abs(_width(a)-_width(b))<.26)
        for group in _groups(values,same):
            for seq in _seq(group,lambda b:b['x'][0],.22):
                start=seq[0]['x'][0]
                n=len(seq)
                pitch=(seq[-1]['x'][0]-start)/max(1,n-1)
                w=min(float(np.median([_width(b) for b in seq])),pitch if n>1 else np.inf)
                horizontal.append(dict(kind=seq[0]['kind'],start=start,stop=start+(n-1)*pitch+w,
                    width=w,count=n,pitch=pitch,sill=seq[0]['z'][0],head=seq[0]['z'][1],
                    confidence=min(b['confidence'] for b in seq)))
        def aligned(a,b):
            return (stack and a['kind']==b['kind'] and a['kind'] in ('window','band') and a['count']==b['count']
                and max(abs(a[k]-b[k]) for k in ('start','stop','width'))<.19
                and abs(a['head']-a['sill']-b['head']+b['sill'])<.22)
        index=0
        for group in _groups(horizontal,aligned):
            for seq in _seq(group,lambda a:a['sill'],.2):
                index+=1
                row=seq[0].copy()
                n=len(seq)
                rise=(seq[-1]['sill']-row['sill'])/max(1,n-1)
                q=min(b['confidence'] for b in seq)
                why='需核对玻璃边界' if row['kind']=='curtain' else '需核对开口用途' if row['kind']=='opening' else '边缘弱或邻排推定' if q<.7 else ''
                row.update(id=side+str(index),side=side,repeat=n,rise=rise,confidence=q,
                    uncertain=bool(why),why=why)
                row={k:round(v,6) if isinstance(v,float) else v for k,v in row.items()}
                row['z']=[row['sill'],round(row['head']+(n-1)*row['rise'],6)]
                result.append(row)
    return result


def _width(b):
    return b['x'][1]-b['x'][0]

# 声明接口。传完整 building；引用旧 row 时显式传 catalog=旧 rows.json 内容。
# 也接受含 side 的扁平条目列表（无楼层表则按绝对标高）。


def _ids(value):
    for word in re.split('[,，、]',str(value).upper().replace(' ','')):
        parts=re.split('[-~至–—]',word)
        def fmt(x):
            if x in ('GF','F0','0','G','GROUND','首层'):return 'G'
            m=re.fullmatch(r'[FL]?(\d+)(?:F|楼|层)?',x)
            return 'F'+str(int(m[1])) if m else x
        if len(parts)==1:yield fmt(word)
        else:
            a,b=sorted(0 if fmt(x)=='G' else int(fmt(x)[1:]) for x in parts)
            for i in range(a,b+1):yield 'F'+str(i) if i else 'G'


def _levels(items):
    z=0
    levels=[]
    if isinstance(items,dict):
        for rec in items.get('levels',[]):
            z=rec.get('z',z)
            for name in _ids(rec['id']):
                h=rec.get('h',rec.get('height'))
                levels.append((name,z,h))
                z=round(z+h,6)
    return levels


def _entries(items):
    if isinstance(items,list):
        for i,a in enumerate(items):yield a['side'][0].upper(),i,a
    else:
        faces=items.get('facades',items)
        for side in NAMES:
            group=faces.get(side,[])
            if isinstance(group,str):continue
            for i,a in enumerate(group if isinstance(group,list) else [group]):yield side,i,a


def _catalog(items,catalog):
    return {r['id']:r for r in (catalog if catalog is not None else
        items.get('rows',[]) if isinstance(items,dict) else [])}


def _spans(a,levels,idx):
    # 元组为起止坐标、上下沿、列、排。候选条目按绝对标高，手写窗按层内标高。
    if 'blank' in a:return
    door=next((key for key in ('door','open','loading') if key in a),None)
    select=a.get('levels','G' if door else '*')
    names=set(_ids(select))
    chosen=[(z,h) for name,z,h in levels if '*' in names or name in names]
    if not levels:chosen=[(0,math.inf)]
    if 'x' in a and 'z' in a:
        yield (*a['x'],*a['z'],0,0)
    elif 'row' in a or 'sill' in a:
        if 'row' in a and a['row'] not in idx:
            raise ValueError('请传 catalog=声明引用的原 rows.json 内容，缺 '+str(a['row']))
        r={**idx.get(a.get('row'),{}),**a}
        x=a.get('from',r['start'])
        w,p,n=r['width'],r['pitch'],r['count']
        if 'stop' in a and 'width' not in a:w=a['stop']-x-(n-1)*p
        limit=a.get('to',x+(n-1)*p+w)
        for j in range(r['repeat']):
            z,Z=r['sill']+j*r['rise'],r['head']+j*r['rise']
            for floor,h in chosen:
                lo,hi=max(z,floor),min(Z,floor+h)
                if not levels:lo,hi=z,Z
                if hi-lo<1e-6:continue
                if 'window' in a:lo,hi=[floor+v for v in a['window']]
                for i in range(math.floor((limit-x-w+1e-6)/max(w,p))+1):
                    l=x+i*max(w,p)
                    yield l,l+w,lo,hi,i,j
    else:
        for j,(z,h) in enumerate(chosen):
            if door:
                yield *sorted(a[door]),z,z+min(h,a.get('height',2.4)),0,j
            elif 'curtain' in a:
                yield a.get('from',-1e6),a.get('to',1e6),z,z+h,0,j
            elif 'window' in a or 'louver' in a:
                lo,hi=sorted(a.get('window',a.get('louver')))
                x,w=a['from'],a['width']
                p=a.get('pitch',a['to']-x+w)
                if p<=0:raise ValueError('pitch 必须为正')
                for i in range(math.floor((a['to']-x-w+1e-6)/p)+1):
                    l=x+i*p
                    yield l,l+w,z+lo,z+min(hi,h),i,j


def _delta(before,after):
    l,r,u,v=before[:4]
    x,X,z,Z=after[:4]
    dx,dz=(x+X-l-r)/2,(z+Z-u-v)/2
    dw,dh=X-x-r+l,Z-z-v+u
    if (r<=l or v<=u or math.hypot(dx,dz)>.6000001 or abs(dw)>.3*(r-l)+1e-7 or abs(dh)>.3*(v-u)+1e-7):
        return None
    return dx,dz,dw,dh


def _proposal(a,spans,options):
    door=next((key for key in ('door','open','loading') if key in a),None)
    matches=[]
    for span in spans:
        candidates=[]
        for b in options:
            if b['confidence']<.7 or (b['kind']=='opening')!=bool(door or a.get('kind')=='opening'):continue
            target=(*b['x'],*b['z'])
            delta=_delta(span,target)
            if delta is not None:
                dx,dz,dw,dh=delta
                candidates.append((dx*dx+dz*dz+.25*(dw*dw+dh*dh),target))
        if candidates:
            _,target=min(candidates)
            matches.append([x-y for x,y in zip(target,span)]+list(span[4:]))
    if not matches or len(matches)*2<len(spans):return
    data=np.array(matches)
    offsets=np.median(data[:,:4],axis=0)
    def rnd(v):return round(float(v),6)
    result=dict(a)
    if door:
        result[door]=[rnd(x+y) for x,y in zip(sorted(a[door]),offsets)]
        result['height']=rnd(spans[0][3]-spans[0][2]+offsets[3])
    elif 'x' in a:
        result['x'],result['z']=([rnd(x+y) for x,y in zip(a[k],offsets[i:])] for i,k in [(0,'x'),(2,'z')])
    else:
        # 以多列的中心偏移拟合节距修正，单列只调整宽度和位置。
        slope=0
        if np.ptp(data[:,4])>0:
            slope=np.polyfit(data[:,4],data[:,:2].mean(1),1)[0]
            offsets[:2]=np.median(data[:,:2]-slope*data[:,4,None],axis=0)
        n=max(t[4] for t in spans)+1
        start=rnd(spans[0][0]+offsets[0])
        width=rnd(spans[0][1]-spans[0][0]+offsets[1]-offsets[0])
        if n>1:
            pitch=rnd(next(t[0] for t in spans if t[4]==1)-spans[0][0]+slope)
            if pitch<width:return
            result['pitch']=pitch
        else:pitch=0
        stop=rnd(start+(n-1)*pitch+width)
        if 'sill' in a:
            result.update(start=start,stop=stop,width=width,sill=rnd(a['sill']+offsets[2]),head=rnd(a['head']+offsets[3]))
            result['z']=[result['sill'],rnd(result['head']+(a['repeat']-1)*a['rise'])]
        else:
            if 'pitch' in a and n==1 and a['pitch']<width:return
            result.update({'from':start,'to':stop,'width':width,
                           'window':[rnd(x+y) for x,y in zip(a['window'],offsets[2:])]})
    return result,len(matches)


def snap(items,boxes,*,catalog=None):
    """返回声明副本和改动记录。平移按洞中心欧氏距离计，门槛始终固定在层底。"""
    updated=copy.deepcopy(items)
    levels=_levels(items)
    idx=_catalog(items,catalog)
    changes=[]
    for side,i,a in _entries(updated):
        if a.get('exact') or any(k in a for k in ('wall','row','louver','curtain','blank','$ref')):continue
        before=list(_spans(a,levels,idx))
        proposal=_proposal(a,before,[b for b in boxes if b['side']==side])
        if not proposal:continue
        new,hits=proposal
        if 'height' in new and levels:
            chosen=set(_ids(a.get('levels','G')))
            heights=[h for name,z,h in levels if name in chosen or '*' in chosen]
            if heights:new['height']=min(new['height'],min(heights))
        after=list(_spans(new,levels,idx))
        if len(before)!=len(after):continue
        deltas=[_delta(t,p) for t,p in zip(before,after)]
        if None in deltas or not np.any(np.abs(deltas)>1e-6):continue
        changes.append(dict(side=side,index=i,hits=hits,before=a.copy(),after=new,
            delta_m=[dict(zip(('dx','dz','dw','dh'),d)) for d in
                     dict.fromkeys(tuple(round(v,6) for v in d) for d in deltas)]))
        a.update(new)
    return updated,changes


def _coverage(items,levels,idx):
    result={s:[] for s in NAMES}
    for side,i,a in _entries(items):
        for l,r,u,v,*_ in _spans(a,levels,idx):
            if 'wall' in a:
                p,q=a['wall']
                j=int(side in 'EW')
                scale=(q[j]-p[j])/math.dist(p,q)
                l,r=sorted([p[j]+scale*x for x in (l,r)])
            result[side].append((l,r,u,v))
    return result


def _gaps(b,cover,z,Z):
    l,r=b['x']
    gaps=[(l,r)]
    for x,X,u,v in cover:
        if min(v,Z)-max(u,z)<1e-6 or x>=r or X<=l:continue
        if b['kind'] in ('opening','window') and min(X,r)-max(x,l)>.42*(r-l):
            return []
        gaps=[(i,j) for a,c in gaps for i,j in ((a,min(c,x-.003)),(max(a,X+.003),c)) if j-i>.38]
    return gaps


def missed(items,boxes,*,catalog=None):
    """按投影扣掉原声明，返回面积降序建议。item 可粘入对应 side，层内标高需完整 building。"""
    levels=_levels(items)
    cover=_coverage(items,levels,_catalog(items,catalog))
    parts={}
    for b in boxes:
        side=b['side']
        u,v=b['z']
        for name,z,h in levels or [('',0,math.inf)]:
            a,c=max(z,u),min(z+h,v)
            if c-a<min(.38,.45*(v-u)):continue
            if b['kind']=='opening' and abs(z-u)>.9:continue
            for x,X in _gaps(b,cover[side],a,c):
                if b['kind']=='opening' and X-x<.7*_width(b):continue
                if b['kind']=='curtain' and (X-x<.65 or c-a<.6):continue
                piece=_box(side,b['kind'],x,X,a,c,b['confidence'])
                parts.setdefault((side,name,z,h),[]).append(piece)
                cover[side].append((x,X,a,c))
    groups={}
    for (side,name,z,h),pieces in parts.items():
        for r in rows(pieces,stack=False):
            a,c=r['sill'],r['head']
            bottom,top=max(0,round(a-z,4)),min(round(h,6),round(c-z,4))
            item={'from':r['start'],'to':r['stop']}
            if r['kind']=='opening':
                item={'open':[r['start'],r['stop']],'height':top}
            elif r['kind']=='curtain' and levels and bottom<.03 and abs(top-h)<.03:
                item.update(curtain=True,spandrel=0)

            else:
                item.update(window=[bottom,top],width=r['width'])
                if r['count']>1:item.update(pitch=r['pitch'])
            # 只压缩同层的水平序列，跨层在后面按实际层号合并。
            area=(c-a)*r['width']*r['count']*r['repeat']
            key=(side,r['kind'],json.dumps(item))
            if key not in groups:
                groups[key]=dict(side=side,kind=r['kind'],z=[a,r['z'][1]],area=0,
                                 confidence=r['confidence'],levels=[],item=item)
            rec=groups[key]
            if name:rec['levels'].append(name)
            rec['area']=round(rec['area']+area,3)
            rec['confidence']=min(rec['confidence'],r['confidence'])
            rec['z']=[min(a,rec['z'][0]),max(r['z'][1],rec['z'][1])]
    for rec in groups.values():
        if rec['levels']:rec['item']['levels']=','.join(rec['levels'])
    return sorted(groups.values(),key=lambda r:-r['area'])
