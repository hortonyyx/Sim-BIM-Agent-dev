"""Generate plan subdivision candidates in the pack's XY frame (metres)."""

from scipy import ndimage as ndi
import numpy as np
import shapely as sh
from shapely.ops import polygonize
from PIL import ImageDraw, ImageFont


def footprint(pack, c):
    if 'outline' not in c:
        return sh.box(*c['box'])
    section = next(o for o in pack["outlines"] if o["id"] == c["outline"])
    part = section["polygons"][c["part"]]
    return sh.Polygon(part["outer"], part.get("holes", [])).buffer(0)


def spans(a):
    # half-open runs in each row
    y, x = np.nonzero(np.diff(a, axis=1, prepend=False, append=False))
    return y[::2], x[::2], x[1::2]


def rails(mask, step, cross):
    # Heal short gaps before measuring support on the original ink.
    broad = ndi.maximum_filter1d(mask, 1+2*round(.038/cross), axis=0)
    candidates = []
    for src,gap,length,minimum in [(broad,.14,1.45,.82),(broad,.78,4.0,.29)]:
        size=1+2*round(gap/step/2)
        solid = ndi.minimum_filter1d(ndi.maximum_filter1d(src,size),size)
        rows, a, b = spans(solid)
        use = b-a >= length/step
        for y,x,r in zip(rows[use],a[use],b[use]):
            row=src[y,x:r]
            weight=row.mean()
            if weight<minimum:
                continue
            if gap>.5:
                if weight>.90:
                    continue
                # Require a long dash train, not an arbitrary row of text.
                _,starts,ends=spans(row[None,:])
                if len(starts)<4 or np.median(ends-starts)*step<.085:
                    continue
                period=np.diff(starts)
                if (np.std(period*step)>.55 and weight<.62) or (np.median(period)*step<.29 and weight<.52):
                    continue
                weight*=.6
            candidates.append((float((r-x)*weight**2),int(y),int(x),int(r)))
    # Combine parallel traces of a wall, using the longest trace as anchor.
    groups=[]
    for w,y,a,b in sorted(candidates,reverse=True):
        for g in groups:
            if abs(g[0]-y)*cross <= .26 and (max(a,g[1])-min(b,g[2]))*step <= 1.65:
                g[1]=min(g[1],a)
                g[2]=max(g[2],b)
                g[3]+=w*y
                g[4]+=w
                break
        else:
            groups.append([y,a,b,w*y,w])
    out=[]
    for _,a,b,total,n in groups:
        y=total/n
        # Drop thin, nearly sheet-wide grid axes with periodic small breaks.
        row=broad[round(y),a:b]
        if b-a>.75*mask.shape[1] and row.mean()>.8:
            _,l,r=spans(row[None,:])
            if ((r-l)*step>2).sum()>=4 and ((r-l)*step>2).mean()>.24:
                continue
        out.append((y,a,b))
    return out


def lines(c, im, d):
    box=d['bbox_px']
    rgb=np.asarray(im.crop(box).convert('RGB'))
    gray=rgb.max(axis=2)
    low,high=np.percentile(gray[::2,::2],[2,90])
    mask=gray < max(204,.39*low+.61*high)
    # Prefer high contrast for solid ink in a dark plan with pastels.
    if low<95 and (np.ptp(rgb[::3,::3],axis=2)>34).mean()>.18:
        mask=gray < 145
    mat=np.array(c['affine'])
    result=[]
    for i,ink in enumerate([mask.T,mask]):
        axis=int(mat[0,i]==0)
        sx=mat[1-axis,1-i]
        sy=mat[axis,i]
        for y,a,b in rails(ink,abs(sx),abs(sy)):
            mid=(box[i]+y)*sy+mat[axis,2]
            ends=sorted((box[1-i]+t)*sx+mat[1-axis,2] for t in (a,b-1))
            result.append([axis,mid,*ends])
    return np.array(result).reshape(-1,4),mask,gray


