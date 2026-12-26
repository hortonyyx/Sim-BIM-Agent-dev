"""贴图横梃的保守测量。所有高度均由正投影标尺换算，不调整层表。"""
from collections import defaultdict
import math
import numpy as np
from scipy import ndimage as nd
from PIL import Image

NAMES=dict(N='North',S='South',E='East',W='West')


def window_courses(records,levels):
    """单层普通窗排；完整链接限制抖动范围，不能沿相似链跨过真实变化。"""
    courses=[]
    for level in levels:
        z,h=level['z'],level['height']
        for side in NAMES:
            panes=[b for r in records if r['side']==side and 'wall' not in r
                   for b in r.get('boxes',[]) if b['kind'] in ('window','band')
                   and not b.get('exact') and not r.get('exact')
                   and z<=b['z'][0]<b['z'][1]<=z+h+.002]
            groups=[]
            for b in sorted(panes,key=lambda b:(b['z'],b['x'])):
                group=next((g for g in groups if all(
                    q['kind']==b['kind'] and max(abs(a-c) for a,c in zip(q['z'],b['z']))<=.340001
                    for q in g)),None)
                if group is None:groups.append([b])
                else:group.append(b)
            for group in groups:
                group.sort(key=lambda b:b['x'])
                # 重叠候选不是一排独立窗，不能据此改列宽或补窗。
                if any(a['x'][1]>b['x'][0]+.002 for a,b in zip(group,group[1:])):continue
                courses.append(dict(side=side,level=level,boxes=group))
    return courses


def edge_offsets(gray,bounds,side,box):
    """与独立 check.py 一样取四边最近的强梯度；无清晰边返回 None。"""
    gradients=None
    if isinstance(gray,tuple):gray,gradients=gray
    axis=int(side in 'EW');lo,hi=np.asarray(bounds,float)
    scale=(max(gray.shape)-88)/max((hi-lo)[axis],(hi-lo)[2])
    sign=1 if side in 'SE' else -1
    xs=sorted(gray.shape[1]/2+sign*scale*(v-(lo[axis]+hi[axis])/2) for v in box['x'])
    ys=sorted(gray.shape[0]/2-scale*(v-(lo[2]+hi[2])/2) for v in box['z'])
    if min(np.ptp(xs),np.ptp(ys))<8:return None
    errors=[]
    for direction,target,low,high in ((0,xs[0],*ys),(0,xs[1],*ys),(1,ys[0],*xs),(1,ys[1],*xs)):
        a=max(1,int(target-.8*scale));b=min(gray.shape[1-direction]-2,int(target+.8*scale))
        l=max(0,int(low+.2*(high-low)));h=min(gray.shape[direction],int(high-.2*(high-low)))
        if b<=a or h-l<5:return None
        if gradients is None:
            patch=gray[l:h,a:b+2] if direction==0 else gray[a:b+2,l:h]
            gradient=abs(np.diff(patch,axis=1-direction))
        else:gradient=gradients[direction][l:h,a:b+1] if direction==0 else gradients[direction][a:b+1,l:h]
        profile=np.median(gradient,axis=direction)
        candidates=np.flatnonzero(profile>=max(10,float(profile.max())*.35))
        if not len(candidates):return None
        errors.append(float(np.min(abs(a+candidates+.5-target))/scale))
    return errors


def measured_glass(gray,bounds,side,own,target):
    """实测框比上下层同列偏时，看两头让出和占进的条带：让出的是玻璃、占进的是墙，说明实测是对的。"""
    if gray is None or bounds is None:return False
    scale,at=camera(bounds,side,gray.shape[::-1]);x0,x1=target
    def strip(a,b,z):
        px=sorted((at(a,z[0])[0],at(b,z[1])[0]));py=sorted((at(a,z[0])[1],at(b,z[1])[1]))
        q=gray[max(0,int(py[0])):max(0,int(py[1])),max(0,int(px[0])):max(0,int(px[1]))]
        return float(np.median(q)) if q.size>=4 else None
    (a0,a1),z=own['x'],own['z'];h=.2*(z[1]-z[0]);mid=(z[0]+h,z[1]-h)
    glass=strip(max(a0,x0)+.1,min(a1,x1)-.1,mid);wall=[v for v in (strip(a0,a1,(z[1]+.15,z[1]+.4)),strip(a0,a1,(z[0]-.4,z[0]-.15))) if v is not None]
    if glass is None or not wall:return False
    wall=float(np.median(wall))
    if abs(glass-wall)<20:return False
    glassy=lambda v:abs(v-glass)<.5*abs(v-wall);walled=lambda v:abs(v-wall)<.5*abs(v-glass)
    gave,took=[],[]
    for old,new,left in ((a0,x0,True),(a1,x1,False)):
        if abs(old-new)<.17:continue
        v=strip(min(old,new),max(old,new),mid)
        if v is not None:(gave if (new>old)==left else took).append(v)
    return bool(gave and took) and all(map(glassy,gave)) and all(map(walled,took))


def repair_row_outliers(records,levels,gray=None,bounds=None):
    """七成同排加上下邻层同列佐证才纠正孤立反光量错的上下沿。"""
    all_boxes=[(r,b) for r in records if 'wall' not in r and not r.get('exact')
               for b in r.get('boxes',[]) if b['kind'] in ('window','band') and not b.get('exact')]
    bylevel={(side,l['id']):[q for r,q in all_boxes if r['side']==side and l['z']<=q['z'][0]<q['z'][1]<=l['z']+l['height']+.002]
             for side in NAMES for l in levels}
    changed=[]
    for side in NAMES:
        for l in levels:
            panes=bylevel[side,l['id']]
            if len(panes)<4:continue
            zs=np.array([b['z'] for b in panes]);target=np.median(zs,axis=0)
            widths=np.array([np.ptp(b['x']) for b in panes]);width=float(np.median(widths))
            if np.mean(np.max(abs(zs-target),axis=1)<=.17)>=.7:
                for b in panes:
                    if abs(np.ptp(b['x'])-width)<=.17:continue
                    near=[]
                    for other in levels:
                        if not .01<abs(other['z']-l['z'])<=8.1*l['height']:continue
                        choices=[q for q in bylevel[side,other['id']] if abs(np.ptp(q['x'])-width)<=.17 and max(abs(np.array(q['x'])-b['x']))<=.6]
                        if choices:near.append(min(choices,key=lambda q:max(abs(np.array(q['x'])-b['x'])))['x'])
                    if len(near)>=2 and np.max(abs(np.array(near)-np.median(near,0)))<=.17:
                        b.setdefault('measured_box',dict(x=list(b['x']),z=list(b['z'])))
                        b.update(x=np.median(near,0).round(3).tolist(),row_repaired=True)
                        changed.append(dict(side=side,level=l['id'],x=b['x']))
            if np.mean(np.max(abs(zs-target),axis=1)<=.17)<.7:continue
            for b in panes:
                if max(abs(np.array(b['z'])-target))<=.17:continue
                if np.ptp(b['z'])>1.6*np.ptp(target):continue
                neighbours=[]
                for other in levels:
                    if abs(other['z']+other['height']-l['z'])>.01 and abs(l['z']+l['height']-other['z'])>.01:continue
                    neighbours.append(any(max(abs(np.array(q['x'])-b['x']))<=.17 and
                        max(abs(np.array(q['z'])-other['z']-(target-l['z'])))<=.17
                        for q in bylevel[side,other['id']]))
                if len(neighbours)<2 or not all(neighbours):continue
                b.setdefault('measured_box',dict(x=list(b['x']),z=list(b['z'])))
                b.update(z=target.round(6).tolist(),row_repaired=True)
                changed.append(dict(side=side,level=l['id'],x=b['x']))
    # 列序完整、七成列位一致时，用两层以上的同列框纠正少数横向错位。
    courses=window_courses(records,levels)
    for row in courses:
        peers=[q for q in courses if q['side']==row['side'] and q is not row and len(q['boxes'])==len(row['boxes'])
               and abs(q['level']['height']-row['level']['height'])<.002]
        if len(peers)<2:continue
        own=np.array([b['x'] for b in row['boxes']]);votes=np.array([[b['x'] for b in q['boxes']] for q in peers])
        target=np.median(votes,0);matched=np.max(abs(own-target),1)<=.17
        if np.mean(matched)<.7:continue
        for i,b in enumerate(row['boxes']):
            if matched[i] or max(abs(own[i]-target[i]))>.6:continue
            if sum(max(abs(v[i]-target[i]))<=.17 for v in votes)<2:continue
            if measured_glass((gray or {}).get(row['side']),bounds,row['side'],b,target[i]):continue
            b.setdefault('measured_box',dict(x=list(b['x']),z=list(b['z'])))
            b.update(x=target[i].round(3).tolist(),row_repaired=True)
            changed.append(dict(side=row['side'],level=row['level']['id'],x=b['x']))
    return changed


