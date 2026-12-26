"""首层独立量边。数组从地面向上、沿楼轴递增；贴图为主，首层凹口旁证。"""
from pathlib import Path
import copy
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage as nd
from scipy.signal import find_peaks


def runs(mask):
    return np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)


def appearance(tile, scale, width):
    """分类只是给主笔的建议，不参与边界测量。"""
    tile=np.asarray(tile,dtype='f')
    g=tile.mean(2)
    if min(g.shape)<3:return '待认','看不清'
    horizontal=nd.uniform_filter1d(g,max(1,round(.25*scale)),axis=1)
    vertical=nd.uniform_filter1d(g,max(1,round(.25*scale)),axis=0)
    hz=float(abs(np.diff(horizontal,axis=0)).mean())
    vx=float(abs(np.diff(vertical,axis=1)).mean())
    line=horizontal.mean(1)
    stripes=len(find_peaks(line,prominence=2.5,distance=max(1,round(.06*scale)))[0])
    seams=find_peaks(-vertical.mean(0),prominence=13,distance=max(1,round(.24*scale)))[0]
    seams=seams[(seams>.22*g.shape[1])&(seams<.78*g.shape[1])]
    tone=float(np.median(g))
    if width>3 and tone<77 and np.std(g)>9:return 'open','暗、深，可见内部'
    if stripes>=5 and hz>max(1.4,1.65*vx):return 'loading','细横纹，像卷帘'
    if .8<=width<=2.4 and len(seams) in (1,2) and vx<12:return 'door','有门扇竖缝'
    if vx>max(3,1.8*hz):return 'curtain','亮底竖条纹' if tone>110 else '竖条纹或反光'
    if tone>100 or np.median(tile[:,:,2]-tile[:,:,0])>6:return 'curtain','亮或反光'
    return '待认','暗，材质待认'


