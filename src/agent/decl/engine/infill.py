"""对四面初稿做局部复量。只有跨排支持时才替换原有的一整片玻璃。"""
from collections import defaultdict
from statistics import median
import numpy as np
from scipy import ndimage as nd
from holes import _box, _runs, _width, _parts
from regular import center,overlap,smooth_runs,stack,reconcile,compact


def screen(info):
    """密集竖杆、低反差网纹，缺少贯穿的水平窗带。排除平灰和蓝色反射。"""
    s=info['scale']
    start=round(s*info['lintel'])
    g=info['g'][start:]
    valid=info['valid'][start:]
    if min(g.shape)<3 or valid.mean()<.45:return False
    r,_,b=info['rgb'][start:].astype('f').transpose(2,0,1)
    dx=np.abs(np.diff(g,axis=1))
    dy=np.abs(np.diff(g,axis=0))
    return (np.mean(b[valid]-r[valid])<5 and dx.mean()>4 and dx.mean()>1.24*dy.mean()
            and np.mean(dx>6)>.24 and np.std(g[valid])<42)


def screened_rows(side,info,borrowed=()):
    s=info['scale']
    a=info['lintel']
    t=(info.get('roof') or [len(info['g'])/s])[0]
    if t-a<2.5:return []
    levels=[a]+[v for v in info['changes'] if a+3<v<t-3]+[t]
    lines=[a]
    for low,high in zip(levels,levels[1:]):
        if high-low<2.6:continue
        lines.extend(np.linspace(low,high,max(1,round((high-low)/3.5))+1)[1:])
    result=[]
    for low,high in borrowed or zip(lines,lines[1:]):
        height=high-low
        z=low+.51*height
        h=min(1.65,.46*height)
        if borrowed:z,h=center((low,high)),height
        mask=info['valid'][round((z-h/2)*s):round((z+h/2)*s)]
        if not mask.size:continue
        for l,r in smooth_runs(mask.mean(0)>.78,.3*s):
            if r-l<2.7*s:continue
            n=max(1,round((r-l)/s/3.1))
            pitch=(r-l)/s/n
            w=min(1.85,.62*pitch)
            for i in range(n):
                x=l/s+(i+.5)*pitch
                result.append(dict(_box(side,'window',x-w/2,x+w/2,z-h/2,z+h/2,.38),
                                   inferred=True,reason='推断：棚网或遮挡，按同类层估排，请对平面核窗'))
    return result