def normalize_windows(records,levels,images=None,bounds=None):
    """两像素以内归中位数；仅整排中位偏差增加超过半像素时放弃。"""
    plain={s:np.asarray(im.convert('L'),dtype='f') for s,im in (images or {}).items()}
    repairs=repair_row_outliers(records,levels,plain,bounds)
    courses=window_courses(records,levels)
    groups=[]
    def vector(row):
        z=row['level']['z']
        return np.array([[*b['x'],b['z'][0]-z,b['z'][1]-z] for b in row['boxes']])
    for row in courses:
        v=vector(row)
        group=next((g for g in groups if all(
            q['side']==row['side'] and q['level']['id']!=row['level']['id']
            and q['level'].get('part')==row['level'].get('part')
            and abs(q['level']['height']-row['level']['height'])<=.002
            and [b['kind'] for b in q['boxes']]==[b['kind'] for b in row['boxes']]
            for q in g) and np.max(abs(np.array([vector(q) for q in [*g,row]])-
                np.median([vector(q) for q in [*g,row]],axis=0)))<=.170001),None)
        if group is None:groups.append([row])
        else:group.append(row)
    report=dict(rows=0,groups=[],rejected=0,repairs=repairs)
    gray={}
    for s,g in plain.items():
        gray[s]=(g,(abs(np.diff(g,axis=1)),abs(np.diff(g,axis=0))))
    # 以整排四边的中位数复核，允许个别边在贴图抖动范围内移动。
    measured={}
    def quality(values):
        es=list(values.values())
        return (float(np.median([v for e in es for v in e])),sum(max(e)>.15 for e in es)) if es else (0.,0)
    for group in groups:
        vectors=np.array([vector(r) for r in group])
        target=np.median(vectors,axis=0)
        # 每列坐标取中位数后，再收同排相近的窗宽；中心位置保持不变。
        widths=target[:,1]-target[:,0]
        clusters=[]
        for i in np.argsort(widths):
            match=next((g for g in clusters if max(abs(widths[i]-widths[j]) for j in g)<=.100001),None)
            if match is None:clusters.append([i])
            else:match.append(i)
        for cluster in clusters if len(group)==1 else []:
            width=float(np.median(widths[cluster]))
            for i in cluster:
                center=float(np.mean(target[i,:2]));target[i,:2]=[center-width/2,center+width/2]
        for col in (2,3):
            if np.ptp(target[:,col])<=.100001:target[:,col]=np.median(target[:,col])
        target=np.round(target,3)  # 内核绝对标高按毫米输出，层内半毫米会随层底舍入换边。
        if np.max(abs(vectors-target))<1e-7:continue
        proposals=[];before=[];after=[];valid=True
        proposed_errors=dict(measured)
        for row in group:
            for b,v in zip(row['boxes'],target):
                proposed=dict(b,x=[round(float(x),6) for x in v[:2]],
                              z=[round(float(x+row['level']['z']),6) for x in v[2:]])
                if max(abs(a-c) for a,c in zip([*b['x'],*b['z']],[*proposed['x'],*proposed['z']]))>.170501:
                    valid=False;break
                if row['side'] in gray and bounds:
                    old=edge_offsets(gray[row['side']],bounds,row['side'],b)
                    new=edge_offsets(gray[row['side']],bounds,row['side'],proposed)
                    if b.get('evidence',{}).get('partial'):
                        old=old[:3] if old else None
                        new=new[:3] if new else None
                    if old is not None and new is not None:
                        before.append(old);after.append(new);proposed_errors[id(b)]=new
                proposals.append((b,proposed))
        if before:
            valid &= np.median(np.concatenate(after))<=np.median(np.concatenate(before))+.040001
        if not valid:
            report.setdefault('refused',[]).append(dict(side=group[0]['side'],levels=[r['level']['id'] for r in group],before=quality({i:e for i,e in enumerate(before)}),after=quality({i:e for i,e in enumerate(after)})))
            report['rejected']+=len(group);continue
        measured=proposed_errors
        changed=0
        for row in group:
            if any(b['x']!=p['x'] or b['z']!=p['z'] for b,p in proposals if any(b is q for q in row['boxes'])):changed+=1
        for b,proposed in proposals:
            if b['x']==proposed['x'] and b['z']==proposed['z']:continue
            b.setdefault('measured_box',dict(x=list(b['x']),z=list(b['z'])))
            b.update(x=proposed['x'],z=proposed['z'],row_normalized=True)
        if changed:
            report['rows']+=changed
            report['groups'].append(dict(side=group[0]['side'],levels=[r['level']['id'] for r in group],
                                         columns=len(target),before=float(np.median(np.concatenate(before))) if before else None,
                                         after=float(np.median(np.concatenate(after))) if after else None))
    return report


