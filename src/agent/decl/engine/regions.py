"""Independent local measurements, with default-on inference when images are unclear."""
import numpy as np
from scipy import ndimage as nd
from scipy.signal import find_peaks
from holes import _box, _runs, _courses, _width
from regular import overlap, center


def domains(pack, side, info):
    """Visible planes, including changes which leave the section area unchanged."""
    from rows import faces
    s=info['scale']
    shape=info['valid'].shape
    labels=np.zeros(shape,np.int32)
    planes=[]
    for section in pack.get('outlines',[]):
        lo,hi=section['z']
        if hi-lo<.08:continue
        for l,r,(_,_,m,c) in faces({'outlines':[section]},side,(lo+hi)/2):
            if r-l<1.4 or abs(m)>1:continue
            x=(l+r)/2
            match=next((i for i,p in enumerate(planes) if abs(p[0]-m)<.065
                        and abs(p[0]*x+p[1]-m*x-c)<.42
                        and max(abs(p[2]-l),abs(p[3]-r))<.65),None)
            if match is None:
                match=len(planes)
                planes.append((m,c,l,r))
            a,b=max(0,round(lo*s)),min(shape[0],round(hi*s))
            u,v=max(0,round(l*s)),min(shape[1],round(r*s))
            labels[a:b,u:v]=match+1
    result=[]
    for i,sl in enumerate(nd.find_objects(labels),1):
        if sl is None:continue
        zs,xs=sl
        plane=planes[i-1]
        mask=labels[sl]==i
        # A plane returning above a terrace is a separate measurement domain.
        live=mask.any(1)
        for a,b in _runs(live):
            if (b-a)/s<1.6 or mask[a:b].sum()/s**2<7:continue
            columns=np.flatnonzero(mask[a:b].any(0))
            u,v=int(columns[0]),int(columns[-1])+1
            result.append(dict(plane=list(plane[:2]),x=[u+xs.start,v+xs.start],z=[int(a)+zs.start,int(b)+zs.start],
                               mask=mask[a:b,u:v],id=i))
    return result