def core(side,info,boxes):
    """从低纹理立墙上的小暗孔求各列自己的相位，避免把核心筒并进两侧幕墙。"""
    s=info['scale']
    for b in boxes.copy():
        if b['kind']!='curtain' or _width(b)<10 or np.ptp(b['z'])<26:continue
        x,X,u,v=[round(t*s) for t in (*b['x'],*b['z'])]
        g=info['g'][u:v,x:X]
        # 连续、低纹理的大片列才可能是实墙。玻璃中密集分格不算小窗。
        rough=abs(np.diff(g,axis=0)).mean(0)
        smooth=nd.uniform_filter1d(rough,max(1,round(s)))<2.0
        if smooth.mean()<.12:continue
        field=nd.uniform_filter(g,(round(1.3*s),round(1.8*s)))-nd.gaussian_filter(g,.08*s)
        points=defaultdict(list)
        for l,r,a,t,q in _parts(field>9):
            if not (.26*s<r-l<1.65*s and .23*s<t-a<1.12*s and q>.5):continue
            if field[a:t,l:r].max()<15 or not smooth[max(0,l-round(.6*s)):r+round(.6*s)].any():continue
            x0=(r+l)/2
            key=min(points,key=lambda v:abs(v-x0),default=x0)
            points[key if abs(key-x0)<.42*s else x0].append((l,r,a,t))
        columns=[]
        for items in points.values():
            if len(items)<6:continue
            z=np.array([(a+t)*.5/s for l,r,a,t in items])
            steps=np.diff(z)
            good=steps[(steps>2.55)&(steps<5.4)]
            if len(good)<5:continue
            d=np.median(good)
            if np.mean(abs(steps-d)<.16)<.6:continue
            l,r,a,t=np.array(items).T
            anchor=z[len(z)//2]
            start=np.median(z-np.round((z-anchor)/d)*d)
            residual=abs((z-start)/d-np.round((z-start)/d))
            live=z[residual<.09]
            if len(live)<6:continue
            # 用整列拟合间距，避免单层反光把很窄的窗挤到相邻像素行。
            order=np.rint((live-live.min())/d)
            d,start=np.polyfit(order,live,1)
            L,R=np.median(l),np.median(r)
            h=np.median(t-a)/s
            panes=[]
            for level in start+d*np.arange(int(order.max())+1):
                i=np.argmin(abs(z-level))
                measured=abs(z[i]-level)<.14*d
                mid=level+u/s
                pane=_box(side,'window',(x+L)/s,(x+R)/s,mid-h/2,mid+h/2,.78 if measured else .49)
                pane.update(offset=True,reason='独立量取窄窗列' if measured else '推断：同列上下窄窗')
                if not measured:pane['inferred']=True
                panes.append(pane)
            columns.append((L,R,panes))
        if not columns:continue
        for l,r in smooth_runs(smooth,.9*s):
            matches=[p for L,R,p in columns if l<=(L+R)/2<r]
            if len(matches)<2 or r-l<3*s:continue
            left,right=(x+l)/s,(x+r)/s
            out=[]
            for old in boxes:
                if old['kind']!='curtain' or overlap(old['z'],b['z'])<.6*np.ptp(b['z']) or not overlap(old['x'],(left,right)):
                    out.append(old)
                else:
                    for i,j in ((old['x'][0],left),(right,old['x'][1])):
                        if j-i>.6:out.append(dict(old,x=[round(i,3),round(j,3)]))
            boxes=out+sum(matches,[])
    return boxes


def tinted(side,info,boxes):
    """裙楼玻璃跨层延伸。绿色玻璃须有水平边界，排除贴地绿化。"""
    s=info['scale']
    rgb=info['rgb'][:round((info['lintel']+18)*s)].astype('f')
    if min(rgb.shape[:2])<3:return boxes
    r,g,b=rgb.transpose(2,0,1)
    k=max(1,round(s))
    valid=info['valid'][:len(g)]
    green=(g-r>7)&(g-b>15)&(g>48)
    blue=(b-r>29)&(g-r>12)&(b>115)
    for mask,kind in ((green,'green'),(blue,'blue')):
        if mask.sum()<16*s*s:continue
        fill=nd.uniform_filter((mask&valid).astype('f'),(k,2*k))>.52
        if kind=='blue':
            # 反光条和横梃把色域分开，先按竖列合票，再量上下边缘。
            close=max(1,round(2.6*s))
            fill=nd.minimum_filter(nd.maximum_filter(fill,close),close)
        fill=nd.maximum_filter1d(fill,k,axis=1)
        for l,t,u,v,q in _parts(fill):
            if v-u<2.4*s or t-l<5*s or q<.48:continue
            if kind=='green' and (u/s<info['street']+1.5 or (v-u)>.88*(t-l)):continue
            if kind=='blue' and (v-u<5*s or t-l<7*s):continue
            if valid[u:v,l:t].mean()<.86:continue
            # 同一片玻璃的横框上下连续，不能将广告和植被单独外推。
            spans=smooth_runs(mask[u:v,l:t].mean(0)>.41,(2.5 if kind=='blue' else 1.35)*s)
            if not spans:continue
            a,c=max(spans,key=lambda p:p[1]-p[0])
            if c-a<.55*(t-l):continue
            x=((a+l)/s,(c+l)/s)
            z=(u/s,v/s)
            hits=[p for p in boxes if overlap(p['z'],z) and overlap(p['x'],x)]
            if kind=='blue':
                low=max([p['z'][1] for p in hits if p['kind']=='opening']+[info['lintel']])
                z=(max(z[0],low),z[1])
                if z[1]-z[0]<5:continue
                hits=[p for p in hits if overlap(p['z'],z)]
            if any(p['kind'] in ('opening','curtain') for p in hits):continue
            if any(_width(p)>.65*np.ptp(x) for p in hits):continue
            boxes=[p for p in boxes if p not in hits]+[_box(side,'curtain',*x,*z,.71)]
    return boxes


def extend_glass(info,boxes):
    """高塔下缘两侧都有同色玻璃，补回楼影截断的同层缺口。"""
    s=info['scale']
    glass=[b for b in boxes if b['kind']=='curtain']
    for b in glass:
        if np.ptp(b['z'])<25:continue
        bottom=b['z'][0]
        l,r=b['x']
        below=[q for q in glass if abs(q['z'][1]-bottom)<1 and overlap(q['x'],b['x'])>3
               and 4<np.ptp(q['z'])<np.ptp(b['z']) and _width(q)<.7*_width(b)]
        if len(below)<2:continue
        start=max(q['z'][0] for q in below)
        if start<info['lintel'] or bottom-start<3:continue
        if any(p['kind']=='window' and overlap(p['z'],(start,bottom)) and overlap(p['x'],b['x']) for p in boxes):continue
        pixels=info['rgb'][round(start*s):round(bottom*s),round(l*s):round(r*s)].astype('f')
        if not pixels.size:continue
        red,green,blue=pixels.transpose(2,0,1)
        if (green>=red-6).mean()<.61 or (red>200).mean()>.23:continue
        if np.std(green)<14:continue
        # 保留确有证据的两翼。只补它们与上大块之间的同层空档。
        occupied=np.zeros(green.shape[1],bool)
        for p in below:
            x,X=p['x']
            occupied[max(0,round((x-l)*s)):round((X-l)*s)]=True
        for a,t in _runs(~occupied):
            if t-a<3*s:continue
            x=(l+a/s,min(r,l+t/s))
            if any(overlap(p['x'],x)>1 and overlap(p['z'],(start,bottom))>2 for p in boxes):continue
            boxes.append(dict(_box(b['side'],'curtain',*x,start,bottom,.58),
                              inferred=True,reason='推断：同列幕墙和同层两侧玻璃连续'))
    return boxes


def bridge(side,info,boxes):
    """窗带内的局部断口：若多层上下口都横跨缺段，接续反光弱的横窗。"""
    s=info['scale']
    rows=defaultdict(list)
    for b in boxes:
        if b['kind']=='band':rows[tuple(b['z'])].append(b)
    gaps=defaultdict(list)
    for key,group in rows.items():
        ordered=sorted(group,key=lambda b:b['x'])
        for a,b in zip(ordered,ordered[1:]):
            x,X=a['x'][1],b['x'][0]
            if X-x<1.25 or X-x>min(_width(a),_width(b))*1.4:continue
            l,r=round(x*s),round(X*s)
            u,v=[round(t*s) for t in key]
            pad=round(.65*s)
            g=info['g'][u-pad:v+pad,l:r]
            if len(g)<v-u+2*pad or not g.size:continue
            line=g.mean(1)
            contrast=abs(np.mean(line[:pad])-np.mean(line[pad:-pad]))+abs(np.mean(line[-pad:])-np.mean(line[pad:-pad]))
            gaps[(round(x),round(X))].append((a,b,contrast))
    for pairs in gaps.values():
        if len(pairs)<4 or np.median([c for _,_,c in pairs])<32:continue
        for a,b,c in pairs:
            if c<12 or b not in boxes or a not in boxes:continue
            a['x'][1]=b['x'][1]
            boxes.remove(b)
    return boxes

def echo(side,info,boxes,peers):
    """本面已量到一段主窗带，其余层沿邻面的实测相位逐层验反差。"""
    s=info['scale']
    width=info['g'].shape[1]/s
    def long(p):
        return p['kind']=='band' and _width(p)>.12*width and np.ptp(p['z'])>1
    own=[center(p['z']) for p in boxes if long(p)]
    if len(set(own))<4:return boxes
    for bands in peers:
        strong=[p for p in bands if p['kind']=='band' and _width(p)>.5*width]
        if len(strong)<7:continue
        ref={center(p['z']):p for p in strong}
        if sum(min(abs(z-v) for v in own)<.4 for z in ref)<4:continue
        d=np.median(np.diff(sorted(ref)))
        if not 2.5<d<5.5:continue
        missing=[z for z in sorted(ref) if min(abs(z-v) for v in own)>.53*d and z>info['lintel']+d]
        if len(missing)<3:continue
        centers=np.array(missing)
        h=median(np.ptp(ref[z]['z']) for z in missing)
        _,valid,diff,score=stack(info,centers,d,h)
        # 同一横向范围的多数层都有反差。保留断开的实墙和纯灰列。
        valid=valid.mean(1)>.65
        contrast=nd.uniform_filter1d(diff,max(1,round(s)),axis=1)
        live=((contrast>4)&valid).mean(0)>.42
        if live.mean()<.26:continue
        spans=[(l,r) for l,r in smooth_runs(live,1.8*s) if r-l>3*s]
        if not spans:continue
        proposal=[]
        for i,z in enumerate(missing):
            for l,r in spans:
                if valid[i,l:r].mean()<.6:continue
                if (contrast[i,l:r]>3).mean()<.19 and (i==0 or i==len(missing)-1):continue
                a,t=ref[z]['z']
                pane=_box(side,'band',l/s,r/s,a,t,.63)
                if contrast[i,l:r].mean()<8:pane.update(inferred=True,reason='推断：同列及邻面同标高窗带')
                proposal.append(pane)
        if len(proposal)<3:continue
        from regular import trim_glass
        keep=boxes
        for l,r in spans:
            segment=[p for p in proposal if abs(p['x'][0]-l/s)<.01]
            if not segment:continue
            z=(segment[0]['z'][0]-.24*d,segment[-1]['z'][1]+.24*d)
            new=[]
            for b in keep:
                if b['kind']=='curtain':new.extend(trim_glass(b,z,(l/s,r/s)))
                else:new.append(b)
            keep=new
        return reconcile(keep+proposal)
    return boxes


def framed(side,info,boxes):
    """密横格栅上下若有两排重复竖梃，量竖梃覆盖的明窗，留开横格栅。"""
    s=info['scale']
    for b in boxes.copy():
        if b['kind']!='band' or _width(b)<9 or b['z'][0]>info['lintel']+8:continue
        l,r,u,v=[round(x*s) for x in (*b['x'],*b['z'])]
        crop=info['g'][:,l:r]
        if v-u<3 or u<2*s or len(crop)-v<s or crop.shape[1]<s:continue
        mid=crop[u:v]
        if abs(np.diff(mid,axis=0)).mean()<22:continue
        lo,hi=max(0,u-round(4*s)),min(len(crop),v+round(4*s))
        panel=crop[lo:hi]
        dx=abs(np.diff(panel,axis=1)).mean(1)
        dy=abs(np.gradient(panel,axis=0)).mean(1)
        runs=smooth_runs((dx>7)&(dx>1.18*dy)&(panel.mean(1)>mid.mean()+18),.27*s)
        bands=[(a+lo,c+lo) for a,c in runs if c-a>s and min(abs(c+lo-u),abs(a+lo-v))<.52*s]
        if len(bands)!=2 or bands[0][1]>u+.25*s or bands[1][0]<v-.25*s:continue
        profiles=[abs(np.diff(crop[a:c].mean(0))) for a,c in bands]
        if np.corrcoef(profiles)[0,1]<.35:continue
        boxes=[p for p in boxes if p!=b and not (p['kind']=='window' and overlap(p['x'],b['x'])
               and any(overlap(p['z'],(a/s,c/s))>.5*np.ptp(p['z']) for a,c in bands))]
        boxes.extend(dict(_box(side,'band',*b['x'],a/s,c/s,.79),_origin=b.get('_origin')) for a,c in bands)
    return boxes


def ground_glass(info,boxes):
    """去掉贴地绿篱和大片暗格栅。门厅竖框若延续到裙楼色玻璃一侧则补高。"""
    s=info['scale']
    rgb=info['rgb']
    for b in boxes.copy():
        if b['kind']!='curtain' or b['z'][0]>info['street']+.45 or _width(b)<8:continue
        x,X,u,t=[round(v*s) for v in (*b['x'],*b['z'])]
        if t/s>info['lintel']+1:continue
        crop=rgb[max(0,u):t,x:X].astype('f')
        if not crop.size:continue
        r,g,blue=crop.transpose(2,0,1)
        if ((g>r+16)&(g>blue+28)).mean()>.58 and abs(np.diff(g,axis=0)).mean()>9:
            boxes.remove(b)
            continue
        for upper in boxes.copy():
            if upper['kind']!='curtain' or not .4<upper['z'][0]-b['z'][1]<3.5:continue
            if overlap(upper['x'],b['x'])<5 or np.ptp(upper['z'])>12:continue
            l,h=[round(v*s) for v in upper['z']]
            # 两侧由上部冷色玻璃和下部连续暗格栅共同定位，保留上层真实横缝。
            signal=rgb[l:h,x:X].astype('f')
            if not signal.size:continue
            cool=(signal[:,:,2]-signal[:,:,0]).mean(0)
            low=crop.mean((0,2))
            candidates=smooth_runs((cool>4)&(low>48),.8*s)
            if not candidates:continue
            a,c=max(candidates,key=lambda p:p[1]-p[0])
            if c-a<5*s or min(a,len(low)-c)>.6*s:continue
            if min(abs(x+c-upper['x'][0]*s),abs(x+a-upper['x'][1]*s))>4*s:continue
            rest=np.r_[low[:a],low[c:]]
            if len(rest)<5*s or np.median(rest)>44:continue
            b['x']=[round((x+a)/s,3),round((x+c)/s,3)]
            b['z'][1]=upper['z'][1]
            break
    return boxes


def plain(info,b):
    """口的两侧总有门框、墙柱或明暗差；有一侧里外一个样，就是墙面。"""
    s=info['scale'];g=info['g'];z=b['z'][0]
    lo,hi=round((z+.5)*s),round(min(b['z'][1]-.2,z+2.4)*s)
    for x,k in ((b['x'][0],1),(b['x'][1],-1)):
        i,o=sorted((round((x+k*.1)*s),round((x+k*.6)*s))),sorted((round((x-k*.6)*s),round((x-k*.1)*s)))
        inside,outside=g[lo:hi,max(0,i[0]):max(0,i[1])],g[lo:hi,max(0,o[0]):max(0,o[1])]
        if min(inside.size,outside.size)>=4 and abs(float(np.median(inside))-float(np.median(outside)))<8:return True
    return False


def on_wall(info,boxes):
    """落地口的下沿收到有贴图的地方；大半在路面以下、收完不够一人高的不是口。"""
    s=info['scale'];valid=info['valid'];out=[]
    for b in boxes:
        if b['kind']!='opening' or b.get('measured'):
            out.append(b);continue
        if b.get('default')=='待认' and plain(info,b):continue
        l,r=[round(v*s) for v in b['x']];u,v=[max(0,round(t*s)) for t in b['z']]
        rows=valid[u:v,l:r].mean(1)>.7 if v>u and r>l else np.zeros(0,bool)
        if not len(rows) or rows.mean()>.9:
            out.append(b);continue
        start=int(np.argmax(rows)) if rows.any() else len(rows)
        if rows.mean()<.6 or (len(rows)-start)/s<1.9:continue
        out.append(dict(b,z=[round((u+start)/s,3),b['z'][1]]))
    return out


def street(side,info,boxes):
    """店铺上亮窗下的明暗广告可打断玻璃。仅在落地开口接商业房间时启用。"""
    s=info['scale']
    z=info['street']
    l,r=round((z+.45)*s),round((z+2.3)*s)
    g=info['g'][l:r]
    if len(g)<s or g.shape[1]<s:return boxes
    doors=[b for b in boxes if b['kind']=='opening']
    fronts=[b for b in doors if b.get('default')=='待认' and _width(b)>2 and np.ptp(b['z'])>=2.05]
    for b in fronts:
        x,X=[round(t*s) for t in b['x']]
        patch=g[:,x:X]
        if patch.shape[1]<s:continue
        # 半截在路面以下时，贴图边缘本身就是一道横纹，不能当卷闸。
        if info['valid'][l:r,x:X].mean()<.9:continue
        dx=abs(np.diff(patch,axis=1)).mean(0)
        dy=abs(np.diff(patch,axis=0)).mean(0)
        if (np.median(dy)>6 and np.median(dy)>1.9*np.median(dx)
                and ((dx<5)&(dy[:-1]>6)).mean()>.43):
            b.update(default='loading',reason='密横纹落地，疑似卷闸，核用途')
        elif patch.std()>20 and dx.mean()>5:
            b.update(shop=True,reason='落地开口，接店铺或大堂时推断玻璃和门')
    # 沿街连续多个门洞中，带亮框、展柜的深色玻璃很容易被错当成车道。
    for b in doors:
        if len(doors)<3 or b.get('default')!='open' or not 3<_width(b)<10:continue
        x,X=[round(t*s) for t in b['x']]
        patch=g[:,x:X]
        if patch.shape[1]<s:continue
        if patch.mean()>53 and np.median(abs(np.diff(patch,axis=1)).mean(0))>9:
            b.update(shop=True,reason='沿街有密集分格或展柜，接店铺时推断玻璃和门，核车道')
    if len(fronts)<2:return boxes
    for b in boxes.copy():
        if b['kind']!='band' or not 3<b['z'][0]-z<5 or not 4<_width(b)<14:continue
        if any(overlap(t['x'],b['x'])>.7 and t['z'][0]<z+1 for t in boxes):continue
        x,X=[round(t*s) for t in b['x']]
        patch=g[:,x:X]
        if patch.shape[1]<3*s or patch.std()<35:continue
        strong=(patch.std(0)>38)&(np.abs(np.diff(patch,axis=0)).mean(0)>7)
        if strong.sum()<2*s:continue
        spans=smooth_runs(strong,.9*s)
        if not spans:continue
        i,j=max(spans,key=lambda v:v[1]-v[0])
        if j-i<1.75*s:continue
        left=max(x,x+i-round(1.8*s))
        right=min(X,x+j+round(.3*s))
        height=median(t['z'][1] for t in fronts)
        boxes.append(dict(_box(side,'opening',left/s,right/s,z,height,.48),default='待认',shop=True,
                          reason='上亮窗下有店招或反光，接店铺时推断玻璃和门'))
    return boxes


def missing_level(side,info,boxes):
    """同列同宽窗隔一排中断，核同层旁窗和弱反差，避开退台与实墙。"""
    columns=defaultdict(list)
    for p in boxes:
        if p['kind'] not in ('band','window') or p.get('inferred') or p.get('offset'):continue
        if p['z'][0]<info['lintel'] or np.ptp(p['z'])<.8:continue
        columns[tuple(round(t*2) for t in p['x'])].append(p)
    s=info['scale']
    panes=[p for col in columns.values() for p in col]
    for col in columns.values():
        if len(col)<5:continue
        col.sort(key=lambda b:b['z'])
        z=np.array([center(b['z']) for b in col])
        delta=np.diff(z)
        step=np.median(delta)
        if not 2.6<step<5.5 or (abs(delta-step)<.19).mean()<.65:continue
        for i in np.flatnonzero(abs(delta-2*step)<.24):
            low,high=col[i:i+2]
            if abs(np.ptp(low['z'])-np.ptp(high['z']))>.25:continue
            x,X=low['x']
            a,t=(np.array(low['z'])+np.array(high['z']))/2
            if any(overlap((a,t),p['z']) and overlap((x,X),p['x']) for p in boxes):continue
            if not any(abs(center(p['z'])-center((a,t)))<.2 for p in panes):continue
            u,v,l,r=[round(w*s) for w in (a,t,x,X)]
            pad=round(.18*step*s)
            img=info['g'][u-pad:v+pad,l:r]
            if not img.size or len(img)<v-u+2*pad or info['valid'][u:v,l:r].mean()<.92:continue
            contrast=.5*(img[:pad].mean()+img[-pad:].mean())-img[pad:-pad].mean()
            if contrast<3 or img.std()<6:continue
            boxes.append(dict(_box(side,low['kind'],x,X,a,t,.52),inferred=True,
                              reason='推断：同列隔层缺窗，旁列同层及本处反差支持'))
    return boxes


def shadow_grid(side,info,boxes,opposite):
    """阴影下的明暗较弱。对面为分列窗时，用本面上下边反差逐格验收。"""
    if any(p['kind'] in ('band','window') and p['z'][0]>info['lintel'] for p in boxes):return boxes
    s=info['scale']
    g=info['g']
    shade=[p for p in boxes if p['kind']=='curtain' and np.ptp(p['z'])>12]
    if sum(_width(p)*np.ptp(p['z']) for p in shade)<.52*g.size/(s*s):return boxes
    panes=[p for p in opposite if p['kind'] in ('window','band') and not p.get('inferred')
           and np.ptp(p['z'])>.85 and p['z'][0]>info['lintel'] and _width(p)<14]
    if len(panes)<12 or len({round(center(b['x'])) for b in panes})<3:return boxes
    margin=max(1,round(.65*s))
    tests=defaultdict(list)
    for b in panes:
        u,t=[round(v*s) for v in b['z']]
        l,r=[round(v*s) for v in b['x']]
        if u<margin or t+margin>len(g) or r<=l:continue
        if not any(overlap(b['z'],q['z']) and overlap(b['x'],q['x']) for q in shade):continue
        if info['valid'][u:t,l:r].mean()<.85:continue
        diff=.5*(g[u-margin:u,l:r].mean()+g[t:t+margin,l:r].mean())-g[u:t,l:r].mean()
        tests[round(center(b['x']))].append((b,diff))
    scores=[v for col in tests.values() for b,v in col]
    if len(scores)<.7*len(panes) or np.median(scores)<6 or np.mean(np.array(scores)>3)<.6:return boxes
    result=[]
    for col in tests.values():
        if sum(v>3 for b,v in col)<.45*len(col):continue
        for b,v in col:
            if v<-8:continue
            window=_box(side,b['kind'],*b['x'],*b['z'],.59 if v>6 else .4)
            window.update(reason='推断：阴影中按对面同列窗复核上下沿',inferred=True)
            result.append(window)
    if len(result)<.62*len(panes):return boxes
    return [p for p in boxes if p not in shade]+result


def blocked(info):
    """有树影、暗部或网纹证据才补。与邻楼相贴的空白、平灰面保持实墙。"""
    start=round(info['scale']*info['lintel'])
    mask=info['valid'][start:]
    if not mask.size or mask.mean()<.24:return False
    rgb=info['rgb'][start:][mask].astype('f')
    r,g,b=rgb.T
    return screen(info) or ((g>r+9)&(g>b+7)).mean()>.15 or (g.mean()<61 and g.std()>8)


def borrow(side,info,raw):
    """缺整面时借同楼相邻面的层位和窗高。"""
    levels=defaultdict(list)
    for face,boxes in raw.items():
        if face==side:continue
        for p in boxes:
            if p['kind'] in ('window','band') and not p.get('inferred') and p['z'][0]>info['lintel']:
                levels[round(center(p['z'])*2)].append(p)
    rows=[]
    for items in sorted(levels.values(),key=len,reverse=True):
        a,t=np.median([p['z'] for p in items],axis=0)
        if np.ptp((a,t))<.9 or any(abs(center((a,t))-center(pair))<2.45 for pair in rows):continue
        rows.append((a,t))
    return rows if len(rows)>=3 else []


def omit_roof(rows,roof):
    """退台以上距末排明显超过一层的弱横线，多为屋面设备或女儿墙。"""
    if not roof:return
    for row in rows:
        if row.get('kind')!='band':continue
        zs=sorted({center(p['z']) for p in row['boxes'] if p['z'][1]<=roof[0]})
        if len(zs)<4:continue
        d=np.median(np.diff(zs))
        if not 2.5<d<5.5 or np.median(abs(np.diff(zs)-d))>.2:continue
        for b in row['boxes']:
            if b['z'][0]>=roof[0] and b['confidence']<.7 and center(b['z'])>zs[-1]+1.3*d:
                b['_roof']=True


def regroup(pack,side,original,boxes):
    """保留原排号。新增排接在同面末尾，避免插入一组玻璃后旧 drop 删错对象。"""
    groups=defaultdict(list)
    for box in boxes:
        groups[box.pop('_origin',None)].append(box)
    reserved={row['id'] for row in original}
    result=[]
    for row in original:
        name=row['id']
        kept=groups.pop(name,[])
        if not kept:
            # 已撤回的误检不再默认投放。旧稿点名启用时仍能还原原测量。
            pack.setdefault('retired_rows',[]).append(dict(id=name,side=side,
                boxes=[dict(b,default='none') for b in row['boxes']]))
            continue
        rows=compact(side,kept)
        main=max(rows,key=lambda r:sum(_width(p)*np.ptp(p['z']) for p in r['boxes']))
        main['id']=name
        result.append(main)
        for r in rows:
            if r is not main:groups[None].extend(r['boxes'])
    for row in compact(side,groups[None]):
        prefix=side+('g' if row['kind']=='opening' else '')
        n=1
        while prefix+str(n) in reserved:n+=1
        row['id']=prefix+str(n)
        reserved.add(row['id'])
        result.append(row)
    return result


def refine(pack,infos,walls):
    pack.pop('retired_rows',None)
    raw={}
    for side,rows in walls.items():
        copies=[dict(r,boxes=[dict(b,_origin=r['id'],x=list(b['x']),z=list(b['z'])) for b in r['boxes']])
                for r in rows if r.get('default')!='none']
        omit_roof(copies,infos[side].get('roof'))
        raw[side]=[b for r in copies for b in r['boxes'] if not b.get('_roof')]
    mesh=sum(screen(info) for info in infos.values())>=2 and not any(
        sum(b['kind']=='band' for b in boxes)>=4 for boxes in raw.values())
    if mesh:pack['screened']=True
    empty=not any(p['kind'] in ('band','window','curtain') for boxes in raw.values() for p in boxes)
    for side,info in infos.items():
        if info['scale']<3 or not info['valid'].any():continue
        boxes=raw[side]
        blank=not any(b['kind'] in ('band','window','curtain') and b['z'][1]>info['lintel']+2 for b in boxes)
        visible=info['g'][info['valid']]
        if ((mesh or empty) and visible.std()>5) or (blank and blocked(info)):
            inferred=screened_rows(side,info,[] if mesh else borrow(side,info,raw))
            if inferred:
                boxes=[dict(p,z=[p['z'][0],min(p['z'][1],info['lintel'])]) for p in boxes
                       if p['z'][0]<info['lintel']-.5]+inferred
        else:
            opposite=dict(zip('NSWE','SNEW'))[side]
            boxes=shadow_grid(side,info,boxes,raw.get(opposite,[]))
            boxes=echo(side,info,boxes,[other for key,other in raw.items() if key!=side])
            boxes=bridge(side,info,boxes)
            boxes=core(side,info,boxes)
            boxes=missing_level(side,info,boxes)
            boxes=tinted(side,info,boxes)
            boxes=extend_glass(info,boxes)
            boxes=framed(side,info,boxes)
            boxes=ground_glass(info,boxes)
            boxes=on_wall(info,street(side,info,boxes))
        if boxes or raw[side]:walls[side]=regroup(pack,side,walls[side],boxes)
    return walls