def divide(shell, strokes,mask,c,d):
    edges=[shell.boundary]
    for axis,mid,lo,hi in strokes:
        cross=strokes[strokes[:,0]!=axis]
        pos=cross[(cross[:,2]<mid+.48)&(cross[:,3]>mid-.48),1]
        ends=[]
        for side,t in [(-1,lo),(1,hi)]:
            dif=(pos-t)*side
            ahead=dif[(dif>-.15)&(dif<1.45)]
            gap=ahead.min()+.01 if len(ahead) else 1.25
            if hi-lo>6:
                far=(mid,t+side*3.05)[::1-2*int(axis)]
                end=(mid,t)[::1-2*int(axis)]
                if sh.LineString([end,far]).intersects(shell.boundary):
                    gap=3.05
            pt=(mid,t+side*gap)[::1-2*int(axis)]
            ends.append(pt)
        edges.append(sh.LineString(ends))
    faces=[g for g in polygonize(sh.union_all(edges)) if shell.contains(g.representative_point())]
    return consolidate(faces,mask,c,d)


def consolidate(faces,mask,c,d):
    # Join tiny cells through their longest shared edge. Update the contact graph
    # rather than re-intersecting the whole floor for each fragment.
    graph=[{} for _ in faces]
    i,j=sh.STRtree(faces).query(faces,predicate='intersects')
    a,b=i[i<j],j[i<j]
    f=np.array(faces)
    for x,y,length in zip(a,b,sh.length(sh.intersection(f[a],f[b]))):
        if length>1e-7:
            graph[x][y]=graph[y][x]=length
    def join(i,j):
        f[j]=f[i].union(f[j])
        f[i]=None
        for k,v in graph[i].items():
            del graph[k][i]
            if k!=j:
                graph[j][k]=graph[k][j]=graph[j].get(k,0)+v
        graph[i].clear()

    for i in sorted(range(len(f)),key=lambda i:f[i].area):
        g=f[i]
        if not graph[i] or (g.area>3.1 and g.area/g.length>.415):
            continue
        j=max(graph[i],key=graph[i].get)
        join(i,j)
    inv=np.linalg.inv(np.vstack([c['affine'],[0,0,1]]))
    inv[:2,2]-=d['bbox_px'][:2]
    ink=ndi.maximum_filter(mask,1+2*round(.115*np.sqrt(abs(np.linalg.det(inv)))))
    # Remove unsupported bridges between rooms before testing parking marks.
    for i,g in enumerate(f):
        if g is None:
            continue
        for j,v in list(graph[i].items()):
            if v<.85 or v>2.7:
                continue
            seg=g.intersection(f[j])
            if seg.geom_type!='LineString':
                continue
            n=round(v*14)
            pts=sh.get_coordinates(sh.line_interpolate_point(seg,np.linspace(.05,.95,n),normalized=True))
            px=np.rint(pts@inv[:2,:2].T+inv[:2,2]).astype(int)
            if ink[px[:,1].clip(0,ink.shape[0]-1),px[:,0].clip(0,ink.shape[1]-1)].mean()<.16:
                join(i,j)
                break
    # Parking bays have two oblique broken lines meeting at one end.
    stalls=set()
    ink=ndi.maximum_filter(mask,1+2*round(.17*np.sqrt(abs(np.linalg.det(inv)))))
    for i,g in enumerate(f):
        if g is None:
            continue
        x,y,u,v=g.bounds
        w,h=sorted((u-x,v-y))
        if not (1.9<w<4.1 and 4<h<13 and g.area>.8*w*h):
            continue
        pts=np.array([[x,y,1],[u,v,1]])@inv.T
        lo,hi=np.sort(pts[:,:2],axis=0)
        t=np.linspace(.12,.88,80)
        for direction in (t,1-t):
            a=(lo[0]+direction*(hi[0]-lo[0]))

            scores=[]
            for sign in (-1,1):
                xx=a if hi[0]-lo[0]>hi[1]-lo[1] else (lo[0]+hi[0])/2+sign*t*.43*(hi[0]-lo[0])
                yy=(lo[1]+hi[1])/2+sign*t*.43*(hi[1]-lo[1]) if hi[0]-lo[0]>hi[1]-lo[1] else lo[1]+direction*(hi[1]-lo[1])
                scores.append(ink[yy.astype(int).clip(0,ink.shape[0]-1),xx.astype(int).clip(0,ink.shape[1]-1)].mean())
            region=mask[max(0,int(lo[1])):int(hi[1]),max(0,int(lo[0])):int(hi[0])]
            if min(scores)>.60 and region.size and region.mean()<.14:
                stalls.add(i)
    if len(stalls)>=2:
        # Adjacent cells on the same sparse parking strip may have missing lines.
        seeds=[f[i].bounds for i in stalls]
        for i,g in enumerate(f):
            if g is None:
                continue
            x,y,u,v=g.bounds
            if max(u-x,v-y)>16 or min(u-x,v-y)>9:
                continue
            for a,b,r,t in seeds:
                if ((r-a>t-b and min(abs(x-a),abs(u-r))<.36 and abs(u-x-r+a)<3.6)
                    or (t-b>r-a and min(abs(y-b),abs(v-t))<.36 and abs(v-y-t+b)<3.6)):
                    stalls.add(i)
                    break
        for i,g in enumerate(f):
            if g is None or g.area>75:
                continue
            x,y,u,v=g.bounds
            a,b=np.sort(np.rint(np.array([[x,y],[u,v]])@inv[:2,:2].T+inv[:2,2]).astype(int),axis=0)
            crop=mask[max(a[1],0):b[1],max(a[0],0):b[0]]
            if crop.size and crop.mean()<.19 and max(u-x,v-y)>4 and g.area>.65*(u-x)*(v-y):
                stalls.add(i)
        while stalls:
            pairs=((f[j].area,i,j) for i in stalls for j in graph[i] if j not in stalls)
            area,i,j=max(pairs,default=(0,None,None))
            if area==0:
                break
            join(i,j)
            stalls.remove(i)
    return [p.simplify(0) for p in f if p is not None]