def mesh_window_filter(pack,records):
    """按窗中部截面实心进深核候选；薄环不当塔楼，不外推缺失截面。"""
    import shapely as sh
    sections=[]
    for section in pack.get('outlines',[]):
        polys=[sh.Polygon(p['outer'],p.get('holes',[])) for p in section.get('polygons',[])]
        geometry=sh.union_all([p if p.is_valid else sh.make_valid(p) for p in polys])
        solids=[p for p in sh.get_parts(geometry) if p.geom_type=='Polygon' and not p.buffer(-.5).is_empty]
        sections.append((section['z'],geometry,solids))
    removed=[]
    for row in records:
        if row.get('exact') or 'wall' in row:continue
        had_boxes=bool(row.get('boxes'))
        keep=[]
        for box in row.get('boxes',[]):
            if box['kind'] not in ('window','band') or box.get('exact'):
                keep.append(box);continue
            z=sum(box['z'])/2
            section=next(((g,solids) for (lo,hi),g,solids in sections if lo<=z<hi),None)
            geometry,solids=section if section is not None else (None,[])
            if geometry is None:
                # 只有明确落在已知截面覆盖高度内的空档，才证明没有体量。
                known=bool(sections) and min(s[0][0] for s in sections)<=z<max(s[0][1] for s in sections)
                empty=known
            else:
                lengths=[]
                solid_host=False
                # 窄角窗不能因射线恰穿过转角尖端被删，连同两端半米邻域核实体。
                for x in (box['x'][0]-.5,box['x'][0]+.25*(box['x'][1]-box['x'][0]),sum(box['x'])/2,
                          box['x'][0]+.75*(box['x'][1]-box['x'][0]),box['x'][1]+.5):
                    line=sh.LineString([(-1e5,x),(1e5,x)]) if row['side'] in 'EW' else sh.LineString([(x,-1e5),(x,1e5)])
                    cut=geometry.intersection(line)
                    solid_host |= any(p.intersects(line) for p in solids)
                    lengths.append(max((p.length for p in sh.get_parts(cut)),default=0))
                    if solid_host or lengths[-1]>=1.:break
                empty=max(lengths)<1.-1e-6 and not solid_host
            if empty:removed.append(dict(box,source=row['id'],reason='截面无实心体量或仅有不足1米薄环'))
            else:keep.append(box)
        row['boxes']=keep
        if had_boxes and not keep:row['mesh_rejected']=True
    return removed


def measured_frames(records,levels,images,bounds):
    """同排只借高度和宽度范围；四条真实框边及冷色玻璃共同佐证，不套列宽。"""
    import holes
    added=[];repairs=[]
    for side,im in images.items():
        scale,pixel=camera(bounds,side,im.size)
        if scale<12:continue
        low,high=np.asarray(bounds,float);axis=int(side in 'EW')
        xs=np.arange(low[axis],high[axis],1/scale);zs=np.arange(low[2],high[2],1/scale)
        xx=np.rint([pixel(x,0)[0] for x in xs]).astype(int).clip(0,im.width-1)
        yy=np.rint([pixel(0,z)[1] for z in zs]).astype(int).clip(0,im.height-1)
        data=np.asarray(im.convert('RGB'))[yy[:,None],xx].astype('f')
        panes=[b for r in records if r['side']==side and 'wall' not in r for b in r.get('boxes',[])]
        for row in window_courses(records,levels):
            if row['side']!=side or len(row['boxes'])<3:continue
            z,Z=np.median([b['z'] for b in row['boxes']],axis=0)
            if not 1.4<=Z-z<=2.6:continue
            a,c=np.rint((np.array([z,Z])-low[2])*scale).astype(int)
            d=max(1,round(.12*scale));k=max(1,round(.08*scale))
            strip=data[a+d:c-d]
            if len(strip)<5:continue
            strength=np.pad(np.quantile(np.linalg.norm(strip[:,2*k:]-strip[:,:-2*k],axis=2)/np.sqrt(3),.35,axis=0),(k,k))
            jambs=peaks(strength,height=24,prominence=7,distance=max(1,round(.3*scale)))
            widths=np.array([np.ptp(b['x']) for b in row['boxes']]);proposals=[]
            for l in jambs:
                for r in jambs[(jambs>l+max(.65,float(widths.min())-.3)*scale)&(jambs<l+min(3.2,float(widths.max())+.3)*scale)]:
                    if min(abs(widths-(r-l)/scale))>.3 or l<d or r+d>=len(xs):continue
                    x,X=float(xs[l]),float(xs[r])
                    hits=[b for b in panes if min(X,b['x'][1])-max(x,b['x'][0])>.25*min(X-x,np.ptp(b['x'])) and min(Z,b['z'][1])-max(z,b['z'][0])>.5]
                    if hits and (len(hits)!=1 or not hits[0].get('row_added') or hits[0].get('exact')):continue
                    body=data[a+d:c-d,l+d:r-d]
                    if not body.size or np.mean((body[:,:,2]-body[:,:,0]>8)&(body[:,:,1]-body[:,:,0]>4))<.85:continue
                    # 反向的墙柱也有两条强竖线；玻璃内部还须有同排窗台、窗头。
                    profile=data[:,l+d:r-d].mean(1)
                    horizontal=np.pad(np.linalg.norm(profile[2*k:]-profile[:-2*k],axis=1)/np.sqrt(3),(k,k))
                    limits=[];scores=[]
                    for at in (z,Z):
                        near=np.flatnonzero(abs(zs-at)<=.35)
                        if not len(near):break
                        index=near[np.argmax(horizontal[near])];limits.append(float(zs[index]));scores.append(float(horizontal[index]))
                    if len(limits)!=2 or min(scores)<30:continue
                    proposals.append((min(strength[l],strength[r],*scores),x,X,limits,hits))
            for score,x,X,zs_frame,hits in sorted(proposals,key=lambda q:-q[0]):
                hit=hits[0] if hits else None
                if any(b is not hit and min(X,b['x'][1])-max(x,b['x'][0])>.25*min(X-x,np.ptp(b['x'])) and min(zs_frame[1],b['z'][1])-max(zs_frame[0],b['z'][0])>.5 for b in panes):continue
                if hit is not None:
                    if max(abs(u-v) for u,v in zip(hit['x'],(x,X)))<=.25:continue
                    shifts=[x-hit['x'][0],X-hit['x'][1]]
                    if shifts[0]*shifts[1]<=0 or abs((X-x)-np.ptp(hit['x']))>.3:continue
                    old=[round((v-low[axis])*scale) for v in hit['x']]
                    if min(strength[np.clip(old,0,len(strength)-1)])>=14:continue
                    before=dict(x=hit['x'],z=hit['z'])
                    hit.update(measured_box=before,x=[round(x,3),round(X,3)],z=[round(v,3) for v in zs_frame],frame_measured=True)
                    repairs.append(dict(side=side,before=before,after=dict(x=hit['x'],z=hit['z'])))
                else:
                    box=holes._box(side,'window',x,X,*zs_frame,.7)
                    box.update(row_added=True,frame_measured=True,inferred=True,reason='补排：同排四条实测框边及玻璃色差')
                    number=1
                    while any(r['id']==f'{side}f{number}' for r in records):number+=1
                    record=holes.rows([box])[0];record.update(id=f'{side}f{number}',boxes=[box],z=box['z'],extent=box['x'],why=box['reason'])
                    records.append(record);panes.append(box);added.append(box)
    return dict(added=added,frame_repairs=repairs)