def scan(rgb, scale, street=0., height=4.5, *, valid=None):
    """返回实量框、看不清区段和墙柱。height 是门槛以上的首层高度。"""
    s=float(scale)
    empty=dict(boxes=[],unclear=[],walls=[],scale=s)
    if s<12 or len(rgb)<(street+1.8)*s:
        empty['unclear']=[dict(x=[0,round(rgb.shape[1]/s,3)],reason='分辨率不足')]
        return empty
    a=max(0,round((street+.55)*s)); t=min(len(rgb),round((street+min(2.6,height-.3))*s))
    tile=np.asarray(rgb[a:t],dtype='f')
    if len(tile)<s:return empty
    # 多条水平扫描线合票；平滑仅消除像素噪声，不把一间的坐标外推到另一间。
    sm=nd.gaussian_filter1d(tile,max(.5,.045*s),axis=1)
    step=max(1,round(.14*s))
    delta=sm[:,2*step:]-sm[:,:-2*step]
    magnitude=np.linalg.norm(delta,axis=2)/np.sqrt(3)
    strength=np.pad(np.quantile(magnitude,.28,axis=0),(step,step))
    partial=np.pad(np.quantile(magnitude,.8,axis=0),(step,step))
    peaks=find_peaks(strength,height=9,prominence=4,distance=max(1,round(.28*s)))[0]
    # 选最长的平缓墙段作本面材料参照，保留随高度变化的踢脚、石材颜色。
    edge=nd.uniform_filter1d(abs(np.diff(sm,axis=1)).mean((0,2)),max(1,round(.16*s)))
    flat=edge<max(1.8,np.quantile(edge,.38))
    flat=nd.binary_opening(flat,np.ones(max(1,round(.28*s))))
    spans=[(l,r) for l,r in runs(flat) if r-l>.65*s]
    if not spans:
        empty['unclear']=[dict(x=[0,round(rgb.shape[1]/s,3)],reason='糊图或无连续墙柱参照')]
        return empty
    l,r=max(spans,key=lambda p:p[1]-p[0])
    wall=np.median(tile[:,l:r],axis=1)
    # 色调和随高度的纹理共同判断墙；阴影只改变亮度时不切口。
    wall_chroma=wall-wall.mean(1,keepdims=True)
    chroma=sm-sm.mean(2,keepdims=True)
    cd=np.median(np.linalg.norm(chroma-wall_chroma[:,None],axis=2),axis=0)
    gd=np.median(abs(sm.mean(2)-wall.mean(1)[:,None]),axis=0)
    neutral=float(np.median(np.linalg.norm(wall_chroma,axis=1)))<8
    differs=(cd>max(9,float(np.quantile(cd[l:r],.85))+5)) | (gd>max(32,float(np.quantile(gd[l:r],.85))+18))
    # 有色石材的明暗阴影不是开口。采用色相方向，避免把阴影柱并进玻璃。
    wc=np.median(wall_chroma,axis=0)
    if np.linalg.norm(wc)>8:
        color=np.median(chroma,axis=0)
        similarity=(color@wc)/(np.linalg.norm(color,axis=1)*np.linalg.norm(wc)+1e-6)
        walllike=(similarity>.94)&(np.linalg.norm(color,axis=1)>np.linalg.norm(wc)*.5)
        differs[walllike]=False
    if neutral:differs &= gd>24
    differs=nd.binary_closing(differs,np.ones(max(1,round(.25*s))))
    differs=nd.binary_opening(differs,np.ones(max(1,round(.35*s))))
    candidates=[]
    for l,r in runs(differs):
        if r-l<.65*s:continue
        # 把材质阈值边界回吸到最近的连续竖边，而非取模糊阈值本身。
        def nearest(x):
            close=peaks[abs(peaks-x)<.32*s]
            if not len(close):return int(x)
            hit=int(min(close,key=lambda v:abs(v-x)))
            return hit if abs(hit-x)<.18*s else int(x)
        L,R=nearest(l),nearest(r)
        if L is None or R is None or R-L<.65*s:continue
        # 材质回到墙色的细柱才切断，门扇、玻璃梃和贴膜条纹不切成多个口。
        candidates.append((L,R))
    # 同色门：材料可能和墙相近，但两条完整门框及内外局部色差仍可量。
    for l in peaks:
        for r in peaks[(peaks>l+.8*s)&(peaks<l+2.4*s)]:
            if any(min(r,R)>max(l,L) for L,R in candidates):continue
            pad=round(.35*s)
            if l<pad or r+pad>=tile.shape[1]:continue
            if differs[l-pad:l].mean()>.25 or differs[r:r+pad].mean()>.25:continue
            body=np.median(tile[:,l+pad//2:r-pad//2],axis=1)
            sides=.5*(np.median(tile[:,l-pad:l],axis=1)+np.median(tile[:,r:r+pad],axis=1))
            if np.median(np.linalg.norm(body-sides,axis=1))<36:continue
            if strength[l]<17 or strength[r]<17:continue
            # 墙的平滑渐变和石材竖缝没有一整个门高的局部色差。
            if np.mean(np.linalg.norm(body-sides,axis=1)>24)<.8:continue
            candidates.append((int(l),int(r)))
    boxes=[]
    for l,r in candidates:
        w=(r-l)/s
        if valid is not None and np.mean(valid[a:t,l:r])<.82:continue
        inner=tile[:,l+max(1,round(.1*s)):r-max(1,round(.1*s))]
        if not inner.size:continue
        token,look=appearance(inner,s,w)
        # 上沿：本开间横向多数像素同向突变；不把招牌包含在开间内。
        low=max(0,round((street+1.6)*s)); high=min(len(rgb)-1,round((street+height)*s))
        strip=np.asarray(rgb[low:high,l:r],dtype='f')
        head=street+min(height-.35,2.8)
        head_strength=0
        if len(strip)>3:
            vertical=nd.gaussian_filter1d(strip,.06*s,axis=0)
            d=np.linalg.norm(np.diff(vertical,axis=0),axis=2)/np.sqrt(3)
            vote=np.quantile(d,.35,axis=1)
            pad=max(1,round(.3*s))
            flanks=np.concatenate((rgb[low:high,max(0,l-pad):l],rgb[low:high,r:r+pad]),axis=1).astype('f')
            if flanks.shape[1]:
                outside=np.linalg.norm(np.diff(nd.gaussian_filter1d(flanks,.06*s,axis=0),axis=0),axis=2).mean(1)/np.sqrt(3)
                specific=vote-outside
            else:specific=vote
            tops=find_peaks(vote,height=5,prominence=2.5)[0]
            if len(tops):
                peak=tops[np.argmax(specific[tops])]
                head=(low+peak+1)/s
                head_strength=round(float(specific[peak]),2)
        b=dict(side='',kind='opening',x=[round(l/s,3),round(r/s,3)],
               z=[round(street,3),round(head,3)],confidence=.58,default=token,
               appearance=look,measured=True,reason='首层连续竖边及墙柱色差',
               evidence=dict(edge_strength=[round(float(strength[p]),2) for p in (l,r)],scale=round(s,2),head_strength=head_strength))
        boxes.append(b)
    # 单个断项仅在两侧各有两间实量、等宽等距且仍有局部边票时补。
    striped=[b for b in boxes if '竖条纹' in b['appearance'] and .9<np.ptp(b['x'])<2.3]
    if len(striped)>=4:
        width=float(np.median([np.ptp(b['x']) for b in striped]))
        for b in boxes:
            if '竖条纹' not in b['appearance']:continue
            if np.ptp(b['x'])>width+.3:
                target=(b['x'][0]+width)*s
                close=peaks[abs(peaks-target)<.25*s]
                if len(close):
                    b['x'][1]=round(b['x'][0]+width,3)
                    b['evidence']['rhythm_width']=round(width,3)
                    b['evidence']['edge_strength'][1]=round(float(np.max(strength[close])),2)
    boxes.sort(key=lambda b:b['x'])
    accepted=[]; rejected=[]
    for b in boxes:
        l,r=[round(x*s) for x in b['x']]
        inner=tile[:,l:r]
        cool=float(np.median(inner[:,:,2]-inner[:,:,0]))
        evidence=b['evidence']; edges=evidence['edge_strength']; top=evidence['head_strength']
        rhythm='rhythm_width' in evidence or (len(striped)>=4 and b in striped)
        supported=min(edges)>=9 or rhythm
        if b['default']=='curtain':supported &= (cool>6 and top>1.5) or (rhythm and top>1.5)
        elif b['default']=='door':supported &= top>6 or (cool>6 and top>1.5)
        elif b['default']=='loading':supported &= top>2 and np.ptp(b['x'])>1.6
        elif b['default']=='open':supported &= top>6
        else:supported &= top>12 and min(edges)>20
        supported &= 1.8<=np.ptp(b['z'])<=4.5
        supported &= b['x'][0]>=.3 and b['x'][1]<=rgb.shape[1]/s-.3
        if b['default']=='door':supported &= np.ptp(b['z'])<2.6*np.ptp(b['x'])
        if np.ptp(b['x'])<1.1 and np.ptp(b['z'])>2.8:supported=False
        above=rgb[round((b['z'][1]+.3)*s):round((b['z'][1]+.8)*s),l:r].astype('f')
        if above.size and b['default'] in ('curtain','door','待认') and not rhythm:
            supported &= np.linalg.norm(np.median(inner,(0,1))-np.median(above,(0,1)))>22
        pad=max(1,round(.12*s))
        floor=np.asarray(rgb[max(0,round((street+.3)*s)):round((street+.75)*s)],dtype='f')
        foot=[]
        for k in (l,r):
            if k<pad or k+pad>=floor.shape[1]:foot.append(0);continue
            foot.append(float(np.median(np.linalg.norm(floor[:,k:k+pad].mean(1)-floor[:,k-pad:k].mean(1),axis=1))/np.sqrt(3)))
        supported &= min(foot)>6 or rhythm
        if valid is not None:
            for x in (slice(max(0,l-round(.25*s)),l),slice(r,r+round(.25*s))):
                supported &= valid[a:t,x].size>0 and valid[a:t,x].mean()>.88
        if b['default']=='loading':
            line=nd.uniform_filter1d(inner.mean(2),max(1,round(.25*s)),axis=1).mean(1)
            bands=find_peaks(line,prominence=2.5,distance=max(1,round(.06*s)))[0]
            gaps=np.diff(bands)
            supported &= len(gaps)>=4 and np.std(gaps)<.42*np.mean(gaps)
        # 宽口内部若另有多条同样强的竖界，当前范围可能跨了墙柱或多个门面。
        # 密竖纹有整排等宽证据才例外；宽凹口稍后另用网格和贴图双重核实。
        if np.ptp(b['x'])>3 and not rhythm:
            interior=peaks[(peaks>l+.35*s)&(peaks<r-.35*s)]
            count=np.count_nonzero(strength[interior]>max(16,.65*min(edges)))
            if count>=(1 if b['default']=='loading' else 2):supported=False
        if supported:accepted.append(b)
        else:rejected.append(dict(x=b['x'],reason='边框或上沿证据不足，看不清'))
    boxes=repeat_fill(accepted,partial,s)
    walls=[]; cursor=0
    for b in boxes:
        if b['x'][0]>cursor:walls.append([round(cursor,3),b['x'][0]])
        cursor=b['x'][1]
    if cursor<rgb.shape[1]/s:walls.append([round(cursor,3),round(rgb.shape[1]/s,3)])
    unclear=rejected
    if valid is not None:
        for l,r in runs(valid[a:t].mean(0)<.65):
            if r-l>.8*s:unclear.append(dict(x=[round(l/s,3),round(r/s,3)],reason='灰面或遮挡，看不清'))
    if not boxes and np.max(strength)<9:
        unclear.append(dict(x=[0,round(rgb.shape[1]/s,3)],reason='平墙或糊图，无可核开间'))
    return dict(boxes=boxes,unclear=unclear,walls=walls,scale=s)


def repeat_fill(boxes,strength,s):
    result=list(boxes)
    for i in range(1,len(boxes)-2):
        a,b,c,d=boxes[i-1:i+3]
        widths=[np.ptp(t['x']) for t in (a,b,c,d)]
        pitch=b['x'][0]-a['x'][0]
        if pitch<1 or max(widths)-min(widths)>.2:continue
        if abs(d['x'][0]-c['x'][0]-pitch)>.18 or abs(c['x'][0]-b['x'][0]-2*pitch)>.2:continue
        if len({v['default'] for v in (a,b,c,d)})>1:continue
        x=b['x'][0]+pitch; w=float(np.median(widths))
        idx=[round(v*s) for v in (x,x+w)]
        if any(max(strength[max(0,k-round(.16*s)):k+round(.16*s)+1],default=0)<4 for k in idx):continue
        item=copy.deepcopy(b)
        item.update(x=[round(x,3),round(x+w,3)],inferred=True,confidence=.35,
                    reason='遮挡，左右各两间等宽等距及局部竖边补的')
        result.append(item)
    return sorted(result,key=lambda b:b['x'])


def groups(side,boxes):
    """只合并连续、同貌、等宽等距的一排；序号按米数递增。"""
    import holes
    seq=[]
    for box in sorted(boxes,key=lambda b:b['x']):
        b=dict(box,side=side)
        same=False
        if seq:
            g=seq[-1]; f=g[-1]
            same=(b['default']==f['default'] and b['appearance']==f['appearance'] and
                  abs(np.ptp(b['x'])-np.ptp(f['x']))<.22 and
                  max(abs(np.array(b['z'])-f['z']))<.25 and
                  .2<b['x'][0]-f['x'][1]<2.2)
            if same and len(g)>1:
                same=abs((b['x'][0]-f['x'][0])-(g[1]['x'][0]-g[0]['x'][0]))<.22
        if same:seq[-1].append(b)
        else:seq.append([b])
    out=[]
    for i,g in enumerate(seq,1):
        r=holes.rows(g)[0]
        r.update(id=side+'g'+str(i),side=side,kind='opening',boxes=g,measured=True,
                 extent=[g[0]['x'][0],g[-1]['x'][1]],z=g[0]['z'],default=g[0]['default'],
                 appearance=g[0]['appearance'],confidence=min(b['confidence'] for b in g),
                 uncertain=True,why='首层实量，材质请认编号',count=len(g),repeat=1,
                 pitch=round(float(np.median(np.diff([b['x'][0] for b in g]))),3) if len(g)>1 else 0)
        out.append(r)
    return out


def survey(im,pack,side,resample=None):
    from prepare import camera
    name={'S':'South','N':'North','E':'East','W':'West'}[side]
    _,axis,_,s,_=camera(pack['bounds'],name,max(im.size))
    if s<16 and resample is not None:
        im,bounds=resample(side)
        _,axis,_,s,_=camera(bounds,name,max(im.size))
    rgb=np.asarray(im.convert('RGB'))[44:-44,44:-44][::-1,::-1 if side in 'NW' else 1]
    street=(pack.get('street',{}).get(side) or {}).get('z_m',0) or 0
    head=pack.get('lintel',street+4.5)
    gray=np.max(abs(rgb.astype('f')-128),axis=2)<5
    background=np.max(abs(rgb.astype('f')-np.array([238,242,246])),axis=2)<8
    valid=~(gray|background)
    result=scan(rgb,s,street,max(3.,head-street),valid=valid)
    # 首层网格中真实的退进可旁证大堂、车道边；仅取同时有贴图竖边的凹口。
    sections=[r for r in pack.get('outlines',[]) if r['z'][0]<=street+1.5<r['z'][1]]
    normal=1-axis
    outer=pack['bounds'][int(side in 'NE')][normal]
    for section in sections:
        for poly in section['polygons']:
            ring=poly['outer']
            outer=(max if side in 'NE' else min)(v[normal] for v in ring)
            for p,q in zip(ring,ring[1:]+ring[:1]):
                l,r=sorted((p[axis],q[axis]))
                depth=abs(p[normal]-outer)
                if abs(p[normal]-q[normal])>.03 or r-l<3 or not .3<depth<.42*np.ptp(np.array(pack['bounds'])[:,normal]):continue
                # 排除背墙与凸出的邻楼：凹口两端要有连续竖向贴图边，内部要可见。
                tile=rgb[max(0,round((street+.6)*s)):round((street+2.6)*s)]
                def border(x):
                    pad=max(1,round(.15*s)); votes=[]
                    for k in range(round((x-.25)*s),round((x+.25)*s)+1):
                        if k<pad or k+pad>=tile.shape[1]:continue
                        votes.append(float(np.quantile(np.linalg.norm(tile[:,k:k+pad].mean(1).astype('f')-tile[:,k-pad:k].mean(1),axis=1),.5)))
                    return max(votes,default=0)
                if min(border(l),border(r))<12:continue
                if l<.3 or r>rgb.shape[1]/s-.3:continue
                if np.mean(valid[round((street+.6)*s):round((street+2.6)*s),max(0,round((l-.3)*s)):round((r+.3)*s)])<.88:continue
                if any(valid[round((street+.6)*s):round((street+2.6)*s),round((x-.2)*s):round((x+.2)*s)].mean()<.9 for x in (l,r)):continue
                inside=tile[:,max(0,round(l*s)):round(r*s)].astype('f')
                if not inside.size or inside.std()<8:continue
                token,look=appearance(inside,s,r-l)
                if token not in ('open','curtain'):continue
                peers=[b for b in result['boxes'] if min(r,b['x'][1])-max(l,b['x'][0])>.1]
                rejected=[b for b in result['unclear'] if min(r,b['x'][1])-max(l,b['x'][0])>.1 and b['reason'].startswith('边框')]
                evidence=peers+rejected
                if not evidence or min(abs(b['x'][0]-l) for b in evidence)>.4 or min(abs(b['x'][1]-r) for b in evidence)>.4:continue
                top=max((b['z'][1] for b in peers),default=street+min(3,head-street))
                if token=='open':
                    # 凹口延续到下一个截面时，过梁在更高处；从网格截面核上沿。
                    top=max(top,section['z'][1])
                    for above in pack.get('outlines',[]):
                        if abs(above['z'][0]-top)>.05:continue
                        if any(any(abs(v[axis]-l)<.2 and abs(v[normal]-p[normal])<.2 for v in a['outer']) for a in above['polygons']):
                            top=min(above['z'][1],street+6)
                b=dict(side=side,kind='opening',x=[round(l,3),round(r,3)],z=[round(street,3),round(top,3)],
                       confidence=.62,default=token,appearance=look,measured=True,
                       reason='首层网格凹口两边与贴图连续竖边吻合',evidence=dict(depth=round(depth,3),scale=round(s,2)))
                result['boxes']=[a for a in result['boxes'] if min(r,a['x'][1])-max(l,a['x'][0])<.1]+[b]
    result['boxes'].sort(key=lambda b:b['x'])
    unclear=[]
    for u in result['unclear']:
        pieces=[u['x']]
        for b in result['boxes']:
            l,r=b['x']
            pieces=[(a,c) for x,X in pieces for a,c in ((x,min(X,l)),(max(x,r),X)) if c-a>.7]
        unclear.extend(dict(u,x=list(pair)) for pair in pieces)
    result['unclear']=[]
    for u in sorted(unclear,key=lambda u:u['x']):
        if result['unclear'] and u['x'][0]<=result['unclear'][-1]['x'][1]+.15:
            result['unclear'][-1]['x'][1]=max(u['x'][1],result['unclear'][-1]['x'][1])
        else:result['unclear'].append(u)
    result['rows']=groups(side,result['boxes'])
    result['walls']=[];cursor=0
    for b in result['boxes']:
        if b['x'][0]>cursor:result['walls'].append([round(cursor,3),b['x'][0]])
        cursor=max(cursor,b['x'][1])
    if cursor<rgb.shape[1]/s:result['walls'].append([round(cursor,3),round(rgb.shape[1]/s,3)])
    return result


def integrate(pack,walls,views,resample=None,root=None):
    """上层备料后加入首层实量；未覆盖的旧候选继续兼容，重叠的退役。"""
    from concurrent.futures import ThreadPoolExecutor
    def measure(name):
        # 与复核、独立重跑使用同一份已保存的贴图，避免有损编码让临界细纹时有时无。
        path=Path(root)/(name+'.webp') if root is not None else None
        if path is not None and path.is_file():
            with Image.open(path) as image:im=image.convert('RGB')
        else:im=views[name]
        return survey(im,pack,name[0],resample)
    with ThreadPoolExecutor(4) as pool:
        results=dict(zip(views,pool.map(measure,views)))
    surveys={}
    for name,im in views.items():
        side=name[0]; data=results[name]; surveys[side]=data
        if not data['rows']:continue
        street=(pack.get('street',{}).get(side) or {}).get('z_m',0) or 0
        retired=[]; keep=[]
        measured=[b for r in data['rows'] for b in r['boxes']]
        def covered(box):
            return any(min(box['x'][1],p['x'][1])-max(box['x'][0],p['x'][0])>.02 and
                       min(box['z'][1],p['z'][1])-max(box['z'][0],p['z'][0])>.3 for p in measured)
        for r in walls[side]:
            boxes=[b for b in r['boxes'] if not (b['z'][0]<street+.75 and b['z'][1]<street+5.5 and covered(b))]
            if r['kind']=='opening':
                retired.append(r)
                # 没量清的区域沿用旧候选，避免只新增一扇门却清掉整面旧首层。
                for j,b in enumerate((b for b in r['boxes'] if not covered(b)),1):
                    old=dict(r,id=r['id']+'old'+str(j),boxes=[b],extent=b['x'],z=b['z'],count=1,repeat=1)
                    keep.append(old)
                continue
            if boxes:keep.append(dict(r,boxes=boxes))
            else:retired.append(r)
        # 新旧 g 号同名时以实量为准；旧声明引用其他编号仍有兜底。
        pack.setdefault('retired_rows',[]).extend(retired)
        walls[side]=keep+data['rows']
    pack['bays']={s:{k:v for k,v in d.items() if k not in ('rows','boxes')} for s,d in surveys.items()}
    return walls


def describe(row):
    g=row['boxes']; n=len(g); a,c=row['extent']
    pitch=f" 每 {row['pitch']:g}" if n>1 else ''
    return (f"{row['id']} ×{n} {a:g}–{c:g}{pitch} 宽 {np.median([np.ptp(b['x']) for b in g]):.2f} "
            f"高 {np.ptp(row['z']):.2f}，{row['appearance']}，猜 {row['default']}"+
            ('，含遮挡补项' if any(b.get('inferred') for b in g) else ''))


def rank(row,box):
    """同一层里从坐标小端起第几个。上部一排的编号可能跨两层，存放顺序也不按坐标。"""
    tall=lambda b:b['z'][1]-b['z'][0]
    return 1+sum(q['x'][0]<box['x'][0]-1e-6 and min(q['z'][1],box['z'][1])-max(q['z'][0],box['z'][0])>.5*min(tall(q),tall(box)) for q in row['boxes'])


def select(row,box,index,directive):
    """only 是同一层里从坐标小端起的 1 基序号；from/to 取整间，不裁口。"""
    if 'only' in directive and rank(row,box) not in directive['only']:return False
    center=sum(box['x'])/2
    return directive.get('from',-float('inf'))<=center<=directive.get('to',float('inf'))


def validate_selection(directive,source):
    from syntax import InputError
    if 'only' in directive:
        only=directive['only']
        if not isinstance(only,list) or not only or any(type(i) is not int or i<1 or i>len(source['boxes']) for i in only):
            raise InputError('only 请填本组有效间号，从 1 起')
    for k in ('from','to'):
        if k in directive and (type(directive[k]) not in (int,float) or not np.isfinite(directive[k])):
            raise InputError(k+' 请填米数')
    if directive.get('from',-float('inf'))>=directive.get('to',float('inf')):
        raise InputError('请满足 from < to')


def snap(b,records):
    """手写首层两边都接近同一间才吸附；整条手写玻璃仅提示车道冲突。"""
    from declare import fid
    from facade import spans
    levels={l['id'] for l in b.levels if fid(l['id'])=='G'}
    measured=[(r['id'],p) for r in records if r.get('measured') for p in r['boxes']]
    if not measured:return
    changes=[]
    for side,rows in b.rows.items():
        expanded=[]
        for row in rows:
            if row.get('auto') or 'wall' in row or not levels.intersection(row.get('selected',())) or row['kind'] not in ('door','curtain','window'):
                expanded.append(row);continue
            ranges=list(spans(row)) if row['kind']=='window' else [row['door'] if row['kind']=='door' else [row.get('from',-1e8),row.get('to',1e8)]]
            peers=[(name,p) for name,p in measured if p['side']==side]
            moving=not row.get('exact') and any(max(abs(a-p['x'][0]),abs(c-p['x'][1]))<=.6 for a,c in ranges for _,p in peers)
            if not moving:
                if row['kind'] in ('curtain','window'):
                    for name,p in peers:
                        if p['default']=='open' and any(min(c,p['x'][1])-max(a,p['x'][0])>.5 for a,c in ranges):
                            b.review.append(f"请看一眼：手写玻璃覆盖 {name} {p['x'][0]:.2f}–{p['x'][1]:.2f} 米，暗而深，像车道口")
                expanded.append(row);continue
            if row['selected']-levels:
                expanded.append(dict(row,selected=row['selected']-levels))
                row=dict(row,selected=row['selected']&levels)
            for a,c in ranges:
                item=dict(row)
                if row['kind'] in ('curtain','window'):
                    for name,p in peers:
                        if p['default']=='open' and min(c,p['x'][1])-max(a,p['x'][0])>.5:
                            b.review.append(f"请看一眼：手写玻璃覆盖 {name} {p['x'][0]:.2f}–{p['x'][1]:.2f} 米，暗而深，像车道口")
                near=[(max(abs(a-p['x'][0]),abs(c-p['x'][1])),name,p) for name,p in peers
                      if max(abs(a-p['x'][0]),abs(c-p['x'][1]))<=.6]
                if near and not row.get('exact'):
                    _,name,p=min(near,key=lambda v:v[0]); x,X=p['x']
                    if row['kind']=='door':item['door']=[x,X]
                    else:
                        item.update({'from':x,'to':X})
                        if row['kind']=='window':item.update(width=X-x,pitch=X-x,fit=False)
                    item['bay_snapped']=True
                    changes.append(dict(key=row['key'],before=[a,c],after=[x,X],bay=name,evidence=p['reason']))
                elif row['kind']=='window' and len(ranges)>1:
                    item.update({'from':a,'to':c},width=c-a,pitch=c-a)
                expanded.append(item)
        b.rows[side]=expanded
    if changes:
        b.stats['bay_snap']=changes
        b.review.append('首层按实量开间吸附 '+ '、'.join(dict.fromkeys(d['key'] for d in changes))+'，依据见 audit/result.json；exact:true 保留原位')


def comparison(im,pack,side,rows,path):
    """原图在上，独立开间框和编号在下，供逐面人工检查。"""
    from prepare import camera
    name={'S':'South','N':'North','E':'East','W':'West'}[side]
    _,_,_,s,pixel=camera(pack['bounds'],name,max(im.size))
    base=(pack.get('street',{}).get(side) or {}).get('z_m',0) or 0
    top=base+max(5,pack.get('lintel',base+4.5)-base+.5)
    lo=max(0,round(pixel(0,top)[1])); hi=min(im.height,round(pixel(0,base-.3)[1]))
    original=im.crop((44,lo,im.width-44,hi))
    marked=original.copy(); draw=ImageDraw.Draw(marked); font=ImageFont.load_default(size=13)
    for r in rows:
        for i,b in enumerate(r['boxes'],1):
            x,y=pixel(b['x'][0],b['z'][1]); X,Y=pixel(b['x'][1],b['z'][0]); x,X=sorted((x-44,X-44))
            draw.rectangle((x,y-lo,X,Y-lo),outline='#ff2040',width=2)
            label=r['id']+(f'.{i}' if len(r['boxes'])>1 else '')+('*' if b.get('inferred') else '')
            draw.text((x+1,y-lo+2),label,fill='yellow',font=font,stroke_width=1,stroke_fill='black')
    board=Image.new('RGB',(original.width,original.height*2+8),'white')
    board.paste(original,(0,0)); board.paste(marked,(0,original.height+8)); board.save(path,quality=95)