def virtual_edges(faces, inv, gray):
    """Report only shared, straight boundaries with a repeating gap pattern."""
    edges=[]
    a,b=sh.STRtree(faces).query(faces,predicate='touches')
    for i,j in zip(a[a<b],b[a<b]):
        common=sh.line_merge(faces[i].intersection(faces[j])).simplify(0)
        for line in sh.get_parts(common):
            for p,q in zip(line.coords,list(line.coords)[1:]):
                length=np.linalg.norm(np.subtract(p,q))
                if length<1.6:
                    continue
                pts=np.array([p,q])@inv[:2,:2].T+inv[:2,2]
                if abs(pts[1,0]-pts[0,0])<1e-5:
                    src=gray.T
                    pts=pts[:,::-1]
                else:
                    src=gray
                x,r=sorted(np.rint(pts[:,0]).astype(int))
                x,r=max(0,x),min(r,src.shape[1])
                width=round(.16*(r-x)/length)
                y=round(pts[0,1].item())
                stripe=src[max(y-width,0):y+width+1,x:r]
                if not stripe.size or r-x<12:
                    continue
                profile=stripe.min(axis=0).astype(float)
                # A solid line next to dashes is still a solid wall.
                low,high=np.percentile(profile,[20,94])
                if high<194 or high-low<48:
                    continue
                dark=profile<min(220,.35*low+.65*high)
                _,u,v=spans(dark[None,:])
                if len(u)<4 or not .26<dark.mean()<.93:
                    continue
                periods=np.diff(u)
                lag=np.median(periods)
                if not .18<lag*length/(r-x)<1.8:
                    continue
                if (abs(periods-lag)<=max(1.25,lag*.22)).mean()<.6:
                    continue
                edges.append(dict(between=[int(i+1),int(j+1)],xy=[p,q]))
    return edges


