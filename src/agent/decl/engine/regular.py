"""从四面正射图测重复窗带。内部按米计，取样数组从下往上、沿模型坐标递增。"""
from statistics import median
import numpy as np
from scipy import ndimage as nd
def find_peaks(*args,**kwargs):
    from scipy.signal import find_peaks as peaks
    return peaks(*args,**kwargs)
from holes import _box, _runs, _width


def profile(info):
    s=info['scale']
    g=info['rgb'].mean(2,dtype='f')
    valid=info['valid']
    # 先对每一列消慢变背景，再合票。限制单列反差的影响，避免强反光带跑相位。
    if s<3 or not valid.any():
        info.update(g=g,peaks=np.empty(0),weight=np.empty(0),heights=np.empty(0))
        return
    v=nd.gaussian_filter1d(g,.13*s,axis=0)
    a=nd.uniform_filter1d(v,max(1,round(3.35*s)),axis=0)-v
    y=nd.gaussian_filter1d((np.clip(a,-24,35)*valid).mean(1),.15*s)
    _,m=find_peaks(y,prominence=5,height=2.5,width=(.42*s,3*s),distance=2.1*s)
    z=(m['left_ips']+m['right_ips']+1)/(2*s)
    ok=z>info['street']+2.4
    info.update(g=g,y=y,peaks=z[ok],weight=m['prominences'][ok],heights=m['widths'][ok]/s)


def tracks(info):
    """枚举相邻峰之间的等差段，用整体回归约束累计漂移，允许中途失票。"""
    z=info['peaks']
    options=[]
    for i,a in enumerate(z):
        for j in range(i+1,len(z)):
            d=z[j]-a
            if d>5.6:break
            if d<2.5:continue
            # 向两端扩展，重新估计层距及相位。
            start=a
            seen=set()
            while True:
                idx=np.rint((z-start)/d)
                close=np.flatnonzero(abs(z-start-idx*d)<.16*d)
                ids=next((u for u in np.split(close,np.flatnonzero(np.diff(idx[close])>2)+1)
                          if i in u and j in u),[])
                if len(ids)<3 or tuple(ids) in seen:break
                seen.add(tuple(ids))
                x=idx[ids]-idx[ids[0]]
                d=np.dot(x-x.mean(),z[ids])/np.dot(x-x.mean(),x)
                if not 2.48<=d<=5.6:break
                start=z[ids].mean()-d*x.mean()
                n=int(x[-1])+1
                err=np.mean(abs(z[ids]-start-d*x))/d
                weight=info['weight'][ids]
                if n<4 or len(ids)<.74*n or np.median(weight)<10:continue
                quality=(len(ids)-.6*(n-len(ids)))*(1-3*err)*np.median(weight)**.35
                options.append((quality,start,d,n,float(np.median(info['heights'][ids]))))
    used=[]
    for q,a,d,n,h in sorted(options,reverse=True):
        b=a+(n-1)*d
        if any(min(b,v)-max(a,u)>-.5*d for u,v in used):continue
        used.append((a,b))
        yield a,d,n,h


def align(infos):
    local={side:list(tracks(info)) for side,info in infos.items()}
    for side,info in infos.items():
        info['courses']=[]
        for a,d,n,h in local[side]:
            end=a+(n-1)*d
            peers=[(u,p,m) for other,seq in local.items() if side!=other for u,p,m,_ in seq
                   if abs(p-d)<.045*d and min(end,u+p*(m-1))-max(a,u)>.43*(n-1)*d]
            # 共用层距，窗台相位允许各面不同。仅在两端偏差不大的情况下校正。
            step=median([d,*[p for u,p,m in peers]])
            step=d+np.clip(step-d,-.32/n,.32/n)
            start=a+(d-step)*(n-1)/2
            info['courses'].append((start+step*np.arange(n),step,h,len(peers)))


def stack(info,c,d,h):
    s=info['scale']
    g=info['g']
    # 把一层重采样成等相位的扫描线，整幅典型层及单层偏差都从这一叠切片取。
    k=round(.5*d*s)
    indices=np.rint(c[:,None]*s-.5+np.arange(-k,k+1)).astype(int).clip(0,len(g)-1)
    tile=g[indices]
    valid=info['valid'][indices]
    typical=np.median(tile,0)
    h=np.clip(h,.25*d,.62*d)
    inner=slice(k-round(h*s*.31),k+round(h*s*.31)+1)
    edge=max(1,round(.14*d*s))
    def diff(a):
        return .5*(a[...,:edge,:].mean(-2)+a[...,-edge:,:].mean(-2))-a[...,inner,:].mean(-2)
    contrast=nd.gaussian_filter1d(diff(tile),.09*s,axis=1)
    score=.5*nd.gaussian_filter1d(diff(typical),.09*s)+.5*np.median(contrast,0)
    return tile,valid,contrast,score


def support(score,contrast,s):
    limit=max(9,np.percentile(score,90)*.24)
    mask=(score>limit)&((contrast>7).mean(0)>.46)
    return [(l,r) for l,r in _runs(mask) if r-l>.42*s]


def overlap(a,b):
    return max(0,min(a[1],b[1])-max(a[0],b[0]))


def center(pair):
    return sum(pair)*.5


def smooth_runs(mask,gap):
    spans=[]
    for l,r in _runs(mask):
        if spans and l-spans[-1][1]<=gap:spans[-1][1]=r
        else:spans.append([l,r])
    return spans


def divisions(pack):
    """取持续退台与大块进出，短装饰边和缺截面不单独分段。"""
    sections=pack.get('outlines',[])
    changes=[]
    for a,b in zip(sections,sections[1:]):
        z=a['z'][1]
        if abs(a['area']-b['area'])<.065*max(a['area'],b['area']):continue
        def area(lo,hi):
            return sum(q['area']*overlap(q['z'],(lo,hi)) for q in sections)/(hi-lo)
        before,after=area(z-1.6,z),area(z,z+1.6)
        if abs(before-after)>.09*max(before,after):changes.append(z)
    return changes


def matched_heights(info,c,d,h):
    centers=c.copy()
    heights=np.full(len(c),h)
    for i,z in enumerate(c):
        j=np.argmin(abs(info['peaks']-z))
        delta=info['peaks'][j]-z
        if abs(delta)<.21*d:
            centers[i]+=delta*(.88 if abs(delta)>.19 else .28)
            heights[i]=np.clip(info['heights'][j],.72*h,1.26*h)
    return centers,heights


def spans_for_band(info,c,d,h,peers):
    s=info['scale']
    tile,valid,diff,score=stack(info,c,d,h)
    spans=support(score,diff,s)
    w=len(score)
    wide=[(l,r) for l,r in spans if r-l>3.45*s]
    if not wide:return []
    # 连续遮挡形成短断缝，规律性墙垛则保留。暗斜面局部反差很弱，
    # 若相位在其两侧连贯，且中间仍有同相响应，合并成长带。
    peak=np.percentile(score,90)
    if peak<24 or (not peers and (len(c)<5 or peak<40)):return []
    mask=np.zeros(w,bool)
    for l,r in spans:mask[l:r]=True
    solid=smooth_runs(mask,.38*s)
    extent=sum(r-l for l,r in solid if r-l>3.45*s)
    if extent<.24*w or max(r-l for l,r in solid)<4*s:return []
    if h<.22*d:return []
    if peers and len(c)>6 and np.mean(score>4)>.77 and np.mean(score>10)>.48:
        # 大面积反射中仍有同向明暗差。持续无响应的宽列保留给整片玻璃。
        weak=nd.uniform_filter1d(score,round(s))>3.3
        continuous=smooth_runs(weak,2*s)
        if continuous and max(r-l for l,r in continuous)>.68*w:
            solid=[[l,r] for l,r in continuous if r-l>.09*w]
            if len(solid)>1 and all(b-u<d*s for (_,u),(b,_) in zip(solid,solid[1:])):
                solid=[[solid[0][0],solid[-1][1]]]
            if solid[0][0]<.08*w:solid[0][0]=0
            if solid[-1][1]>.79*w:solid[-1][1]=w
    # 低柱间距、高占空比的独立窗不许粘连。
    if len([1 for l,r in spans if .65*s<r-l<2.8*s])>=len(spans)*.55:return []
    if len(solid)==2 and sum(r-l for l,r in solid)>.85*w and solid[1][0]-solid[0][1]<d*s:
        solid=[[solid[0][0],solid[-1][1]]]
    return [(l,r) for l,r in solid if r-l>2.9*s]