def complete_windows(records,levels,images,bounds):
    """仅用本排窗框或邻层同列窗头补排；弱候选只进请看一眼。"""
    import holes
    framed=measured_frames(records,levels,images,bounds)
    report=dict(added=framed['added'],pending=[],frame_repairs=framed['frame_repairs'])
    courses=window_courses(records,levels)
    for side,im in images.items():
        scale,pixel=camera(bounds,side,im.size)
        if scale<12:continue
        rgb=np.asarray(im.convert('RGB'))
        # 用统一的米制采样，保留原图分辨率；数组自下而上、横坐标递增。
        axis=int(side in 'EW');low,high=np.asarray(bounds,float)
        xs=np.arange(low[axis],high[axis],1/scale)
        zs=np.arange(low[2],high[2],1/scale)
        xx=np.clip(np.rint([pixel(x,0)[0] for x in xs]).astype(int),0,im.width-1)
        yy=np.clip(np.rint([pixel(0,z)[1] for z in zs]).astype(int),0,im.height-1)
        data=rgb[yy[:,None],xx].astype('f')
        panes=[b for r in records if r['side']==side and 'wall' not in r for b in r.get('boxes',[])]
        own=[r for r in courses if r['side']==side and len(r['boxes'])>=3]
        candidates=[]
        gap_candidates=set()
        # 本排扫描真实竖框，不从列距枚举；反光/浅色不影响两侧框边的位置。
        for row in own:
            z,Z=np.median([b['z'] for b in row['boxes']],axis=0)
            if Z-z<1.4:continue  # 矮栏杆和横披不能用普通窗排扩展。
            a,c=np.rint((np.array([z,Z])-low[2])*scale).astype(int)
            pad=max(1,round(.1*scale));strip=data[max(0,a+pad):max(0,c-pad)]
            if strip.shape[0]<.6*scale:continue
            d=max(1,round(.08*scale))
            delta=np.linalg.norm(strip[:,2*d:]-strip[:,:-2*d],axis=2)/np.sqrt(3)
            strength=np.pad(np.quantile(delta,.35,axis=0),(d,d))
            indices=peaks(strength,height=14,prominence=7,distance=max(1,round(.3*scale)))
            widths=np.array([np.ptp(b['x']) for b in row['boxes']])
            for l in indices:
                for r in indices[(indices>l+max(.65,float(widths.min())-.25)*scale)&
                                 (indices<l+min(3.2,float(widths.max())+.25)*scale)]:
                    if min(abs(widths-(r-l)/scale))>.25:continue
                    width=float(widths[np.argmin(abs(widths-(r-l)/scale))])
                    center=(xs[l]+xs[r])/2
                    if any(min(center+width/2,b['x'][1])-max(center-width/2,b['x'][0])>
                           .25*min(width,b['x'][1]-b['x'][0]) for b in row['boxes']):continue
                    candidates.append((center-width/2,center+width/2,float(z),float(Z),False,False))
            centers=np.array([sum(b['x'])/2 for b in row['boxes']])
            gaps=np.diff(centers);regular=gaps[(gaps>1)&(gaps<5)]
            if len(regular):
                gap_pitch=float(np.median(regular))
                for i,gap in enumerate(gaps):
                    steps=round(gap/gap_pitch)
                    if steps not in (2,3) or abs(gap-steps*gap_pitch)>.35:continue
                    width=float(np.median(widths))
                    for k in range(1,steps):
                        center=centers[i]+gap*k/steps
                        candidate=(center-width/2,center+width/2,float(z),float(Z),False,True)
                        candidates.insert(0,candidate)
                        gap_candidates.add(tuple(round(v,2) for v in candidate[:4]))
            if len(regular)>=3:
                pitch=float(np.median(regular))
                if np.mean(abs(regular-pitch)<.2)>=.7:
                    width=float(np.median(widths))
                    # 只补左右都有实量窗的封闭缺口，至多缺两列。
                    for i,gap in enumerate(gaps):
                        steps=round(gap/pitch)
                        if steps not in (2,3) or abs(gap-steps*pitch)>.35:continue
                        for k in range(1,steps):
                            center=centers[i]+gap*k/steps
                            candidate=(center-width/2,center+width/2,float(z),float(Z),False,True)
                            candidates.insert(0,candidate)
                            gap_candidates.add(tuple(round(v,2) for v in candidate[:4]))
                    for center in np.arange(centers[0]-math.ceil((centers[0]-xs[0])/pitch)*pitch,xs[-1],pitch):
                        candidates.append((center-width/2,center+width/2,float(z),float(Z),False,True))
        # 邻层完整排只向下检查一层，必须至少两层同列同高相互佐证。
        for row in own:
            peers=[r for r in own if r is not row and len(r['boxes'])==len(row['boxes']) and
                   abs(r['level']['height']-row['level']['height'])<.002 and
                   max(abs(a-c) for b,q in zip(row['boxes'],r['boxes']) for a,c in zip(b['x'],q['x']))<=.15]
            if not peers:continue
            previous=[l for l in levels if abs(l['z']+l['height']-row['level']['z'])<.01 and abs(l['height']-row['level']['height'])<.002]
            for level in previous:
                for b in row['boxes']:
                    candidates.append((*b['x'],*(v-row['level']['z']+level['z'] for v in b['z']),True,True))
        accepted=[];seen=set()
        for x,X,z,Z,partial,trusted in candidates:
            upper=[r for r in own if 0<r['level']['z']-(z+Z)/2<4.5]
            if not partial and upper:
                reference=max(upper,key=lambda r:len(r['boxes']))
                if x<reference['boxes'][0]['x'][0]-.25 or X>reference['boxes'][-1]['x'][1]+.25:continue
            key=tuple(round(v,2) for v in (x,X,z,Z))
            if key in seen:continue
            seen.add(key)
            if any(min(X,b['x'][1])-max(x,b['x'][0])>.25*min(X-x,b['x'][1]-b['x'][0]) and
                   min(Z,b['z'][1])-max(z,b['z'][0])>.15 for b in panes+accepted):continue
            a,c=np.rint((np.array([z,Z])-low[2])*scale).astype(int)
            l,r=np.rint((np.array([x,X])-low[axis])*scale).astype(int)
            d=max(1,round(.12*scale))
            if a<d or c+d>=len(data) or l<d or r+d>=data.shape[1]:continue
            # 遮挡补全只看露出的上部，但还需两侧竖框、窗头、内外材质差。
            bottom=max(a+d,c-round(.4*scale)) if partial else a+d
            if c-d-bottom<max(3,.12*scale):continue
            body=data[bottom:c-d,l+d:r-d]
            if not body.size:continue
            left=data[bottom:c-d,l-d:l];right=data[bottom:c-d,r:r+d]
            edges=[float(np.median(np.linalg.norm(data[bottom:c-d,k:k+d].mean(1)-data[bottom:c-d,k-d:k].mean(1),axis=1))/np.sqrt(3)) for k in (l,r)]
            inner=np.median(body,(0,1));outer=np.median(np.concatenate((left,right),axis=1),(0,1))
            head=float(np.median(np.linalg.norm(data[c:c+d,l+d:r-d].mean(0)-data[c-d:c,l+d:r-d].mean(0),axis=1))/np.sqrt(3))
            foot=float(np.median(np.linalg.norm(data[a:a+d,l+d:r-d].mean(0)-data[a-d:a,l+d:r-d].mean(0),axis=1))/np.sqrt(3))
            valid=float(np.mean(np.max(abs(body-128),axis=2)>6))>.9
            vegetation=np.mean((body[:,:,1]>body[:,:,0]+8)&(body[:,:,1]>body[:,:,2]+8))>.18
            flanks=[np.median(t,(0,1)) for t in (left,right)]
            grain=min(float(np.median(abs(np.diff(body.mean(2),axis=i)))) for i in (0,1))
            supported=(valid and min(edges)>14 and head>12 and
                       np.linalg.norm(flanks[0]-flanks[1])<65 and
                       min(np.linalg.norm(inner-t) for t in flanks)>24 and
                       (partial or foot>10) and not vegetation and
                       (partial or (Z-z<=2.6 and float(np.median(body))>45)) and
                       not (float(np.median(body))>90 and grain>3))
            if trusted:
                supported |= (valid and not vegetation and np.linalg.norm(flanks[0]-flanks[1])<65 and
                              Z-z<=2.6 and
                              min(np.linalg.norm(inner-t) for t in flanks)>16 and
                              min(edges)>6 and (head>6 or foot>8))
            if key in gap_candidates:
                ring=np.concatenate((data[a-d:a,l-d:r+d].reshape(-1,3),data[c:c+d,l-d:r+d].reshape(-1,3),
                                     data[a:c,l-d:l].reshape(-1,3),data[a:c,r:r+d].reshape(-1,3)))
                color_difference=float(np.linalg.norm(body.mean((0,1))-ring.mean(0)))
                coverage=float(np.mean(np.linalg.norm(body.mean(1)-ring.mean(0),axis=1)>12))
                supported |= color_difference>18 and coverage>=.65 and Z-z<=2.6
            if partial:
                supported=valid and not vegetation and float(np.median(body))<130 and (head>8 or min(edges)>8)
            box=holes._box(side,'window',x,X,z,Z,.55)
            box.update(row_added=True,inferred=True,reason='补排：邻层同列窗头露出，按上层补全' if partial else '补排：同排双竖框、窗头窗台及墙面色差',
                       evidence=dict(vertical=edges,head=head,foot=foot,partial=partial,trusted=trusted,gap=key in gap_candidates))
            if supported:
                accepted.append(box);report['added'].append(box)
            elif valid and min(edges)>6 and head>6:
                report['pending'].append(dict(box,reason='请看一眼：补排证据不足，未自动开窗'))
        partials=[b for b in accepted if b['evidence']['partial']]
        if len(partials)<3:
            accepted=[b for b in accepted if not b['evidence']['partial']]
            report['added']=[b for b in report['added'] if b not in partials]
            report['pending'].extend(dict(b,reason='请看一眼：窗头同带不足三列') for b in partials)
        if accepted:
            # 独立编号不重编原底稿，已有 use/drop 继续指向原组。
            groups=[]
            for box in sorted(accepted,key=lambda b:(round(b['z'][0],1),b['x'][0])):
                last=groups[-1] if groups else None
                width=box['x'][1]-box['x'][0]
                if last and max(abs(u-v) for u,v in zip(last[-1]['z'],box['z']))<.06 and abs(last[-1]['x'][1]-last[-1]['x'][0]-width)<.12:
                    step=box['x'][0]-last[-1]['x'][0]
                    if len(last)<2 and step<3*width or len(last)>1 and abs(step-(last[-1]['x'][0]-last[-2]['x'][0]))<.12:
                        last.append(box);continue
                groups.append([box])
            n=0
            for group in groups:
                for row in holes.rows(group):
                    n+=1
                    while any(r['id']==f'{side}r{n}' for r in records):n+=1
                    boxes=row.get('boxes') or group
                    row.update(id=f'{side}r{n}',boxes=boxes,extent=[min(b['x'][0] for b in boxes),max(b['x'][1] for b in boxes)],
                               z=[min(b['z'][0] for b in boxes),max(b['z'][1] for b in boxes)],why=boxes[0]['reason'])
                    records.append(row)
    return report