def guess(poly, inv, mask, gray):
    """Conservative symbol hints. Confidence is heuristic, not a probability."""
    x,y,u,v=poly.bounds
    if poly.area<.78*(u-x)*(v-y) or poly.area>65:
        return
    a,b=np.sort(np.rint(np.array([[x,y],[u,v]])@inv[:2,:2].T+inv[:2,2]).astype(int),axis=0)
    crop=mask[max(0,a[1]):b[1],max(0,a[0]):b[0]]
    tone=gray[max(0,a[1]):b[1],max(0,a[0]):b[0]]
    ppm=np.sqrt(abs(np.linalg.det(inv)))
    h,w=crop.shape
    if min(h,w)<12:
        return

    def hint(use,score,feature):
        return dict(use=use,confidence=score,evidence=feature)

    if max(w,h)<ppm*6.8 and min(w,h)>ppm*1.25:
        # X outline, allowing for a small inset from the wall centreline.
        ink=ndi.maximum_filter(crop,1+2*round(.09*ppm))
        t=np.linspace(.16,.84,60)
        diag=ink[(t*h).astype(int),(t*w).astype(int)]
        reverse=ink[(t*h).astype(int),((1-t)*w).astype(int)]
        if (min(diag.mean(),reverse.mean())>.66 and ink.mean()<.65
                and min(diag[:20].mean(),diag[-20:].mean(),reverse[:20].mean(),reverse[-20:].mean())>.4):
            # 浅色网纹或色块也能撞上两条对角线。要求对角墨线明显深于底色。
            dark=ndi.minimum_filter(tone,max(1,round(.07*min(h,w))))
            background=np.percentile(tone,75)
            if all(np.median(dark[(t*h).astype(int),(u*w).astype(int)])<background-42 for u in (t,1-t)):
                return hint('shaft',.85,'交叉斜线')
        if 1.75<min(w,h)/ppm and max(w,h)/ppm<3.9 and min(w,h)/max(w,h)>.68:
            inner=crop[round(.23*h):round(.77*h),round(.23*w):round(.77*w)]
            if inner.mean()<.025:
                sides=[s[round(.07*len(s)):round(.22*len(s))].mean(1).max()
                       for s in (crop,crop[::-1],crop.T,crop.T[::-1])]
                if min(sides)>.49:
                    return hint('shaft',.62,'内嵌轿厢框')
    if min(w,h)/ppm>1.8 and max(w,h)/ppm>2.6 and ppm>=11:
        # Reject light watermark bands when there is also dark ink.
        steps=crop & (tone<max(145,np.percentile(tone,5)+48))
        for img in (steps,steps.T):
            for part in np.array_split(img,2,axis=1):
                score=part.mean(1)
                _,l,r=spans((score>.61)[None,:])
                delta=np.diff((l+r)*.5)/ppm
                good=(delta>.19)&(delta<.39)
                if (good.size and len(l)>=len(score)*.3/(.31*ppm)
                        and np.any(ndi.uniform_filter1d(good.astype(float),5,mode='constant')>.99)
                        and np.median((r-l)/ppm)<.16):
                    return hint('stair',.8,'等距踏步')
    if ppm>=15 and poly.area>6 and max(h,w)>3*ppm:
        # Small enclosed white bowls in a regularly spaced row.
        cc,_=ndi.label(~crop)
        centers=[]
        for row,col in ndi.find_objects(cc):
            ht,wd=row.stop-row.start,col.stop-col.start
            if (row.start>0 and col.start>0 and row.stop<h and col.stop<w
                    and .16*ppm<min(ht,wd) and max(ht,wd)<.56*ppm and min(ht,wd)>.55*max(ht,wd)):
                centers.append([(col.start+col.stop)/2,(row.start+row.stop)/2])
        pts=np.asarray(centers)/ppm
        if len(pts)>=3:
            for along,across in ((0,1),(1,0)):
                for pt in pts:
                    seq=np.sort(pts[abs(pts[:,across]-pt[across])<.11,along])
                    gap=np.diff(seq)
                    if np.any((gap[1:]>.52)&(gap[1:]<1.2)&(abs(np.diff(gap))<.15)):
                        return hint('service.toilet',.61,'成排洁具轮廓')