def extend(info,c,d,h,peers):
    """相邻面有同一层距时，向遮挡段寻找连续的实测峰，跨过局部树冠。"""
    if not peers:return c
    lo=info['street']+1.28*d
    pred=np.arange(c[0]-d,lo,-d)
    peaks=info['peaks']
    supported=[i for i,z in enumerate(pred) if min(abs(peaks-z))<.17*d]
    if len(supported)>=2 and supported[0]*d<2.6*d:
        tail=pred[:supported[0]+1]
        for a,b in zip(supported,supported[1:]):
            if b-a>2:break
            tail=pred[:b+1]
        if len(tail)>1 and len(c)*d<.67*len(info['g'])/info['scale']:
            return np.r_[tail[::-1],c]
    return c


def ribbons(side,info,c,d,h,peers,spans):
    s=info['scale']
    peaks=info['peaks']
    # 层距改变时，用邻段的实测峰接续，例如较高的顶层。
    for direction in (-1,1):
        end=c[0 if direction<0 else -1]
        more=sorted((z for z in peaks if (z-end)*direction>.72*d),reverse=direction<0)
        if len(more)<2:continue
        gaps=direction*np.diff([end,*more])
        if .85*d<gaps[0]<1.26*d and abs(gaps[0]-gaps[1])<.1*d:
            for z,gap in zip(more,gaps):
                if abs(gap-gaps[0])>.105*d:break
                c=np.sort(np.append(c,z))
    c=extend(info,c,d,h,peers)
    c,hs=matched_heights(info,c,d,h)
    tile,v,diff,score=stack(info,c,d,h)
    w=diff.shape[1]
    chosen=np.zeros(w,bool)
    for l,r in spans:chosen[l:r]=True
    good=(diff[:,chosen]>8).mean(1)
    # 避免把屋顶、灰面边缘或裙楼上檐重复计算一次。
    strength=np.array([info['weight'][np.argmin(abs(peaks-z))] for z in c])
    ok=(good>.23)&(strength>np.median(strength)*.33)&(v[:,:,chosen].mean((1,2))>.61)
    near=[z for z in info['changes'] if abs(z-c[0])<.6*d and z<c[len(c)//2]]
    if near and min(near)>c[0] and good[0]<.52*median(good):ok[0]=False
    if c[0] < info['lintel'] and c[1]>info['lintel'] and c[0]+.22*d>info['lintel']-.08*d:
        ok[0]=False
    if len(spans)==1 and peers and c[0]>info['street']+1.4*d and len(c)>5 and good[0]>.12 and v[0].mean()>.72:
        ok[0]=True
    if ok.sum()<4:return []
    a,b=np.flatnonzero(ok)[[0,-1]]
    out=[]
    for l,r in spans:
        signal=diff[:,l:r]
        support=(signal>7).mean(1)
        absent=(support<.18)&(signal.mean(1)<7)
        for u,t in _runs(absent):
            if t-u<2 and ((t-u)*(r-l)<.36*w or v[u:t,:,l:r].mean()>.9):absent[u:t]=False
        # 连续几层的明暗差崩落是退台或实墙，孤立弱票仍补。
        for u,t in _runs(signal.mean(1)<.19*np.median(signal.mean(1))):
            if t-u>=2 and r-l<.38*w:absent[u:t]=True
        if len(spans)==1 and r-l>.72*w and peers:
            absent[(v[:,:,l:r].mean((1,2))>.8)&(strength>6)]=False
        for i in range(a,b+1):
            if absent[i] or v[i,:,l:r].mean()<.55:continue
            if i==a and not peers and signal[i].mean()<.75*signal[1:].mean() and support[i]<.76:continue
            if i==a and c[i]<info['lintel']+d:
                below=tile[i,:max(1,round(.18*d*s)),l:r].mean()
                mid=tile[i,tile.shape[1]//2,l:r].mean()
                if below<mid+6 and below<65:continue
            x,X=l,r
            # 大范围边界变化只沿本排找；窄断点按典型层填补。
            if r-l>.45*w:
                local=nd.uniform_filter1d(diff[i],max(1,round(.7*s)))
                nearby=smooth_runs(local>12,1.5*s)
                u,t=max(nearby,key=lambda pair:overlap(pair,(l,r)),default=(l,r))
                if overlap((u,t),(l,r))>.62*(r-l):
                    if l-u>1.6*s and not chosen[:l].any():x=u
                    if t-r>1.6*s and not chosen[r:].any():X=t
            q=.9 if peers and support[i]>.48 else .76 if support[i]>.32 else .62
            fh=max(hs[i],.88*h)
            if i==a and c[i]<info['lintel']+d*.33 and peers:
                fh=max(fh,h)
            if i==a and r-l>.45*w and c[i]<min(info['changes'] or [0]):
                fh=max(fh,1.25*h)
            if i==a and r-l>.45*w and q<.9:
                fh=max(fh,1.25*h)
            if r-l>.5*w and len(info['changes']) and min(info['changes'])>c[i] and support[i]<.58:
                fh=max(fh,1.14*h)
            out.append(_box(side,'band',x/s,X/s,c[i]-fh/2,c[i]+fh/2,q))
    return out


def trim_glass(b,z,x):
    """仅去掉与重复窗带冲突的矩形，保留同深度两侧与下段。"""
    l,r=b['x']
    a,t=b['z']
    if not overlap((l,r),x) or not overlap((a,t),z):return [b]
    out=[]
    for u,v,p,q in [(l,r,a,min(t,z[0])),(l,r,max(a,z[1]),t),
                    (l,min(x[0],r),max(a,z[0]),min(t,z[1])),
                    (max(x[1],l),r,max(a,z[0]),min(t,z[1]))]:
        if q-p>3 and v-u>2.25 and (q-p)*(v-u)>28:
            out.append(dict(b,x=[round(u,3),round(v,3)],z=[round(p,3),round(q,3)]))
    return out


def replace(side,info,boxes,proposal,d):
    s=info['scale']
    lo=min(b['z'][0] for b in proposal)
    hi=max(b['z'][1] for b in proposal)
    z=(lo-.36*d,hi+.36*d)
    x=(min(b['x'][0] for b in proposal),max(b['x'][1] for b in proposal))
    keep=[]
    for b in boxes:
        if b['kind']=='curtain':
            keep+=trim_glass(b,z,x)
        elif b['kind']=='opening' or not (z[0]<center(b['z'])<z[1] and overlap(x,b['x'])):
            keep.append(b)
    return keep+proposal



def pane_grid(side,info,boxes,c,d,h):
    """典型层有墙垛的独立列。用高支持的列补断项，不把玻璃倒影外推成方窗。"""
    s=info['scale']
    tile,valid,diff,score=stack(info,c,d,h)
    wins=[b for b in boxes if b['kind']=='window' and .65<_width(b)<d
          and c[0]-.4*d<center(b['z'])<c[-1]+.4*d and _width(b)>.31*d]
    if len(wins)<max(10,len(c)*2):return boxes
    w=median(_width(b) for b in wins)
    height=median(np.ptp(b['z']) for b in wins)
    if not .31*d<height<.7*d:return boxes
    # 多排实测确定列中心。整列被邻近幕墙吃掉时，典型层上检出轮廓即可恢复。
    cols=[]
    for b in sorted(wins,key=lambda t:center(t['x'])):
        x=center(b['x'])
        if not cols or x-cols[-1][0]>.31*w:cols.append([])
        cols[-1].append(x)
    xs=[median(col) for col in cols if len(col)>=3]
    if len(xs)<3:return boxes
    for l,r in support(score,diff,s):
        x=(l+r)/2/s
        if .75*w<(r-l)/s<1.25*w and min(abs(x-m) for m in xs)>1.09*w and score[l:r].mean()>46:xs.append(x)
    xs.sort()
    matched=[]
    for i,z in enumerate(c):
        row=[b for b in wins if abs(center(b['z'])-z)<.19*d]
        matched.append(row)
    coarse=[i for i,row in enumerate(matched) if len(row)>=2]
    if not coarse:return boxes
    # 窄通高玻璃与两侧方窗的转折，先用上、下各一排界定整片，再看内部。
    glass=[b for b in boxes if b['kind']=='curtain' and _width(b)>w*4 and np.ptp(b['z'])>d*6]
    slots=[b for b in boxes if b['kind']=='curtain' and .65*w<_width(b)<1.5*w and np.ptp(b['z'])>2*d]
    out=boxes.copy()
    if glass and not slots:
        # 亮墙上重复且强反差的完整窗列优先于相邻幕墙的粗边界。
        for b in glass:
            l,r=b['x']
            for x in xs:
                if min(abs(l-x),abs(r-x))>w:continue
                u,v=round((x-.35*w)*s),round((x+.35*w)*s)
                if u<0 or v>len(score) or score[u:v].mean()<55:continue
                if x<center(b['x']):l=max(l,x+w/2)
                else:r=min(r,x-w/2)
                for i,row in enumerate(matched):
                    if len(row)<len(xs)*.5 or diff[i,u:v].mean()<21 or any(abs(center(a['x'])-x)<.55*w for a in row):continue
                    z=median(center(a['z']) for a in row)
                    out.append(_box(side,'window',x-w/2,x+w/2,z-height/2,z+height/2,.72))
            if r>l:b['x']=[round(float(l),3),round(float(r),3)]
    cap=None
    if slots and glass:
        main=max(glass,key=lambda b:_width(b)*np.ptp(b['z']))
        a,t=np.median([b['z'] for b in slots],0)
        high=c[np.argmin(abs(c-t-.7*d))]
        low=c[np.argmin(abs(c-a+.7*d))]
        below=[i for i in coarse if abs(c[i]-low)<.3*d]
        above=[i for i in coarse if abs(c[i]-high)<.3*d]
        if above and below and high+d*1.6<len(info['g'])/s:
            edge=[x for x in xs if any(abs(x-center(b['x']))<.46*w for b in matched[below[0]]+matched[above[0]])]
            left=[x for x in edge if x<center(main['x'])]
            right=[x for x in edge if x>center(main['x'])]
            if left and right and min(right)-max(left)>4*w:
                cap=high+.42*d
                top=min(len(info['g'])/s,max(q for q in info['roof'] if q>cap) if any(q>cap for q in info['roof']) else len(info['g'])/s)
                l=max(0,min(left)-1.03*w)
                r=min(len(score)/s,max(right)+1.03*w)
                out=[b for b in out if b not in slots and b!=main and
                     center(b['z'])<cap and not (a-.3<center(b['z'])<t+.3 and l<center(b['x'])<r)]
                base=main['z'][0]
                middle=[x for x in xs if max(left)<x<min(right)]
                zs=[center(b['z']) for b in wins if middle and min(middle)-w/2<center(b['x'])<max(middle)+w/2 and center(b['z'])<a]
                if zs:
                    dense=[z for z in zs if sum(abs(z-q)<.27*d for q in zs)>=len(middle)*.55]
                    base=min(a,max(dense or zs)+.45*d)
                    out=[b for b in out if not (max(left)+w<center(b['x'])<min(right)-w and center(b['z'])>base)]
                out.extend([_box(side,'curtain',max(left)+1.06*w,min(right)-1.06*w,base,cap,.77),
                            _box(side,'curtain',l,r,cap,top,.72)])
                for x in edge:
                    out.append(_box(side,'curtain',x-w/2,x+w/2,a,t,.76))
                for x in edge:
                    if not any(abs(center(b['x'])-x)<.5*w and abs(center(b['z'])-high)<.24*d for b in out):
                        out.append(_box(side,'window',x-w/2,x+w/2,high-height/2,high+height/2,.7))
    for i in coarse:
        row=matched[i]
        z=median(center(b['z']) for b in row)
        if cap and z>=a-.4:continue
        for x in xs:
            if cap and base<z<cap and max(left)<x<min(right):continue
            if any(abs(center(b['x'])-x)<.54*w for b in row):continue
            l,r=np.rint([(x-w*.36)*s,(x+w*.36)*s]).astype(int)
            if r<=l or valid[i,:,l:r].mean()<.8:continue
            aligned=sum(any(abs(center(b['x'])-x)<.39*w for b in matched[j]) for j in (i-1,i+1) if 0<=j<len(c))
            if not aligned or (diff[i,l:r].mean()<15 and aligned<2):continue
            if not any(overlap((x-w/2,x+w/2),b['x'])>.1 and overlap((z-height/2,z+height/2),b['z'])>.1 for b in out):
                out.append(_box(side,'window',x-w/2,x+w/2,z-height/2,z+height/2,.68))
    return out


def alternating(side,info,c,d,h,peers):
    """隔层不同的窗型：先用色差检测二层周期，再分别叠合。"""
    if len(c)<7 or not peers:return []
    s=info['scale']
    rgb=info['rgb'].astype('f')
    tone=rgb[:,:,2]-rgb[:,:,0]
    k=max(1,round(.8*s))
    across=nd.uniform_filter1d(tone,k,axis=0)
    colors=across[np.rint(c*s).astype(int)].mean(1)
    delta=np.diff(colors)*(-1)**np.arange(len(colors)-1)
    if abs(np.median(delta))<7 or np.mean(delta*np.sign(np.median(delta))>4)<.66:return []
    # 色差最稳定的一排作为带窗。向下延至首层招牌之上。
    z=c[np.argmax(colors)] if colors.max()>0 else c[int(np.median(delta)>0)]
    pitch=2*d
    peaks=find_peaks(nd.gaussian_filter1d(tone.mean(1),.25*s),distance=1.45*d*s,prominence=6)[0]/s
    anchors=[p for p in peaks if abs((p-z)/pitch-round((p-z)/pitch))<.15]
    if anchors:z+=median(p-z-round((p-z)/pitch)*pitch for p in anchors)
    steps=np.arange(np.ceil((info['street']+1.45*d-z)/d),np.floor((c[-1]+.4*d-z)/d)+1)
    out=[]
    gaps=[]
    for parity in (0,1):
        zs=z+steps[steps%2==parity]*d
        if len(zs)<3:continue
        tile,v,diff,score=stack(info,zs,d,h)
        valid=v.mean((0,1))>.55
        # 典型窗的冷色差、暗边都可作证。交替立面上横带中部常被深色凹槽隔开。
        ids=np.rint(zs*s).astype(int)
        blue=np.median(across[ids],0)
        contrast=np.median(across[ids]-.5*(across[ids-round(.46*d*s)]+across[np.minimum(len(across)-1,ids+round(.46*d*s))]),0)
        if parity==0:
            mask=valid&(nd.uniform_filter1d(contrast,round(1.3*s))>7)
            spans=[(l,r) for l,r in smooth_runs(mask,2.1*s) if r-l>3*s]
        else:
            signal=nd.gaussian_filter1d(.75*score+1.2*contrast,.12*s)
            local=nd.maximum_filter1d(signal,round(4*s))
            mask=valid&(signal>np.maximum(6,.38*local))
            spans=[(l,r) for l,r in smooth_runs(mask,.32*s) if .86*s<r-l<4.3*s]
        if not parity:
            gaps=[(v,x) for (_,v),(x,_) in zip(spans,spans[1:]) if x-v>1.6*d*s]
        for f in zs:
            segments=spans
            if parity==0 and len(spans)>1:
                # 退台下的第一道横窗可能横贯凹口。
                start,end=spans[0][1],spans[-1][0]
                if end>start and across[round(f*s),start:end].mean()>10:segments=[(spans[0][0],spans[-1][1])]
            for l,r in segments:
                if parity and any(a<center((l,r))<b for a,b in gaps):continue
                local=f
                if parity and f==min(zs):
                    # 曲面投影首排常有轻微标高偏移，以近旁最强色差复核。
                    idx=np.arange(max(0,round((f-.14*d)*s)),min(len(across),round((f+.14*d)*s)+1))
                    if len(idx):
                        y=across[idx,l:r].mean(1)
                        local=.45*f+.55*(idx[y.argmax()]+.5)/s
                out.append(_box(side,'window' if parity else 'band',l/s,r/s,local-.26*d,local+.26*d,.61))
    return out


def lobby(side,info,boxes,lintel):
    """从落地整块判断用途。反射、竖梃与上部大玻璃共同支持大堂；暗而宽优先车道。"""
    s=info['scale']
    z=info['street']
    u,v=round(z*s),round(lintel*s)
    g=info['g'][u:v]
    rgb=info['rgb'][u:v].astype('f')
    if len(g)<2*s or min(g.shape)<3:return boxes
    def cols(a):return nd.uniform_filter1d(a.mean(0),max(1,round(1.35*s)))
    valid=cols(info['valid'][u:v].astype('f'))>.72
    tone=cols(g)
    valid&=tone<205
    cool=cols((rgb[:,:,2]-rgb[:,:,0]>8).astype('f'))
    texture=cols(abs(np.diff(g,axis=1,prepend=g[:,:1])))
    # 地面线向上留出树篱和人车遮挡。纯黑洞及整列平灰均阻止合并。
    core=g[round(.24*len(g)):round(.83*len(g))]
    dark=cols(core)<22
    black=cols((core<18).astype('f'))>.6
    features=cols(abs(np.diff(core,axis=1,prepend=core[:,:1])))
    seed=valid&~dark&(((cool>.32)&(texture>6))|((texture>10)&(tone>64))|((features>8)&(tone<62)))
    # 连续密横格通常为百叶。暗檐下均质墙面不能靠底部树影把两片玻璃连成一体。
    upper=core[len(core)//2:]
    grille=cols(abs(np.diff(core,axis=0)))>25 if len(core)>1 else np.zeros_like(seed)
    if len(upper):
        plain=(cols(upper)<79)&(cols(upper.std(0,keepdims=True))<13)&(tone>48)&(texture<12)
        for l,r in _runs(plain|grille):
            if r-l>6*s:seed[l:r]=False
    street_glass=[]
    for l,r in smooth_runs(seed,3.8*s):
        if r-l<2.6*s or valid[l:r].mean()<.89:continue
        if (tone[l:r]>125).mean()>.46 and r-l>6*s:continue
        if (cool[l:r].mean()<.18 and texture[l:r].mean()<9) or (tone[l:r].mean()>130 and cool[l:r].mean()<.4):continue
        street_glass.append(_box(side,'curtain',l/s,r/s,z,lintel,.62))
    street_open=[]
    # 纯黑但贴地的宽洞有时在纹理有效区之外。暖色裙楼还要检查暗色车道。
    warm=cols(rgb[:,:,0]-rgb[:,:,2])
    ramp=(tone<71)&(warm>4)&valid if (warm>4).mean()>.38 else np.zeros_like(valid)
    for l,r in smooth_runs(black|ramp,1.2*s):
        if r-l>3*s and tone[l:r].mean()<62:
            street_open.append(dict(_box(side,'opening',l/s,r/s,z,lintel,.61),default='open'))
    if street_open:
        street_glass=[g for g in street_glass if _width(g)>3.5 and not any(overlap(g['x'],q['x'])>.33*_width(g) for q in street_open)]
    if not street_glass and not street_open:return boxes
    out=[]
    for b in boxes:
        if b['z'][0]>=lintel:out.append(b)
        elif b['kind']=='curtain' and b['z'][1]>lintel+1:
            if b['z'][0]<z+1.5 and not any(overlap(b['x'],r['x']) for r in street_open):
                # 原整片幕墙已落地，只将重叠部分分给大堂。
                parts=[b['x']]
                for r in street_glass:
                    l,h=r['x']
                    parts=[(x,X) for a,t in parts for x,X in ((a,min(t,l)),(max(a,h),t)) if X-x>1.2]
                for x,X in parts:
                    sl=slice(round(x*s),round(X*s))
                    for a,t in smooth_runs(valid[sl]&~grille[sl],4*s):
                        if t-a>1.1*s:out.append(_box(side,'curtain',x+a/s,min(X,x+t/s),z,lintel,.55))
            out.append(dict(b,z=[lintel,b['z'][1]]))
        elif b['kind']=='opening' and not any(overlap(b['x'],r['x'])>.05 for r in street_glass+street_open):
            out.append(b)
    return out+street_glass+street_open


def relabel(info,boxes):
    s=info['scale']
    for b in boxes:
        if b['kind']!='opening':continue
        l,r=np.rint(np.array(b['x'])*s).astype(int)
        u,v=np.rint(np.array(b['z'])*s).astype(int)
        pixels=info['g'][u:v,l:r]
        if min(pixels.shape,default=0)<3:continue
        width=_width(b)
        if width<3:continue
        lines=find_peaks(pixels.mean(1),prominence=5,distance=max(1,.08*s))[0]
        if len(lines)>3 and np.median(np.diff(lines))<.32*s and pixels.mean()>65:
            b.update(default='loading',reason='密横纹，疑似卷闸')
        elif np.percentile(pixels,65)<72 or pixels.mean()<61:
            b.update(default='open',reason='暗、宽、落地，车道或玻璃待认')
        else:
            b.update(reason='店面、门或车道待认')


def rollers(side,info,boxes,lintel):
    """补上底稿没框到的卷闸，车身、海报隔开的并成一樘。"""
    z=info['street']
    low=[b for b in boxes if b['kind'] in ('opening','curtain') and b['z'][0]<z+1.5]
    out=[]
    spans=[]
    for l,r,top in info.get('shutters',[]):
        parts=[(l,r)]
        for b in low:
            x,X=b['x']
            parts=[(u,v) for a,t in parts for u,v in (((a,x),(X,t)) if a<X and x<t else ((a,t),)) if v>u]
        # 已有的框旁边只剩窄条，就是同一樘。
        spans+=[(a,t,top) for a,t in parts if t-a>=1.7 and t-a>=.3*(r-l)]
    for l,r,top in spans:
        top=min(top,lintel,z+4)
        if out and l-out[-1]['x'][1]<1.5 and not any(overlap(b['x'],(out[-1]['x'][1],l))>.1 for b in low):
            out[-1]['x'][1]=round(r,3)
            out[-1]['z'][1]=max(out[-1]['z'][1],round(top,3))
            continue
        out.append(dict(_box(side,'opening',l,r,z,top,.6),default='loading',reason='密横纹，疑似卷闸'))
    return out


def compact(side,boxes):
    """保留编号约定；同一规律、用途共用一组，用 boxes 表示局部例外。"""
    from holes import rows
    groups=[]
    for b in sorted(boxes,key=lambda v:(v['z'],v['x'])):
        def similar(g):
            first=g[0]
            if b['kind']!=first['kind']:return False
            if (b.get('reason')=='看不清，按层距补的' or first.get('reason')=='看不清，按层距补的') and bool(b.get('inferred'))!=bool(first.get('inferred')):return False
            if b.get('wall_domain')!=first.get('wall_domain'):return False
            if b['kind']=='opening':return first.get('default')==b.get('default')
            if b['kind']=='curtain':
                return any((abs(a['z'][0]-b['z'][0])<.9 and abs(a['z'][1]-b['z'][1])<1.5)
                           or (min(_width(a),_width(b))>4 and (overlap(a['z'],b['z'])>3 or
                               (overlap(a['x'],b['x'])>.66*min(_width(a),_width(b)) and
                                max(a['z'][0],b['z'][0])-min(a['z'][1],b['z'][1])<.6))) for a in g)
            if max(p['z'][1] for p in g)<b['z'][0]-6.5:return False
            return any(abs(center(a['z'])-center(b['z']))<6.5 and
                       (.52<np.ptp(b['z'])/np.ptp(a['z'])<1.9 or abs(center(a['z'])-center(b['z']))<.5) for a in g)
        group=next((g for g in groups if similar(g)),None)
        if group is None:groups.append([b])
        else:group.append(b)
    result=[]
    counts={'':0,'g':0}
    for group in groups:
        first=group[0]
        tag='g' if first['kind']=='opening' else ''
        counts[tag]+=1
        row=max(rows(group),key=lambda r:r['repeat']*r['count'])
        q=min(b['confidence'] for b in group)
        why='、'.join(dict.fromkeys(b['reason'] for b in group if b.get('reason'))) or ('首层用途待认' if tag else '玻璃分界待核' if first['kind']=='curtain'
             else '遮挡或过碎，按典型层补排，请看一眼' if q<.7 else '')
        row.update(id=side+tag+str(counts[tag]),boxes=group,
                   z=[min(b['z'][0] for b in group),max(b['z'][1] for b in group)],
                   extent=[min(b['x'][0] for b in group),max(b['x'][1] for b in group)],
                   confidence=q,why=why,uncertain=bool(why))
        if 'default' in first:row['default']=first['default']
        result.append(row)
    return result


def regularize(pack,results):
    from bands import roof
    infos={side:result[4] for side,result in results.items()}
    height=pack['bounds'][1][2]
    changes=divisions(pack)
    roofs=roof(pack)
    for side,info in infos.items():
        profile(info)
        info.update(changes=changes,roof=roofs)
    align(infos)
    def broad(b,info):
        return b['kind']=='curtain' and np.ptp(b['z'])>.52*height and _width(b)>.42*info['valid'].shape[1]/info['scale']
    walls={side:[b for r in data[0] for b in r['boxes']] for side,data in results.items()}
    glazed=sum(any(broad(b,infos[s]) for b in group) for s,group in walls.items())>=2
    glass_tower=glazed and not any(len(c)*d>.45*height and peers and
                np.median(info['weight'])>16 for info in infos.values() for c,d,_,peers in info['courses'])
    street=median(i['street'] for i in infos.values())
    possible=[z for z in changes if 3<z-street<8.5]
    if not possible:
        possible=[r['z'][1] for r in pack.get('outlines',[]) if 3<r['z'][1]-street<8.5 and np.ptp(r['z'])>2.4]
    lintel=min(possible,default=street+4.5)
    pack['lintel']=lintel
    proposals={}
    groups={side:[] for side in infos}
    for side,info in infos.items():
        boxes=walls[side]
        info['lintel']=lintel
        for c,d,h,peers in info['courses']:
            if glass_tower and (not peers or len(c)*d<.32*height):continue
            alt=alternating(side,info,c,d,h,peers)
            spans=spans_for_band(info,c,d,h,peers)
            proposal=alt or (ribbons(side,info,c,d,h,peers,spans) if spans else [])
            if proposal and not peers:
                # 短序列首末的广告与屋面：需要局部边缘或同列实测佐证。
                lo=min(b['z'][0] for b in proposal)
                proposal=[b for b in proposal if b['z'][0]>lo+.5*d or
                          any(overlap(b['z'],q['z']) and overlap(b['x'],q['x'])>.4*_width(b) for q in boxes)]
            if proposal:
                if not alt and peers:boxes=separate_columns(side,info,boxes,c,d,h,spans)
                groups[side].append((proposal,d,bool(alt)))
                if not alt and (side not in proposals or len(proposal)>len(proposals[side][0])):
                    proposals[side]=(proposal,d)
            elif peers:
                boxes=pane_grid(side,info,boxes,c,d,h)
        walls[side]=boxes
    entrances(infos,proposals)
    for side,info in infos.items():
        boxes=walls[side]
        for proposal,d,alt in groups[side]:
            boxes=replace(side,info,boxes,proposal,d)
            if alt:
                # 交替窗下的檐带、卷闸没有通高证据。
                boxes=[b for b in boxes if not (b['kind']=='curtain' and b['z'][1]<lintel+d)]
            if not alt:
                plain=[b for b in proposal if b['kind']=='band']
                boxes=infill(side,info,boxes,plain,d)
                boxes=podium(side,info,boxes,plain,d)
                base=min(b['z'][0] for b in plain)-.6*d
                if base>lintel+2*d and max(_width(b) for b in plain)>.45*info['g'].shape[1]/info['scale']:
                    boxes=colored_strips(side,info,boxes,lintel-.45*d,base)
                    boxes=podium_rows(side,info,boxes,lintel,base)
        if info['scale']<3 or not info['valid'].any():
            walls[side]=compact(side,suggest(side,info))
            continue
        if not groups[side] and not glass_tower:
            boxes=colored_strips(side,info,boxes,lintel,height)
        if glass_tower and not groups[side]:
            boxes=glazed_grid(side,info,boxes)
            boxes=lobby(side,info,boxes,lintel)
        if groups[side]:
            boxes=edge_refine(info,boxes)
        boxes=reconcile(boxes)
        relabel(info,boxes)
        boxes+=rollers(side,info,boxes,lintel)
        walls[side]=compact(side,boxes or suggest(side,info))
    from infill import refine
    walls=refine(pack,infos,walls)
    import regions
    import copy
    pack['_candidate_prior_rows']=copy.deepcopy([r for group in walls.values() for r in group])
    return regions.refine(pack,infos,walls)


def intervals(rows):
    """只核窗，不拿通高幕墙和落地口约束层线。兼容旧的等距候选。"""
    for r in rows:
        if r.get('kind') not in ('window','band') or r.get('default')=='none':continue
        if 'boxes' in r:
            for b in r['boxes']:
                if b['kind'] in ('window','band'):yield (*b['z'],r['id'],_width(b))
        else:
            for i in range(r.get('repeat',1)):
                off=i*r.get('rise',0)
                yield (r['sill']+off,r['head']+off,r['id'],r.get('width',1)*r.get('count',1))


def clear_line(z,bands,lo,hi):
    """在相邻窗排的净空内，取离候选标高最近的空档。"""
    spans=[]
    for a,b,*_ in sorted(bands):
        if a>=hi or b<=lo:continue
        if not spans or a>spans[-1][1]+.08:spans.append([a,b])
        else:spans[-1][1]=max(spans[-1][1],b)
    for i,(a,b) in enumerate(spans):
        if not a-.04<z<b+.04:continue
        below=spans[i-1][1] if i else max(lo,a-1.2)
        above=spans[i+1][0] if i+1<len(spans) else min(hi,b+1.2)
        return min((p for p in ((a+below)/2,(b+above)/2) if lo<p<hi),key=lambda p:abs(p-z),default=None)
    return z


def check_lines(rows,levels,suggested=()):
    """输入标高列表或展开的层表。逐条列出穿窗的面、组号、范围和可用空档。"""
    bands=list(intervals(rows))
    names=dict(N='北面',S='南面',E='东面',W='西面')
    zs=sorted({float(l['z'] if isinstance(l,dict) else l) for l in levels})
    messages=[]
    for i,z in enumerate(zs):
        hits=[(a,b,key) for a,b,key,_ in bands if a<z<b]
        if not hits:continue
        lo=zs[i-1] if i else -float('inf')
        hi=zs[i+1] if i+1<len(zs) else float('inf')
        choices=[v for v in suggested if lo<v<hi and not any(a<v<b for a,b,_,_ in bands)]
        p=clear_line(z,bands,lo,hi)
        if choices and (p is None or min(abs(v-z) for v in choices)<abs(p-z)+.35):
            p=min(choices,key=lambda v:abs(v-z))
        labels='、'.join(names.get(k[0],'')+' '+k for k in sorted({key for _,_,key in hits}))
        a,b=min(x[0] for x in hits),max(x[1] for x in hits)
        if p is None:
            main=clear_line(z,[b for b in bands if b[3]>=1.2],lo,hi)
            if main is not None and all(w<1.2 for u,v,_,w in bands if u<z<v):
                hint=f'建议按主窗带取 {main:.2f} m，另核错层窄窗'
            else:hint='相邻层之间无净空，请核对层数和窗排'
        else:hint=f'建议标高 {p:.2f} m'
        messages.append(f'{z:g} m 切过{labels}（{a:g}–{b:g} m），{hint}')
    return messages


def level_hints(pack,rows):
    """跨面合并同层窗，先固定标准层之间的空档，再用退台、低层窗和分格补两端。"""
    from bands import roof
    base=median([a['z_m'] for a in pack.get('street',{}).values() if a and a.get('z_m') is not None] or [0])
    top=pack['bounds'][1][2]
    main=(roof(pack) or [top])[0]
    # 半层小窗保留在底稿和切窗检查中，但不能让它抹掉整栋的楼面。
    main_rows=[dict(r,boxes=[b for b in r['boxes'] if not b.get('offset') and not b.get('inferred')]) if 'boxes' in r else r for r in rows]
    bands=list(intervals(main_rows))
    clusters=[]
    for a,b,key,w in sorted(bands,key=lambda x:x[0]+x[1]):
        z=(a+b)/2
        if not base+1.5<z<main or b-a<.54:continue
        if not clusters or z-clusters[-1][0][0]>1.22:clusters.append([])
        clusters[-1].append((z,a,b,w,key[0]))
    typical=min(pack['bounds'][1][:2])
    good=[g for g in clusters if sum(r[3] for r in g)>.24*typical or len({r[-1] for r in g})>=2]
    grid=[g for g in pack.get('storeys',[]) if g.get('correlated') or g['kind']=='窗带']
    distances=np.diff([median(a[0] for a in g) for g in good])
    plausible=[float(t) for t in distances if 2.5<t<5.6]
    if len(plausible)<2 and not grid:return {}
    d=median(plausible) if len(plausible)>=2 else max(grid,key=lambda g:g['bands'])['rise']
    changes=divisions(pack)
    candidates=[]
    for left,right in zip(good,good[1:]):
        lower=max(a[2] for a in left)
        upper=min(a[1] for a in right)
        dist=median(a[0] for a in right)-median(a[0] for a in left)
        if 2.1<dist<1.6*d and upper>lower+.08:
            candidates.append(((lower+upper)/2,'窗间'))
    for g in good:
        z=median(a[0] for a in g)
        for t in (z-d/2,z+d/2):
            if all(abs(u-t)>.58*d for u,_ in candidates):candidates.append((t,'窗排外推'))
    # 退台仅锁定未由窗间定出的层界。避免把薄檐两边各算一层。
    lines=[(base,'街面'),(main,'主屋面')]
    def insert(z,reason):
        if not base<z<main:return
        p=clear_line(z,bands,base,main)
        if (p is None or abs(p-z)>=.5*d) and reason in ('窗间','无清晰窗带，暂均分'):
            p=clear_line(z,[b for b in bands if b[3]>=1.2],base,main)
            reason='各面有冲突，按宽窗估计'
        if p is not None and abs(p-z)<.5*d and all(abs(q-p)>max(2.22,.68*d) for q,_ in lines):
            lines.append((p,reason))
    if pack.get('lintel') and pack['lintel'] in changes:insert(pack['lintel'],'首层顶候选')
    for t,reason in candidates:
        if reason=='窗间':insert(t,reason)
    if pack.get('lintel'):insert(pack['lintel'],'首层顶候选')
    for t in changes:
        if t<base+2.8:continue
        if all(abs(t-u)>.62*d for u,_ in candidates) or any(abs(t-u)<.35*d and r=='窗排外推' for u,r in candidates):
            insert(t,'截面变化')
    for t,r in candidates:
        if r!='窗间':insert(t,r)
    for g in sorted(grid,key=lambda a:-a['bands']):
        if len(plausible)>=2 and abs(g['rise']-d)>.08*d:continue
        for i in range(g['bands']+1):insert(g['z'][0]+i*g['rise'],'分格推算')
    ordered=sorted(lines)
    for (a,_),(b,_) in zip(ordered,ordered[1:]):
        if b-a<1.64*d or (a==base and b<=pack.get('lintel',base)+.05):continue
        n=round((b-a)/d)
        for i in range(1,n):insert(a+(b-a)*i/n,'无清晰窗带，暂均分')
    if any(a<main<b for a,b,_,_ in bands):
        shifted=clear_line(main,bands,base,top)
        if shifted is not None and shifted<top and all(abs(shifted-t)>2 for t,_ in lines if t<main):
            lines=[(shifted if t==main else t,r) for t,r in lines]
    if top-main>=1.8:lines.append((top,'屋顶构架待核'))
    lines.sort()
    # 能错开半层窗时也一并错开。不能错开则列冲突，避免按楼梯小窗丢掉一整层。
    all_bands=list(intervals(rows))
    for i in range(1,len(lines)-1):
        t,reason=lines[i]
        if not any(a<t<b for a,b,_,_ in all_bands):continue
        left,right=lines[i-1][0],lines[i+1][0]
        v=clear_line(t,all_bands,left,right)
        if v is not None and min(v-left,right-v)>2.2 and abs(v-t)<.36*d:
            lines[i]=(v,'避开窄窗')
    import heights
    lines=heights.draft(lines,d,all_bands)
    marks=[round(float(t),3) for t,_ in lines]
    return dict(z=marks,why=[r for _,r in lines],rise=round(float(d),3),cuts=check_lines(rows,marks))


def podium(side,info,boxes,proposal,d):
    """主带下方单独看店面。以整块冷色、贴图连续性及水平边界取代玻璃上的零碎暗格。"""
    s=info['scale']
    lo=info['lintel']
    hi=min(b['z'][0] for b in proposal)-.6*d
    if hi-lo<1.25*d:return boxes
    u,v=round(lo*s),round(hi*s)
    rgb=info['rgb'][u:v].astype('f')
    valid=info['valid'][u:v]
    blue=rgb[:,:,2]-rgb[:,:,0]
    signal=nd.uniform_filter1d(blue.mean(0),max(1,round(s)))
    if np.median(signal)>14:return boxes
    for l,r in smooth_runs((signal>13)&(valid.mean(0)>.78),.85*s):
        if r-l<2.6*s or (blue[:,l:r]>9).mean()<.52:continue
        if not any(b['kind']=='curtain' and overlap(b['z'],(lo,hi))>d and overlap(b['x'],(l/s,r/s))>1 for b in boxes):
            if r-l<3*s or min(l,len(signal)-r)>1.4*s:continue
        # 同一大堂的玻璃可能只在局部落地；在首层单独确定横向范围。
        x=(l/s,r/s)
        ground=info['rgb'][round(info['street']*s):u,l:r].astype('f')
        keep=[]
        for b in boxes:
            if overlap(b['z'],(lo,hi))<.25 or overlap(b['x'],x)<.3:keep.append(b)
        boxes=keep+[_box(side,'curtain',*x,lo,hi,.73)]
        if len(ground):
            mask=(ground[:,:,2]-ground[:,:,0]>8).mean(0)>.35
            for a,t in smooth_runs(mask,1.6*s):
                if t-a>2*s:
                    boxes.append(_box(side,'curtain',(l+a)/s,(l+t)/s,info['street'],lo,.61))
    return boxes


def infill(side,info,boxes,proposal,d):
    """大带间的连续玻璃、窄通高玻璃及未被大带覆盖的独立窗列。"""
    s=info['scale']
    bottom=min(b['z'][0] for b in proposal)
    top=max(b['z'][1] for b in proposal)
    u,v=round(bottom*s),round(top*s)
    if top-bottom<5*d:return boxes
    g=info['g'][u:v]
    valid=info['valid'][u:v]
    mask=np.zeros(g.shape[1],bool)
    for b in proposal:
        x,X=b['x']
        mask[round(x*s):round(X*s)]=True
    # 量典型层高亮墙带连续被暗竖条中断的列。
    heat=nd.uniform_filter1d(np.percentile(g,84,axis=0),max(1,round(.32*s)))
    holes=[]
    for l,r in _runs(~mask):
        if r-l<.75*s:continue
        if l and r<len(mask) and r-l>1.5*d*s and mask.mean()>.68 and valid[:,l:r].mean()>.92:
            holes.append(_box(side,'curtain',l/s,r/s,bottom,top,.64))
        for edge,sign in [(l,1),(r,-1)]:
            if edge in (0,len(mask)) or r-l<2.3*s:continue
            cols=np.arange(edge,edge+sign*round(2.5*s),sign)
            cols=cols[(cols>=l)&(cols<r)]
            baseline=heat[cols[:round(.8*s)]].mean()
            bright=np.flatnonzero(heat[cols]>baseline+21)
            if not len(bright):continue
            n=bright[0]
            if n<.7*s or n>2.2*s:continue
            sl=cols[:n]
            if valid[:,sl].mean()>.9 and baseline<127 and g[:,sl].std()>14:
                holes.append(_box(side,'curtain',sl.min()/s,(sl.max()+1)/s,bottom,top,.58))
    for b in holes:
        boxes=[q for q in boxes if not (q['kind']=='curtain' and overlap(q['x'],b['x'])>.35*_width(b) and overlap(q['z'],b['z'])>d)]
        boxes.append(b)
    return boxes


def glazed_grid(side,info,boxes):
    """大片玻璃的细密竖梃会被误读为成排小窗。仅连接其上、下均有大玻璃的空隙。"""
    s=info['scale']
    glass=[b for b in boxes if b['kind']=='curtain']
    keep=[]
    for b in boxes:
        if b['kind']=='window' and _width(b)<1.45 and np.ptp(b['z'])<2.4:
            x=center(b['x'])
            z=center(b['z'])
            above=[a for a in glass if a['x'][0]-1<x<a['x'][1]+1 and a['z'][0]>z]
            below=[a for a in glass if a['x'][0]-1<x<a['x'][1]+1 and a['z'][1]<z]
            if above and below:
                high=min(above,key=lambda a:a['z'][0])
                low=max(below,key=lambda a:a['z'][1])
                l=max(low['x'][0],high['x'][0])
                r=min(low['x'][1],high['x'][1])
                u,v=low['z'][1],high['z'][0]
                if r-l>6 and v-u<.2*len(info['g'])/s:
                    valid=info['valid'][round(u*s):round(v*s),round(l*s):round(r*s)]
                    if valid.size and valid.mean()>.93:
                        panel=_box(side,'curtain',l,r,u,v,.63)
                        if panel not in keep:keep.append(panel)
                        continue
        keep.append(b)
    return keep


def apex(info,low,d):
    """从带窗底部沿两条对角线累加梯度，寻找切掉多排窗的大三角形入口。"""
    s=info['scale']
    start=round(low*s)
    g=info['g'][start:start+round(5*d*s)]
    if min(g.shape)<2:return None
    dy,dx=np.gradient(nd.gaussian_filter(g,.064*s))
    a,b=np.abs(dx-dy),np.abs(dx+dy)
    left,right=np.zeros((2,g.shape[1]),'f')
    best=(0,0,0)
    for i,(l,r) in enumerate(zip(a-.7*b,b-.7*a),1):
        if i*2>=len(l):break
        left[1:]=left[:-1]+l[1:]
        right[:-1]=right[1:]+r[:-1]
        if i<1.6*d*s:continue
        score=np.minimum(*(nd.maximum_filter1d(x,max(1,round(.65*s))) for x in (left,right)))
        x=i+score[i:-i].argmax()
        best=max(best,(score[x]/i,x/s,low+i/s))
    return best


def entrances(infos,proposals):
    """独立看不清的斜边，在对面相同投影位置找相互印证的尖顶。"""
    candidates={}
    for side,(group,d) in proposals.items():
        low=min(b['z'][0] for b in group)
        if sum(_width(b) for b in group if b['z'][0]<low+d*.5)*infos[side]['scale']<.7*infos[side]['g'].shape[1]:continue
        candidate=apex(infos[side],low,d)
        if candidate and candidate[0]>3.5:candidates[side]=candidate
    for side,(score,x,top) in candidates.items():
        peer=candidates.get(dict(S='N',N='S',E='W',W='E')[side])
        group,d=proposals[side]
        if score<8 and not (peer and abs(peer[1]-x)<d and abs(peer[2]-top)<d and peer[0]>7):continue
        for b in group.copy():
            half=top-center(b['z'])
            if half<.45*d or not overlap((x-half,x+half),b['x']):continue
            l,r=b['x']
            group.remove(b)
            for u,v in [(l,min(x-half,r)),(max(x+half,l),r)]:
                if v-u>1.5:group.append(dict(b,x=[round(float(u),3),round(float(v),3)]))
        low=min(b['z'][0] for b in group)
        # 矩形提议不能向上覆盖三角尖上方仍连续的一排窗。
        cap=min([b['z'][0] for b in group if b['x'][0]<x<b['x'][1] and b['z'][0]>low]+[top])
        group.append(_box(side,'curtain',x-(top-low)*.52,x+(top-low)*.52,low,cap,.57))


def colored_strips(side,info,boxes,low,high):
    """色墙上可能只有很薄的窗缝。比较上下实墙的色度，忽略百叶密纹和广告。"""
    from holes import _parts
    s=info['scale']
    start,stop=max(0,round(low*s)),min(len(info['g']),round(high*s))
    if stop-start<3*s:return boxes
    rgb=info['rgb'][start:stop].astype('f')
    r,g,b=rgb.transpose(2,0,1)
    color=b-r
    saturated=(color<-36).mean()>.08
    if not saturated and high-low>20:return boxes
    if saturated:
        # 高饱和墙面上的密百叶、边框和招牌很容易被看成薄窗。
        boxes=[p for p in boxes if p['kind'] not in ('band','window') or
               np.ptp(p['z'])>1.15 and _width(p)>3 or p['confidence']>.83]
    warm=nd.minimum_filter1d(color,max(1,round(4*s)),axis=0)
    response=nd.uniform_filter(color-warm,(max(1,round(.45*s)),max(1,round(1.15*s))))
    mask=(response>17)&(warm<-12)&info['valid'][start:stop]
    mask=nd.minimum_filter(mask,(max(1,round(.5*s)),max(1,round(3*s))))
    mask=nd.maximum_filter(mask,(max(1,round(.5*s)),max(1,round(3*s))))
    for l,t,u,v,q in _parts(mask):
        if t-l<max(4*(v-u),4*s) or q<.76 or v-u>2.6*s:continue
        a=max(0,u-round(.78*s))
        f=min(len(color),v+round(.78*s))
        if a==u or f==v:continue
        top=color[v:f,l:t].mean()
        bot=color[a:u,l:t].mean()
        inside=color[u:v,l:t].mean()
        if saturated:
            if max(top,bot)>-28 or inside-max(top,bot)<19:continue
            if q<.78 or t-l<6*s or response[u:v,l:t].mean()<39:continue
            if inside>25 or g[u:v,l:t].mean()>101:continue
            # 以色差半高处细化薄缝的上下口。
            line=color[a:f,l:t].mean(1)
            ids=np.flatnonzero(line>max(top,bot)+.46*(line.max()-max(top,bot)))
            if len(ids):u,v=a+ids[0],a+ids[-1]+1
        elif inside<8 or inside-min(top,bot)<17:continue
        x=(l/s,t/s)
        z=((u+start)/s,(v+start)/s)
        old=[p for p in boxes if overlap(x,p['x'])*overlap(z,p['z'])>.18*min(np.ptp(z)*np.ptp(x),np.ptp(p['z'])*_width(p))]
        if any(p['kind'] not in ('band','window') or _width(p)>.68*np.ptp(x) for p in old):continue
        boxes=[p for p in boxes if p not in old]
        boxes.append(_box(side,'band',*x,*z,.68))
    if saturated:panel_seams(side,boxes,rgb,start,s)
    return boxes


def reconcile(boxes):
    """同一位置只给一份底稿。保留大窗带；落地口到窗台为止。"""
    result=[]
    def priority(b):
        return (b['kind']=='opening',-np.ptp(b['z'])*_width(b))
    for b in sorted(boxes,key=priority):
        a,t=b['z']
        l,r=b['x']
        for other in result:
            x,X=other['x']
            u,v=other['z']
            if min(r,X)<=max(l,x) or min(t,v)<=max(a,u):continue
            if b['kind']=='opening' and u-a>1.8:
                t=u
                continue
            options=[(l,r,a,min(t,u)),(l,r,max(a,v),t),(l,min(r,x),a,t),(max(l,X),r,a,t)]
            area=lambda p:(p[1]-p[0])*(p[3]-p[2])
            best=max(options,key=area)
            if area(best)<.58*area((l,r,a,t)):break
            l,r,a,t=best
        else:
            if r-l>.22 and t-a>.28:result.append(dict(b,x=[l,r],z=[a,t]))
    return result


def suggest(side,info):
    """无规律的面只给待认提议，灰面不自动凿洞。"""
    s=info['scale']
    valid=info['valid']
    h,w=np.array(valid.shape)/s
    if w<1.5 or h<2.5:return []
    if len(info['peaks']):
        i=np.argmax(info['weight'])
        z=info['peaks'][i]
        height=info['heights'][i]
    else:
        z=h*.5
        height=min(1.6,h*.45)
    z=np.clip(z,height/2,h-height/2)
    area=valid[round((z-height/2)*s):round((z+height/2)*s)]
    spans=smooth_runs(area.any(0),s)
    l,r=max(spans,key=lambda p:p[1]-p[0],default=(0,w*s))
    reason='灰面或遮挡' if not area.size or area.mean()<.35 else '纹理过碎，未定层距'
    b=_box(side,'band',l/s,r/s,z-height/2,z+height/2,.2)
    b.update(default='none',reason=reason+'，整排仅提议，请看一眼')
    return [b]


def podium_rows(side,info,boxes,lo,hi):
    """上下砖色相近时，按玻璃反光色差接续同列的裙楼长窗。"""
    s=info['scale']
    rgb=info['rgb'][:round(hi*s)].astype('f')
    if len(rgb)<lo*s+2*s:return boxes
    blue=rgb[:,:,2]-rgb[:,:,0]
    for b in boxes.copy():
        if b['kind']!='band' or not lo<center(b['z'])<hi or _width(b)<7:continue
        l,r=np.rint(np.array(b['x'])*s).astype(int)
        line=nd.gaussian_filter1d(blue[:,l:r].mean(1),.14*s)
        response=line-nd.uniform_filter1d(line,max(1,round(3.2*s)))
        peaks,m=find_peaks(response,height=11,prominence=13,distance=2.5*s,width=(.6*s,2.2*s))
        for i,k in enumerate(peaks):
            if k/s<lo+.35 or k/s>hi-.4:continue
            z=[m['left_ips'][i]/s,m['right_ips'][i]/s]
            hits=[v for v in boxes if overlap(v['x'],b['x'])>.18*_width(b) and overlap(z,v['z'])]
            if any(v['kind']!='band' or _width(v)>.65*_width(b) for v in hits):continue
            boxes=[v for v in boxes if v not in hits]
            boxes.append(_box(side,'band',*b['x'],*z,.66))
    return boxes


def edge_refine(info,boxes):
    """只重新量靠近首层的孤立宽带，防止檐口被并到暗窗或广告屏上。"""
    s=info['scale']
    for b in boxes:
        if b['kind']!='band' or _width(b)<5 or b['z'][0]>info['lintel']+1.5:continue
        if b['z'][0]<info['street']+1.5:continue
        l,r=[round(m*s) for m in b['x']]
        a,t=[round(m*s) for m in b['z']]
        if r<=l or t-a<.7*s:continue
        line=info['g'][:,l:r].mean(1)
        grad=np.diff(nd.gaussian_filter1d(line,.08*s))
        # 距现有上下口最近的一对强边缘。
        lows=find_peaks(-grad,height=10)[0]+1
        highs=find_peaks(grad,height=10)[0]+1
        pairs=[(x,y) for x in lows if abs(x-a)<.8*s for y in highs if abs(y-t)<1.65*s and .8*s<y-x<2*s]
        if not pairs:
            if t-a>2.45*s and b['kind']=='band':
                color=info['rgb'][a:t,l:r].astype('f')
                blue=(color[:,:,2]-color[:,:,0]).mean(1)
                if blue[(t-a)//2:].mean()-blue[:(t-a)//2].mean()>12:
                    b['z'][0]=round(float((a+t)/(2*s)),3)
            continue
        x,y=max(pairs,key=lambda p:grad[p[1]-1]-grad[p[0]-1])
        if line[x:y].mean()<np.percentile(line[max(0,x-round(s)):y+round(s)],85)-48:
            b['z']=[round(float(x/s),3),round(float(y/s),3)]
    return boxes


def separate_columns(side,info,boxes,c,d,h,spans):
    """主窗带以外，找独立小窗。楼梯窗可能错半层且在阴影中反向变亮。"""
    if len(c)<6:return boxes
    s=info['scale']
    blocked=np.zeros(info['g'].shape[1],bool)
    for l,r in spans:blocked[max(l-round(.35*s),0):r+round(.35*s)]=True
    for b in boxes:
        if b['kind']=='curtain' and overlap(b['z'],(c[0],c[-1]))>d and _width(b)>2*d:
            l,r=np.rint(np.array(b['x'])*s).astype(int)
            blocked[l:r]=True
    for offset in (0,.5):
        centers=c-offset*d
        tile,valid,diff,score=stack(info,centers,d,h)
        score=np.median(abs(diff),0) if offset else score
        local=nd.maximum_filter1d(score,max(1,round(2*s)))
        mask=~blocked&(score>np.maximum(13,.54*local))&(valid.mean((0,1))>.5)
        for l,r in smooth_runs(mask,.28*s):
            if not .31*s<r-l<2.6*s:continue
            if r-l<.55*s:
                if not offset:continue
                l,r=max(0,l-round(.12*s)),min(len(mask),r+round(.12*s))
            x=(l/s,r/s)
            aligned=[b for b in boxes if b['kind']=='window' and overlap(x,b['x'])>.6*_width(b)
                     and min(abs(centers-center(b['z'])))<.24*d]
            if offset and any(q['kind']=='window' and overlap(q['x'],x)>.45*np.ptp(x)
                              and min(abs(c-center(q['z'])))<.22*d for q in boxes):continue
            # 没有旧窗佐证时，要求阴影两侧都能看到同相位的明暗翻转。
            values=diff[:,l:r].mean(1)
            if len(aligned)<2 and not (offset and (values>12).sum()>=2 and (values<-12).sum()>=3):continue
            if aligned:
                l0,r0=np.median([b['x'] for b in aligned],0)
                x=(l0,r0)
            live=(abs(values)>6)&(valid[:,:,l:r].mean((1,2))>.85)
            if live.sum()<.52*len(c):continue
            start,end=np.flatnonzero(live)[[0,-1]]
            if len(aligned)>=3:boxes=[b for b in boxes if not (b['kind']=='curtain' and _width(b)<2*d and overlap(x,b['x'])>.65*np.ptp(x))]
            for i in range(start,end+1):
                z=centers[i]
                if offset:
                    # 用绝对反差找错层窄窗，反光时窗格比实墙亮。
                    y=info['g'][:,l:r].mean(1)
                    points=np.arange(round((z-.17*d)*s),round((z+.17*d)*s)+1).clip(0,len(y)-1)
                    contrast=nd.uniform_filter1d(y,max(1,round(h*s)))-nd.uniform_filter1d(y,max(1,round(d*s)))
                    z=(points[np.argmax(abs(contrast[points]))]+.5)/s
                if valid[i,:,l:r].mean()<.66 or any(overlap(x,b['x']) and overlap((z-.21*d,z+.21*d),b['z']) for b in boxes):continue
                pane=_box(side,'window',*x,z-.19*d,z+.19*d,.66)
                if offset:pane.update(offset=True,reason='与主窗带错半层，疑似楼梯窗，请看一眼')
                boxes.append(pane)
            blocked[l:r]=True
    return boxes


def panel_seams(side,boxes,rgb,start,s):
    """饱和面板上的横缝有时只有半米高。沿竖向找局部退色，大块则查上缘与密横框。"""
    from holes import _parts
    r,g,b=rgb.transpose(2,0,1)
    k=max(1,round(s))
    color=nd.uniform_filter(b-r,(3,k))
    def add(l,t,u,v):
        x,z=(l/s,t/s),((u+start)/s,(v+start)/s)
        if not any(overlap(p['x'],x)>.22*np.ptp(x) and overlap(p['z'],z)>.12 for p in boxes):
            boxes.append(_box(side,'band',*x,*z,.59))
    shift=max(1,round(1.35*s))
    if len(color)<=2*shift:return
    outside=np.maximum(color[2*shift:],color[:-2*shift])
    delta=color[shift:-shift]-outside
    mask=(delta>16)&(outside<-35)
    m=max(1,round(.3*s))
    mask=nd.maximum_filter(nd.minimum_filter(mask,(m,4*k)),(m,4*k))
    mask=nd.maximum_filter(mask,(m,k))
    for l,t,u,v,q in _parts(mask):
        if t-l<6*k or t-l<5*(v-u) or q<.57 or v-u<.54*s:continue
        # 斜缝不能把整块同色面板带入，收至每一列的局部峰。
        signal=delta[u:v,l:t].max(0)
        active=np.flatnonzero(signal>max(25,.55*signal.max()))
        if not len(active):continue
        l,t=l+active[0],l+active[-1]+1
        if t-l<6*k or np.mean(delta[u:v,l:t].max(0))<29:continue
        if color[u+shift:v+shift,l:t].max(0).mean()<-29:continue
        add(l,t,u+shift,v+shift)
    # 饱和实墙在顶边转入中性色分格。以背景亮度突变为上界，不延伸到天际。
    edge=(color>5)&(g<165)&(g>53)
    edge=nd.uniform_filter(edge.astype('f'),(k,3*k))>.75
    for l,t,u,v,q in _parts(edge):
        if t-l<12*k or t-l<3*(v-u) or v-u<2*k or q<.76 or u<5*k:continue
        if g[v:v+2*k,l:t].size==0 or g[v:v+2*k,l:t].mean()<151:continue
        if color[u-5*k:u-3*k,l:t].mean()>-34:continue
        line=r[u-5*k:v,l:t].mean(1)
        if len(find_peaks(-line,prominence=13)[0])<4:continue
        add(l,t,u,v)
        fringe=color[u-5*k:u,l:t].mean(1)
        stops=np.flatnonzero(fringe>-32)
        if len(stops) and stops[0]<3*k:
            # 从第一道横格到密格边缘，两道之间的过渡留白。
            add(l,t,u-5*k+stops[0],u-round(.8*k))