def measure(side, info, domain):
    """Single rows are allowed, but both lintel and sill must be visible here."""
    s=info['scale']
    l,r=domain['x'];bottom,top=domain['z']
    pad=round(.65*s)
    a,b=max(0,bottom-pad),min(len(info['rgb']),top+pad)
    rgb=info['rgb'][a:b,l:r].astype('f')
    valid=info['valid'][a:b,l:r].copy()
    valid[bottom-a:top-a]&=domain['mask']
    if valid.mean()<.09:return []
    gray=nd.uniform_filter((rgb[:,:,0]+2*rgb[:,:,1]+rgb[:,:,2])/4,3)
    cool=rgb[:,:,2]-rgb[:,:,0]
    # Local colour contrast also finds glass lighter than a shaded wall.
    signal=gray-.45*cool
    k=max(1,round(.32*s))
    out=[]
    for u,v in _courses(signal,s):
        if u<k or v+k>len(signal):continue
        h=v-u
        if h<.8*s or h>3.5*s or not bottom<a+(u+v)/2<top:continue
        inside=signal[u+h//6:v-h//6].mean(0)
        lower=signal[u-k:u].mean(0)
        upper=signal[v:v+k].mean(0)
        diff=nd.uniform_filter1d((lower+upper)/2-inside,max(1,round(.12*s)))
        local=nd.maximum_filter1d(diff,max(1,round(2*s)))
        mask=(diff>np.maximum(12,.3*local))&(np.minimum(lower,upper)>inside+5)
        mask&=valid[u-k:v+k].mean(0)>.9
        mask=nd.binary_closing(mask,np.ones(max(1,round(.18*s))))
        for x,X in _runs(mask):
            w=X-x
            if w<max(1.05*s,.85*h) or valid[u:v,x:X].mean()<.94:continue
            q=diff[x:X].mean()
            colour=cool[u:v,x:X].mean()
            if colour < -22:continue
            if foliage(rgb[u:v,x:X]):continue
            outside=(cool[u-k:u,x:X].mean()+cool[v:v+k,x:X].mean())/2
            if outside>12 and colour-outside<8 and not domain.get('edge_wall'):continue
            pixels=gray[u:v,x:X]
            left=inside[max(0,x-k):x]
            right=inside[X:min(len(inside),X+k)]
            jamb=min(left.mean() if left.size else inside[x:X].mean(),
                     right.mean() if right.size else inside[x:X].mean())-inside[x:X].mean()
            long=w>3*h
            wall_edge=domain.get('edge_wall') and x<.25*s and len(inside)-X<.25*s
            if long:
                if q<23 or (colour<4 and q<39):continue
            elif q<26 or (jamb<9 and not wall_edge):continue
            if pixels.std()<4 or pixels.mean()>174:continue
            # Dense horizontal slats and uniformly dark overhangs are not glass.
            from rows import stripes
            if stripes(pixels,s):continue
            z,Z=(a+u)/s,(a+v)/s
            if z<info['street']+2.8:continue
            box=_box(side,'band' if long else 'window',(l+x)/s,(l+X)/s,z,Z,
                     min(.94,.7+q/450))
            box['wall_plane']=domain['plane']
            out.append(box)
    # Alternative peak widths can describe the same opening.
    kept=[]
    for box in sorted(out,key=lambda p:-p['confidence']*_width(p)*np.ptp(p['z'])):
        if any(overlap(box['x'],p['x'])*overlap(box['z'],p['z'])>
               .35*min(_width(box)*np.ptp(box['z']),_width(p)*np.ptp(p['z'])) for p in kept):continue
        kept.append(box)
    return kept


def foliage(rgb):
    """Green foliage with its own edges does not establish a window behind it."""
    if not rgb.size:return False
    r,g,b=np.moveaxis(rgb.astype('f'),-1,0)
    return ((g-r>10)&(g-b>10)).mean()>.4


def evidence(info, box):
    """Accept an existing local measurement only with its own two horizontal edges."""
    s=info['scale'];g=info['g']
    l,r,a,b=[round(v*s) for v in (*box['x'],*box['z'])]
    k=max(1,round(.3*s))
    if l<0 or r>g.shape[1] or a<k or b+k>len(g) or r<=l or b<=a:return False
    if info['valid'][a:b,l:r].mean()<.9:return False
    h=b-a
    mid=g[a+h//6:b-h//6,l:r].mean(0)
    low=g[a-k:a,l:r].mean(0)-mid
    high=g[b:b+k,l:r].mean(0)-mid
    return min(low.mean(),high.mean())>9 and ((low>5)&(high>5)).mean()>.58


def wide_support(info,box):
    """A blurred long window may have real borders beyond a coarse borrowed box."""
    if box['kind'] not in ('window','band') or _width(box)<3.5:return False
    s=info['scale']
    l,r=[round(v*s) for v in box['x']]
    a,b=[round(v*s) for v in box['z']]
    pad=round(1.2*s)
    lo,hi=max(0,a-pad),min(len(info['g']),b+pad)
    if r<=l or hi-lo<2*s or info['valid'][a:b,l:r].mean()<.85:return False
    line=nd.gaussian_filter1d(info['g'][lo:hi,l:r].mean(1),max(.6,.1*s))
    # Reflections can make an established glass band lighter than its wall.
    # Either polarity must still have a bounded, correctly located local peak.
    for sign in (-1,1):
        _,props=find_peaks(sign*line,prominence=12,width=(.6*s,3.5*s))
        for u,v in zip(props['left_ips']+lo,props['right_ips']+lo):
            if abs((u+v-a-b)/2)<.65*s and overlap((u,v),(a,b))>.55*(b-a):return True
    return False


def plain(info, box):
    """A light, nearly featureless patch is positive evidence against a copied window."""
    s=info['scale']
    l,r,a,b=[max(0,round(v*s)) for v in (*box['x'],*box['z'])]
    pixels=info['g'][a:b,l:r]
    if not pixels.size:return True
    return pixels.mean()>135 and pixels.std()<20


def infer(box):
    """Uncertainty changes provenance and confidence, never default inclusion."""
    return dict(box,inferred=True,reason='看不清，按层距补的',confidence=min(.48,box.get('confidence',.7)))


def contradiction(info,box):
    """Only a fully observed, uniform wall patch warrants deleting an old grid."""
    s=info['scale']
    l,r,a,b=[max(0,round(v*s)) for v in (*box['x'],*box['z'])]
    valid=info['valid'][a:b,l:r]
    rgb=info['rgb'][a:b,l:r]
    if not valid.size or valid.mean()<.98:return None
    g=rgb.mean(2)
    tint=float((rgb[:,:,2].astype('f')-rgb[:,:,0]).mean())
    if g.std()<2 and 55<g.mean()<240 and abs(tint)<16 and not foliage(rgb):return '可辨的均匀墙板，无窗边或窗内纹理'
    return None


def edge_strength(info,box):
    """Contrast at the four physical borders, with a small raster tolerance."""
    s=info['scale']
    g=info['g']
    l,r,a,b=[round(v*s) for v in (*box['x'],*box['z'])]
    margin=max(1,round(.16*s))
    h,w=b-a,r-l
    if min(h,w)<3 or min(l,a)<0 or r>g.shape[1] or b>len(g):return np.zeros(4)
    horizontal=g[a+h//6:b-h//6].mean(0)
    vertical=g[:,l+w//8:r-w//8].mean(1)
    def at(profile,i):
        points=np.arange(i-margin,i+margin+1)
        inner=max(1,round(.12*s))
        points=points.clip(inner,len(profile)-inner-1)
        return float(np.max(abs(profile[points+inner]-profile[points-inner])))
    return np.array([at(horizontal,l) if l>=margin else 0,
                     at(horizontal,r) if r+margin<len(g[0]) else 0,
                     at(vertical,a) if a>=margin else 0,
                     at(vertical,b) if b+margin<len(g) else 0])


def repair(info,old,new,companions=()):
    before=edge_strength(info,old)
    after=edge_strength(info,new)
    values=np.array([*old['x'],*old['z']])
    target=np.array([*new['x'],*new['z']])
    # Existing strong borders survive reflections and internal mullions. A copied
    # border on plain wall has no gradient and must yield to a measured border.
    change=(abs(target-values)>.24)&(before<np.maximum(12,.45*after))&(after>np.maximum(18,2*before+5))
    for i in (0,1):
        # Subpixel alignment and reflections can shift a jamb by a few raster
        # samples. Such small differences do not justify changing an old box.
        if abs(target[i]-values[i])<=.4:change[i]=False
        if abs(target[i]-values[i])>.24 and not any(
                p is not new and abs(p['x'][i]-new['x'][i])<.26
                and abs(center(p['z'])-center(new['z']))>1.5 for p in companions):change[i]=False
    # A single canopy/shadow edge cannot enlarge a window. A phase correction
    # needs both borders moving together; inward corrections may stand alone.
    if target[2]<values[2]-.24 and not (change[3] and target[3]<values[3]):change[2]=False
    if target[3]>values[3]+.24 and not (change[2] and target[2]>values[2]):change[3]=False
    values=np.where(change,target,values)
    if values[1]-values[0]<.6 or values[3]-values[2]<.65:return old
    return dict(old,x=values[:2].tolist(),z=values[2:].tolist())


def new_support(info,box,companions,edge_wall=False):
    scores=edge_strength(info,box)
    # A rectified wall can end at either jamb. Its geometric boundary supplies
    # that edge only; every border present in the image still needs contrast.
    boundary=[edge_wall and box['x'][0]<.25,
              edge_wall and info['g'].shape[1]/info['scale']-box['x'][1]<.25]
    required=[score for i,score in enumerate(scores) if i>=2 or not boundary[i]]
    if min(required)<18:return False
    if all(boundary):return True
    if _width(box)>=2.6:return True
    # Small isolated dark rectangles are often equipment or lettering. Repeated
    # local jambs may corroborate a narrow window; another wall may not.
    return any(p is not box and max(abs(a-b) for a,b in zip(p['x'],box['x']))<.3
               and abs(center(p['z'])-center(box['z']))>1.5 for p in companions)


def refine(pack, infos, walls):
    """Remeasure shorter wall domains; keep the established tall domain's coordinates."""
    from infill import regroup
    pack['candidate_deletions']=[]
    pack['candidate_repairs']=[]
    height=pack['bounds'][1][2]
    for side,info in infos.items():
        if info['scale']<3:continue
        s=info['scale']
        original=walls[side]
        boxes=[dict(b,x=list(b['x']),z=list(b['z']),_origin=r['id'])
               for r in original if r.get('default')!='none' for b in r['boxes']]
        # A borrowed grid is a search hint, never a substitute for visible edges.
        originals=[dict(b) for b in boxes]
        boxes=[b for b in boxes if not b.get('inferred') or b['kind']=='opening'
               or evidence(info,b) or wide_support(info,b) or min(edge_strength(info,b))>12]
        zones=domains(pack,side,info)
        if not zones:
            boxes=[infer(b) if b.get('inferred') else b for b in originals
                   if not b.get('inferred') or not contradiction(info,b)]
            walls[side]=regroup(pack,side,original,boxes)
            for row in walls[side]:
                if any(b.get('inferred') for b in row['boxes']):
                    row['id']=row['id'].rstrip('~')+'~'
                    row.update(inferred=True,why='看不清，按层距补的',confidence=.48)
            continue
        for box in boxes:
            match=max(zones,key=lambda p:overlap(box['x'],np.array(p['x'])/s)*overlap(box['z'],np.array(p['z'])/s))
            if overlap(box['x'],np.array(match['x'])/s)*overlap(box['z'],np.array(match['z'])/s)>.6*_width(box)*np.ptp(box['z']):
                box['wall_plane']=match['plane']
        # Only structural subdivisions activate the local pass. A flat facade retains
        # its existing measurements; tiny canopy/roof fragments do not activate it.
        main=max(zones,key=lambda p:(p['z'][1]-p['z'][0])*(p['x'][1]-p['x'][0]))
        local=[p for p in zones if p is not main and p['z'][1]/s<height-1.5
               and p['z'][0]/s<.7*height and (p['z'][1]-p['z'][0])/s>2.4]
        for zone in local:
            x=tuple(v/s for v in zone['x']);z=tuple(v/s for v in zone['z'])
            measured=measure(side,info,zone)
            tag=[zone['id'],*zone['z']]
            for p in measured:p['wall_domain']=tag
            keep=[]
            for box in boxes:
                if box['kind'] not in ('band','window') or not z[0]<center(box['z'])<z[1] \
                        or overlap(x,box['x'])<.5*_width(box):
                    keep.append(box);continue
                hits=[p for p in measured if overlap(p['z'],box['z'])>.28*min(np.ptp(p['z']),np.ptp(box['z']))
                      and overlap(p['x'],box['x'])>.3*min(_width(p),_width(box))]
                hits=[p for p in hits if .52*_width(box)<_width(p)<1.45*_width(box)]
                if hits:
                    best=max(hits,key=lambda p:overlap(p['x'],box['x'])*overlap(p['z'],box['z']))
                    fixed=repair(info,box,best,measured)
                    if fixed['x']!=box['x'] or fixed['z']!=box['z']:
                        pack['candidate_repairs'].append(dict(side=side,before=[*box['x'],*box['z']],
                            after=[*fixed['x'],*fixed['z']],plane=zone['plane']))
                    keep.append(dict(fixed,wall_plane=zone['plane'],wall_domain=tag))
                elif not plain(info,box) or max(edge_strength(info,box))>12:
                    keep.append(dict(box,wall_plane=zone['plane'],wall_domain=tag))
            for p in measured:
                if any(overlap(p['x'],q['x'])*overlap(p['z'],q['z'])>
                       .15*min(_width(p)*np.ptp(p['z']),_width(q)*np.ptp(q['z'])) for q in keep):continue
                if not new_support(info,p,measured):continue
                keep.append(p)
            boxes=keep
        coords=np.array([[*p['x'],*p['z']] for p in boxes],dtype=float).reshape(-1,4)
        areas=(coords[:,1]-coords[:,0])*(coords[:,3]-coords[:,2])
        for old in originals:
            x,X=old['x'];z,Z=old['z']
            covered=np.maximum(0,np.minimum(X,coords[:,1])-np.maximum(x,coords[:,0]))*np.maximum(
                0,np.minimum(Z,coords[:,3])-np.maximum(z,coords[:,2]))
            if np.any(covered>.28*np.minimum((X-x)*(Z-z),areas)):continue
            reason=contradiction(info,old)
            if reason:
                plane=next((p['plane'] for p in zones if overlap(old['x'],np.array(p['x'])/s)*
                    overlap(old['z'],np.array(p['z'])/s)>.6*(X-x)*(Z-z)),None)
                pack.setdefault('candidate_deletions',[]).append(dict(side=side,x=old['x'],z=old['z'],plane=plane,reason=reason))
            else:boxes.append(infer(old))
        walls[side]=regroup(pack,side,original,boxes)
        for row in walls[side]:
            if any(b.get('inferred') for b in row['boxes']):
                row['boxes']=[infer(b) if b.get('inferred') else b for b in row['boxes']]
                row['id']=row['id'].rstrip('~')+'~'
                row.update(inferred=True,why='看不清，按层距补的',confidence=min(.48,row.get('confidence',.7)))
    return walls