def louver_hints(records,images,bounds):
    """横条只给用途提示，不改变窗、玻璃或主笔指定的百叶类型。"""
    from rows import stripes
    from bays import rank
    from scipy.signal import find_peaks
    hints=[];seen=set();gray={side:np.asarray(im.convert('L')).astype('f') for side,im in images.items()}
    for row in records:
        side=row['side']
        if side not in images or 'wall' in row:continue
        im=images[side];scale,pixel=camera(bounds,side,im.size)
        if scale<12:continue
        for box in row.get('boxes',[]):
            if box['kind'] not in ('window','band'):continue
            x,X=box['x'];z,Z=box['z'];dx=.1*(X-x);dz=.08*(Z-z)
            a,b=pixel(x+dx,Z-dz);c,d=pixel(X-dx,z+dz)
            crop=gray[side][max(0,round(b)):max(0,round(d)),max(0,round(min(a,c))):max(0,round(max(a,c)))]
            if min(crop.shape,default=0)<4:continue
            peaks_at=find_peaks(crop.mean(1),prominence=5,distance=max(1,.08*scale))[0]
            dense=len(peaks_at)>=4 and np.median(np.diff(peaks_at))<.5*scale
            # 花格、百叶是暗底密纹；贴膜和窗帘是亮底。
            if np.median(crop)>120 or not (stripes(crop,scale) or dense):continue
            key=(side,tuple(box['x']),tuple(box['z']))
            if key in seen:continue
            seen.add(key)
            order=rank(row,box)
            hint=dict(side=side,row=row['id'],order=order,x=box['x'],z=box['z'],reason='密集横条纹理，疑似百叶，请主笔核对（也可能是格栅或帘）')
            box['texture_hint']=hint['reason'];row.setdefault('texture_hints',[])
            if hint not in row['texture_hints']:row['texture_hints'].append(hint)
            hints.append(hint)
    return hints