def letters(n):
    return (letters(n//26-1) if n>=26 else '')+chr(97+n%26)


def survey(im,pack,d):
    import math
    c=d['candidates'][0]
    if not d.get('manual') and 'outline' in c and c['fit']<.4:return
    shell=footprint(pack,c)
    strokes,mask,gray=lines(c,im,d)
    # 持续明暗纹理不算围墙。色块图要求底色足够平坦。
    sample=np.asarray(im.crop(d['bbox_px']).convert('L').resize((480,480)),float)
    if (sample<185).mean()>.25 and (abs(np.diff(sample,axis=1))<1).mean()<.5:return
    faces=sorted(divide(shell,strokes,mask,c,d),key=lambda p:-p.area)
    if not faces or not all(p.is_valid for p in faces):return
    inv=np.linalg.inv(np.vstack([c['affine'],[0,0,1]]))
    inv[:2,2]-=d['bbox_px'][:2]
    virtual=virtual_edges(faces,inv,gray)
    ink=ndi.maximum_filter(mask,1+2*round(.18*np.sqrt(abs(np.linalg.det(inv)))))
    def px(xy):
        return np.asarray(xy)@inv[:2,:2].T+inv[:2,2]
    def paper(xy):
        return (px(xy)+d['bbox_px'][:2]).round(5).tolist()
    d['_fragments']=[paper(p.representative_point().coords[0]) for p in faces if .15<p.area<18]
    selected={}
    nums=chars=0
    for i,p in enumerate(faces,1):
        hint=guess(p,inv,mask,gray)
        x,y,X,Y=p.bounds
        short,long=sorted((X-x,Y-y))
        symbol=hint and hint['confidence']>=.8 and (
            (hint['use']=='stair' and long<10 and short<5.5) or
            (hint['use']=='shaft' and 1.45<short and long<3.8 and short>.54*long))
        if not symbol:
            if p.area<=10 or short<1.9 or p.area<.57*short*long or sum(sh.Polygon(ring).area for ring in p.interiors)>.04*p.area:continue
            # 核心筒碎线多。要求绝大部分边有墨线，并排除内部仍有多道长墙的粘连区。
            if p.length**2>40*p.area:continue
            pts=sh.get_coordinates(sh.line_interpolate_point(p.exterior,np.arange(0,p.length,.12)))
            u,v=np.rint(px(pts)).astype(int).T
            support=ink[v.clip(0,len(ink)-1),u.clip(0,ink.shape[1]-1)].mean()
            if support<.5:continue
            if short<3 and long>3.6 and long<6.5 and p.area<16 and p.area>.92*long*short:
                if any(t!=p and abs(t.area-p.area)<p.area*.15 and p.distance(t)<.18 for t in faces):continue
            inside=0
            for axis,m,a,b in strokes:
                if b-a<2.4:continue
                if not ((x+.38<m<X-.38) if axis==0 else (y+.38<m<Y-.38)):continue
                if sh.contains_xy(p,*((m,(a+b)/2)[::1-2*int(axis)])):inside+=min(b-a,long)
            if inside>max(7,.86*(long+short)):continue
            # 连排等宽且同向的狭小格通常是停车位，保留给整片停车区。
            if 1.9<short<3.3 and 3.9<long<6.6 and sum(
                    abs(t.bounds[2]-t.bounds[0]-X+x)<.4 and abs(t.bounds[3]-t.bounds[1]-Y+y)<.4
                    and p.distance(t)<.35 for t in faces)>=3:continue
            nums+=1
            label=str(nums)
        else:
            label=letters(chars)
            chars+=1
        selected[i]=dict(id=label,outer=paper(list(p.exterior.coords)[:-1]),
                         holes=[paper(list(t.coords)[:-1]) for t in p.interiors],
                         center=paper(sh.maximum_inscribed_circle(p,tolerance=.10).coords[0]),
                         area=round(p.area,2),hint=hint['use'] if symbol else '')
    d['blocks']=list(selected.values())
    d['virtual']=[dict(between=[selected[i]['id'] for i in e['between']],xy=paper(e['xy']))
                  for e in virtual if all(i in selected for i in e['between'])]


def numbers(raw):
    import re
    from syntax import InputError
    for token in raw if isinstance(raw,list) else [raw]:
        m=re.fullmatch(r'([1-9]\d*|[a-z]+)(?:-([1-9]\d*))?',str(token).strip())
        if not m or m[2] and (not m[1].isdigit() or int(m[2])<int(m[1])):
            raise InputError('blocks 填块号或递增范围')
        if m[2]:yield from map(str,range(int(m[1]),int(m[2])+1))
        else:yield m[1]


def expand(plan,field,group,drawings):
    from syntax import InputError
    if not any(isinstance(v,dict) and 'blocks' in v for v in group.values()):return group
    c=plan['c'] or plan.get('basis')
    if not c:raise InputError('用 blocks 先填 image 图号')
    d=next(t for t in drawings if t['file']==c['file'])
    affine=np.array(c['affine'])
    def coords(points):
        return (np.asarray(points)@affine[:,:2].T+affine[:,2]).round(5)
    index={t['id']:t for t in d.get('blocks',[])}
    labels=plan.setdefault('block_names',{})
    result={}
    for name,spec in group.items():
        if not isinstance(spec,dict) or 'blocks' not in spec:
            result[name]=spec
            continue
        if spec.keys()-{'role','blocks','merge','cars','part','levels'} or 'role' not in spec or type(spec.get('merge',False))!=bool:
            raise InputError(name+' 请写 role、blocks，可加 merge，井道可加 cars、levels、part')
        ids=list(numbers(spec['blocks']))
        if not ids:raise InputError(name+' 缺块号')
        cells={}
        for i,token in enumerate(ids,1):
            if token not in index:raise InputError(d['id']+' 没有块 '+token)
            if token in labels:raise InputError('块 '+token+' 已用于 '+labels[token])
            b=index[token]
            label=name if spec.get('merge') or len(ids)==1 else name+str(i)
            if label!=name and (label in group or label in result):raise InputError('自动房名重复 '+label)
            labels[token]=label
            cells.setdefault(label,[]).append(sh.Polygon(coords(b['outer']),[coords(h) for h in b['holes']]))
        for label,parts in cells.items():
            p=sh.union_all(parts).simplify(.012)
            groups=list(sh.get_parts(p))
            if len(groups)>1:
                # 按声明中的块号顺序命名，虚线仍按原块定位。
                groups.sort(key=lambda g:next(i for i,q in enumerate(parts) if g.covers(q.representative_point())))
                plan.setdefault('notices',[]).append(f'{label} 的块不共边，已分成 {len(groups)} 间')
            for j,g in enumerate(groups,1):
                key=label
                if len(groups)>1:
                    key=label+str(j)
                    while key in group or key in result:key+='_'
                    for token,q in zip(ids,parts):
                        if g.covers(q.representative_point()):labels[token]=key
                plan.setdefault('block_specs',{})[key]=spec
                result[key]=dict(spec,box=g) if field=='core' else [spec['role'],g]
    plan['virtual']=[(labels[a],labels[b],sh.LineString(coords(e['xy']))) for e in d.get('virtual',[])
                     for a,b in [e['between']] if a in labels and b in labels and labels[a]!=labels[b]]
    return result


def align(rooms,cores,outline):
    # 分块、手写尺寸和跨层共轴各自舍入，交接处不足一厘米的台阶会变成零长墙。
    import shapely as sh
    fixed=[sh.get_coordinates(outline)]+[sh.get_coordinates(q) for _,q in cores.values()]
    coords=np.vstack(fixed)
    def map_points(xy):
        for dim in range(2):
            xy[:,dim]=[axes[dim].get(v,v) for v in xy[:,dim]]
        return xy
    axes=[]
    for d in range(2):
        axis={}
        values=sorted({float(v) for _,p in rooms.values() if p is not None for v in sh.get_coordinates(p)[:,d]})
        last=None
        for v in values:
            near=coords[:,d]
            target=near[np.argmin(abs(near-v))]
            if abs(target-v)<.015:axis[v]=target
            elif last is not None and v-last<.015:axis[v]=axis[last]
            else:axis[v]=v
            last=v
        axes.append(axis)
    result={}
    for name,(role,q) in rooms.items():
        p=sh.transform(q,map_points).simplify(0) if q is not None else None
        result[name]=(role,p if p is not None and p.is_valid and not p.is_empty else q)
    return result


def clean_outline(g):
    # 只收拢外缘的近轴偏差，保留内环，避免从原图反投后切出狭长余条。
    def clean(ring):
        xy=sh.get_coordinates(ring)[:-1]
        for i in range(len(xy)):
            for j in range(2):
                if abs(xy[i-1,j]-xy[i,j])<.09:
                    xy[i-1,j]=xy[i,j]=round((xy[i-1,j]+xy[i,j])/2,3)
        return xy
    result=[]
    for p in sh.get_parts(g):
        q=sh.Polygon(clean(p.exterior),p.interiors)
        result.append(q.simplify(.01) if q.is_valid and not q.is_empty else p)
    return sh.union_all(result)