def window_rows(root,pack,records,levels=None,images=None):
    """备料和旧底稿重落共用同一入口，不改编号或主笔的手写坐标。"""
    from time import perf_counter
    started=perf_counter()
    if not pack.get('bounds'):return dict(rows=0,added=[],pending=[])
    if levels is None:
        marks=pack.get('level_hints',{}).get('z',[])
        levels=[dict(id=f'Z{z:g}',z=z,height=Z-z) for z,Z in zip(marks,marks[1:])]
    if not levels:return dict(rows=0,added=[],pending=[])
    images={s[0]:im for s,im in (images or {}).items()}
    for side,name in NAMES.items():
        path=root/(name+'.webp')
        if side not in images and path.is_file():
            with Image.open(path) as im:images[side]=im.convert('RGB')
    # 没有贴图就不声称通过偏差复核，也不自动改变旧底稿。
    if not images:return dict(rows=0,added=[],pending=[],reason='没有贴图，未规整')
    decoded=perf_counter()
    removed=mesh_window_filter(pack,records)
    filtered=perf_counter()
    original_count=len(records)
    from concurrent.futures import ThreadPoolExecutor
    def work(side):
        local=[r for r in records if r['side']==side]
        count=len(local)
        report=complete_windows(local,levels,{side:images[side]},pack['bounds'])
        report.update(normalize_windows(local,levels,{side:images[side]},pack['bounds']))
        return local[count:],report
    report=dict(rows=0,rejected=0,groups=[],added=[],pending=[],refused=[],repairs=[],frame_repairs=[],removed=removed)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for added,result in pool.map(work,images):
            records.extend(added)
            for k,v in result.items():
                if isinstance(v,list):report[k].extend(v)
                else:report[k]+=v
    measured=perf_counter()
    report['removed'].extend(mesh_window_filter(pack,records[original_count:]))
    gone={id(b) for r in records for b in r.get('boxes',[])}
    report['added']=[b for b in report['added'] if id(b) in gone]
    ended=perf_counter()
    report['texture_hints']=louver_hints(records,images,pack['bounds'])
    report['seconds']=dict(images=decoded-started,mesh=filtered-decoded+ended-measured,windows=measured-filtered,total=ended-started)
    return report


def bound_window_rows(b,root):
    """显式裁切、复用之后按实际生效的自动窗排复核一次，exact 和编辑优先。"""
    records=[];links=[]
    levels={l['id']:l for l in b.levels}
    for side,rows in b.rows.items():
        boxes=[]
        for r in rows:
            if r['kind']!='window' or not r.get('auto') or r.get('exact') or r.get('edited') or r.get('surface') or len(r['selected'])!=1:continue
            l=levels[next(iter(r['selected']))]
            box=dict(side=side,kind='window',x=[r['from'],r['to']],z=[l['z']+v for v in r['window']],confidence=r['confidence'])
            boxes.append(box);links.append((box,r,l))
        records.append(dict(side=side,id=side,boxes=boxes))
    images={}
    for side,name in NAMES.items():
        path=root/(name+'.webp')
        if path.exists():
            with Image.open(path) as im:images[side]=im.convert('RGB')
    report=normalize_windows(records,b.levels,images,b.pack.get('bounds'))
    for box,r,l in links:
        r.update({'from':box['x'][0],'to':box['x'][1]},width=box['x'][1]-box['x'][0],pitch=box['x'][1]-box['x'][0],window=[round(v-l['z'],3) for v in box['z']])
    b.stats['bound_window_rows']=report


def peaks(y,*,height=-np.inf,distance=1,prominence=0):
    """短一维序列的峰与平台中点，避免首次备料加载整个 signal 包。"""
    edges=np.flatnonzero(np.r_[True,y[1:]!=y[:-1],True])
    left,right=edges[:-1],edges[1:]-1
    valid=(left>0)&(right<len(y)-1)
    left,right=left[valid],right[valid]
    indices=((left+right)//2)[(y[left]>y[left-1])&(y[right]>y[right+1])&(y[left]>=height)]
    if distance>1:
        keep=np.ones(len(indices),bool)
        for n in np.argsort(y[indices])[::-1]:
            if keep[n]:keep[(abs(indices-indices[n])<distance)&(indices!=indices[n])]=False
        indices=indices[keep]
    if prominence:
        selected=[]
        for i in indices:
            higher=np.flatnonzero(y[:i]>y[i]);a=higher[-1]+1 if len(higher) else 0
            higher=np.flatnonzero(y[i+1:]>y[i]);c=i+1+higher[0] if len(higher) else len(y)
            if y[i]-max(np.min(y[a:i+1]),np.min(y[i:c]))>=prominence:selected.append(i)
        indices=np.asarray(selected,dtype=int)
    return indices


def across_floors(box,levels):
    if box['kind'] not in ('window','band'):return False
    heights=[l['height'] for l in levels if min(box['z'][1],l['z']+l['height'])>max(box['z'][0],l['z'])]
    return len(heights)>=2 and box['z'][1]-box['z'][0]>1.6*float(np.median(heights))


def camera(bounds,side,size):
    lo,hi=np.asarray(bounds,float)
    axis=int(side in 'EW')
    scale=(max(size)-88)/max((hi-lo)[axis],(hi-lo)[2])
    center=(lo+hi)/2
    sign=1 if side in 'SE' else -1
    return scale,lambda x,z:(size[0]/2+sign*scale*(x-center[axis]),size[1]/2-scale*(z-center[2])-.5)


def period(signal,scale):
    """先在整片横线中找周期；不以声明层高定位相关峰。"""
    signal=np.asarray(signal,float)
    if len(signal)<20 or np.std(signal)<.35:return None
    signal=signal-signal.mean()
    length=1<<(2*len(signal)-1).bit_length()
    spectrum=np.fft.rfft(signal,n=length)
    ac=np.fft.irfft(spectrum*spectrum.conj(),n=length)[:len(signal)]
    energy=np.r_[0,np.cumsum(signal**2)]
    lag=np.arange(len(signal))
    den=np.sqrt(energy[len(signal)-lag]*(energy[-1]-energy[lag]))
    ac=np.divide(ac,den,out=np.zeros_like(ac),where=den>1e-6)
    low=max(2,round(.65*scale));high=min(round(12*scale),len(signal)//3)
    maxima=peaks(ac[low:high],prominence=.12)+low
    maxima=[i for i in maxima if ac[i]>=.48]
    if not maxima:return None
    best=max(ac[i] for i in maxima)
    # 取相似度接近最高峰的最短周期，避免采用二倍、三倍周期。
    i=next(i for i in maxima if ac[i]>=max(.48,.87*best))
    shift=0
    if 0<i<len(ac)-1:
        den=ac[i-1]-2*ac[i]+ac[i+1]
        if abs(den)>1e-9:shift=.5*(ac[i-1]-ac[i+1])/den
    return round((i+shift)/scale,3)


def measure(image,bounds,side,x,levels,windows=()):
    """输入同一墙段、左右范围和各层(z,height,id)，返回玻璃层内上下沿及支持层。

    不足三层、周期不合、横线不成对或角色有冲突时仅返回诊断。windows
    是同面单层窗洞的实测绝对矩形；不使用主笔猜的上下沿。
    """
    out=dict(ok=False,glass_z=None,count=0,period=None,reason='不足三层')
    levels=sorted(levels,key=lambda l:l['z'])
    if len(levels)<3:return out
    h=float(np.median([l['height'] for l in levels]))
    if any(abs(l['height']-h)>.08 for l in levels):
        out['reason']='层高不一致';return out
    im=image if isinstance(image,Image.Image) else Image.open(image)
    scale,pixel=camera(bounds,side,im.size)
    if scale<8:
        out['reason']='贴图分辨率不足';return out
    a,c=sorted(pixel(v,0)[0] for v in (x[0]+min(.3,(x[1]-x[0])*.08),x[1]-min(.3,(x[1]-x[0])*.08)))
    top=max(0,int(pixel(0,levels[-1]['z']+h)[1]))
    bottom=min(im.height,int(pixel(0,levels[0]['z']-h*.5)[1])+1)
    a,c=max(0,int(a)),min(im.width,int(c))
    if c-a<8 or bottom-top<3*h*scale:
        out['reason']='墙段过窄或贴图不全';return out
    # 按列取中位，少数列的反光不会变成横梃。只采等距像素列，不缩放高度。
    gray=np.asarray(im.crop((a,top,c,bottom)).convert('L'),dtype='f')
    gray=gray[:,::max(1,math.ceil(gray.shape[1]/240))]
    sm=nd.gaussian_filter1d(gray,.7,axis=0)
    d=max(2,round(.12*scale))
    contrast=sm[d:-d]-(sm[2*d:]+sm[:-2*d])/2
    profile=np.pad(np.median(contrast,axis=1),(d,d))
    p=out['period']=period(profile,scale)
    if p is None:
        out['reason']='横线没有可靠周期';return out
    if abs(p-h)>max(.06,.02*h):
        out['reason']=f'横线周期 {p:.3f}m 与层高 {h:.3f}m 不符';return out
    step=min(.02,.5/scale)
    t=np.arange(-.5*h,.5*h,step)
    stack=np.array([np.interp(pixel(0,l['z'])[1]-t*scale-top,np.arange(len(profile)),profile) for l in levels])
    folded=np.median(stack,axis=0)
    light=np.median(sm,axis=1)
    references=[]
    for l in levels:
        for w in windows:
            lo,hi=w['z'][0]-l['z'],w['z'][1]-l['z']
            if -.3<=lo<hi<=h+.3 and .3<=h-(hi-lo)<=.6*h:
                references.append((l['id'],lo,hi))
    candidates=[]
    for sign in (1,-1):
        indices=peaks(sign*folded,height=.7,distance=max(1,round(.28/step)))
        for i in indices:
            candidates.append(i)
    # 有同层单窗时先匹配两条真实窗边，避免弱横梃旁的强反光/差分旁瓣。
    pairs=[]
    for n,i in enumerate(candidates):
        for j in candidates[n+1:]:
            if np.sign(folded[i])!=np.sign(folded[j]):continue
            a,c=sorted((t[i]%h,t[j]%h))
            for lo,hi in ((a,c),(c,a+h)):
                band=h-(hi-lo)
                if not .3<=band<=.6*h:continue
                votes={fid for fid,u,v in references if min(max(abs(u-lo-k*h),abs(v-hi-k*h)) for k in (-1,0,1))<=.14}
                if len(votes)>=3:pairs.append((len(votes),abs(folded[i])+abs(folded[j]),i,j))
    reference_pair=max(pairs,default=None)
    # 强横梃周围的弱旁瓣收掉，真正成对的横梃至少隔 .3m。
    chosen=[]
    for i in sorted(candidates,key=lambda i:-abs(folded[i])):
        if all(min(abs(t[i]-t[j]),h-abs(t[i]-t[j]))>=.3 for j in chosen):chosen.append(i)
    if reference_pair:chosen=list(reference_pair[2:])
    out['lines']=[round(float(t[i]),3) for i in sorted(chosen)]
    out['strengths']=[round(float(folded[i]),2) for i in sorted(chosen)]
    if len(chosen)!=2:
        out['reason']='不是两道可靠横梃';return out
    if min(abs(folded[i]) for i in chosen)<2:
        out['reason']='横梃对比度不足（疑似板缝或反光）';return out
    positions=[];supports=[]
    for i in chosen:
        sign=np.sign(folded[i]); offsets=[];support=[]
        for l,s in zip(levels,stack):
            u,v=max(0,i-round(.10/step)),min(len(t),i+round(.10/step)+1)
            j=u+int(np.argmax(sign*s[u:v]))
            if sign*s[j]>=max(.7,.18*abs(folded[i])):
                offsets.append(float(t[j]));support.append(l['id'])
        positions.append(float(np.median(offsets)) if offsets else float(t[i]))
        supports.append(set(support))
    support=supports[0]&supports[1]
    out.update(count=len(support),levels=[l['id'] for l in levels if l['id'] in support])
    a,c=sorted(v%h for v in positions)
    intervals=[(a,c),(c,a+h)]
    # 单窗洞是最高优先级：必须在同面、同几层同时对齐上下沿。
    votes=[set(),set()]
    for l in levels:
        for w in windows:
            lo,hi=w['z'][0]-l['z'],w['z'][1]-l['z']
            if not -.3<=lo<hi<=h+.3:continue
            for n,(u,v) in enumerate(intervals):
                if min(max(abs(lo-(u+k*h)),abs(hi-(v+k*h))) for k in (-1,0,1))<=.18:votes[n].add(l['id'])
    if max(map(len,votes))>=3:
        if all(len(v)>=3 for v in votes):
            out['reason']='单窗洞对横梃角色有冲突';return out
        glass=int(len(votes[1])>len(votes[0]));method='同面单窗洞上下沿吻合'
    else:
        # 稳定的暗、低变化带才可作外观佐证；不能只按某一层的反光判定。
        samples=[]
        for u,v in intervals:
            ts=np.linspace(u+.15,v-.15,7)
            samples.append(np.array([[np.interp(pixel(0,l['z']+q)[1]-top,np.arange(len(light)),light) for q in ts] for l in levels]))
        means=[np.median(s,axis=1) for s in samples]
        spread=[np.median(abs(s-np.median(s,axis=1)[:,None]),axis=1) for s in samples]
        opaque=None
        for n in (0,1):
            if np.mean((means[n]+12<means[1-n])&(spread[n]+2<spread[1-n]))>=.8:opaque=n
        if opaque is not None:glass=1-opaque;method='层间带明暗与反光差异'
        else:
            # 楼面可整体偏 .3m；仍以贴图位置为准，只用楼面判别跨板的那一段。
            cross=[any(u<=k*h<=v for k in (0,1)) for u,v in intervals]
            if cross.count(True)!=1:
                out['reason']='无法判别跨楼板的层间带';return out
            glass=1-cross.index(True);method='推断跨楼板段为层间板'
    lo,hi=intervals[glass]
    band=h-(hi-lo)
    if not .3<=band<=.6*h:
        out['reason']='层间板宽度不合理';return out
    # 输出一个层内连续的玻璃段，不把楼面强行吸到横梃上。
    if hi>h+.3 or lo<-.3:
        out['reason']='透光段跨层，角色不确定';return out
    # 折叠在楼面两侧找梃，支持层数须回到同一层的玻璃下沿和上沿核算。
    # 不能拿上一层上沿代替本层上沿，也不能把缺失层算进一致层。
    actual=[]
    column=np.pad(contrast,((d,d),(0,0)))
    for l in levels:
        edges=[];aligned=[]
        for q in (lo,hi):
            phase=(q+h/2)%h-h/2
            i=min(chosen,key=lambda i:abs(t[i]-phase))
            sign=np.sign(folded[i])
            offsets=q+np.arange(-.1,.101,step)
            values=np.interp(pixel(0,l['z'])[1]-offsets*scale-top,np.arange(len(profile)),profile)
            j=int(np.argmax(sign*values))
            if sign*values[j]<max(.7,.18*abs(folded[i])):break
            edge=float(offsets[j]);edges.append(edge)
            center=pixel(0,l['z']+edge)[1]-top
            ys=np.arange(max(0,round(center-.3*scale)),min(len(column),round(center+.3*scale)+1))
            response=sign*column[ys]
            best=response.argmax(axis=0)
            aligned.append((abs(ys[best]-center)<=.12*scale)&(response[best,np.arange(response.shape[1])]>=1))
        if len(edges)==2 and np.mean(aligned[0]&aligned[1])>=(.3 if reference_pair else .55):
            actual.append((l['id'],edges))
    # 统一层内数值只覆盖误差 .1m 内的层；层高有细小累计误差时不能外推。
    while actual:
        center=np.median([edges for _,edges in actual],axis=0)
        matched=[v for v in actual if np.max(abs(np.asarray(v[1])-center))<=.1]
        if len(matched)==len(actual):break
        actual=matched
    out.update(count=len(actual),levels=[fid for fid,_ in actual])
    if len(actual)<3 or not reference_pair and len(actual)<.8*len(levels):
        out['reason']='同层两道横梃的重复层不足';return out
    lo,hi=np.median([edges for _,edges in actual],axis=0)
    band=h-(hi-lo)
    if not .3<=band<=.6*h:
        out['reason']='逐层复核的层间板宽度不合理';return out
    out.update(ok=True,glass_z=[round(float(lo),3),round(float(hi),3)],spandrel=round(float(band),3),method=method,reason='按横梃量得')
    return out


class Survey:
    """一次备料或落地共享解码后的四面贴图及测量结果。"""
    def __init__(self,root,pack,levels,records):
        self.root,self.pack,self.levels=root,pack,levels
        self.images={};self.cache={};self.windows=defaultdict(list)
        for r in records:
            if 'wall' in r:continue
            for box in r.get('boxes',[]):
                if box['kind'] in ('window','band') and not box.get('inferred') and box.get('default')!='none':self.windows[r['side']].append(box)

    def get(self,side,x,levels):
        if not self.pack.get('bounds'):return dict(ok=False,reason='没有贴图标尺')
        key=(side,tuple(round(v,2) for v in x),tuple((l['id'],round(l['z'],3),round(l['height'],3)) for l in levels))
        if key not in self.cache:
            if side not in self.images:
                path=self.root/(NAMES[side]+'.webp')
                self.images[side]=Image.open(path) if path.exists() else None
            im=self.images[side]
            self.cache[key]=measure(im,self.pack['bounds'],side,x,levels,self.windows[side]) if im else dict(ok=False,reason='没有贴图')
        return self.cache[key]


def apply(b,root):
    """测量主笔与底稿中的幕墙；按几何和层高聚组，绝不改声明层高。"""
    import json
    records=json.loads((root/'rows.json').read_text('utf-8-sig')) if (root/'rows.json').exists() else []
    survey=Survey(root,b.pack,b.levels,records)
    for side,rows in b.rows.items():
        groups=defaultdict(list)
        for r in rows:
            if r['kind']!='curtain' or 'glass_z' in r and not r.get('auto'):continue
            for l in b.levels:
                if l['id'] in r['selected']:
                    x=[r.get('from',b.pack['bounds'][0][int(side in 'EW')] if b.pack.get('bounds') else 0),r.get('to',b.pack['bounds'][1][int(side in 'EW')] if b.pack.get('bounds') else 0)]
                    if r.get('wall'):
                        a,c=np.asarray(r['wall'],float);length=float(np.linalg.norm(c-a));axis=int(side in 'EW')
                        if length<.01 or abs(c[axis]-a[axis])<.98*length:continue
                        x=sorted(a[axis]+v/length*(c[axis]-a[axis]) for v in (r.get('from',0),r.get('to',length)))
                    groups[tuple(round(v,1) for v in x),round(l['height'],1),l.get('part')].append((r,l,x))
        for items in groups.values():
            levels=list({l['id']:l for _,l,_ in items}.values())
            result=survey.get(side,items[0][2],levels)
            for r,l,x in items:r.setdefault('_transoms',{})[l['id']]=result
            if result.get('ok'):
                for r,l,x in items:
                    if 'spandrel' in r and abs(r['spandrel']-result['spandrel'])>.3:
                        msg=f"{side} {r['key']} 主笔 spandrel {r['spandrel']:g}m，按横梃量得 {result['spandrel']:.2f}m（{result['count']} 层一致），请核对"
                        if msg not in b.review:b.review.append(msg)
    b.stats['transoms']=[dict(side=k[0],x=list(k[1]),**v) for k,v in survey.cache.items()]
    return survey


def draft(root,pack,records):
    """备料尚无声明层表，用候选标高测量并在立面表明示来源。"""
    zs=pack.get('level_hints',{}).get('z',[])
    levels=[dict(id=f'Z{z:g}',z=z,height=Z-z) for z,Z in zip(zs,zs[1:])]
    survey=Survey(root,pack,levels,records)
    groups=defaultdict(list)
    for r in records:
        if 'wall' in r:continue
        for box in r.get('boxes',[]):
            if box['kind']!='curtain' and not across_floors(box,levels):continue
            for l in levels:
                if min(box['z'][1],l['z']+l['height'])-max(box['z'][0],l['z'])>.7*l['height']:
                    groups[r['side'],tuple(round(v,1) for v in box['x']),round(l['height'],1)].append(l)
    lines=[]
    for (side,x,_),ls in groups.items():
        ls=sorted({l['id']:l for l in ls}.values(),key=lambda l:l['z'])
        if len(ls)<3:continue
        result=survey.get(side,x,ls)
        text=f'{side} {x[0]:g}–{x[1]:g} Z{ls[0]["z"]:g}–{ls[-1]["z"]+ls[-1]["height"]:g} 整片玻璃，'
        if result.get('ok'):
            lo,hi=result['glass_z'];text+=f'层内透光 {lo:.2f}–{hi:.2f}（{result["count"]} 层横梃一致；按候选楼面，{result["method"]}）'
        else:text+='横梃量不准：'+result['reason']+(f'，量到周期 {result["period"]:.3f}m' if result.get('period') else '')
        lines.append(text)
    return lines
