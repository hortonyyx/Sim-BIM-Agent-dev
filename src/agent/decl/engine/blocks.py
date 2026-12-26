"""Generate plan subdivision candidates in the pack's XY frame (metres)."""

import overlay
from scipy import ndimage as ndi
import numpy as np
import shapely as sh
from shapely.ops import polygonize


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
    broad = ndi.maximum_filter1d(mask, 1+2*round(.055/cross), axis=0)
    candidates = []
    for src,gap,length,minimum in [(broad,.18,1.55,.80),(broad,.85,3.2,.30)]:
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
                if len(starts)<4 or np.median(ends-starts)*step<.07:
                    continue
                period=np.diff(starts)
                if (np.std(period*step)>.55 and weight<.62) or (np.median(period)*step<.29 and weight<.52):
                    continue
                period0=np.median(period)
                if (abs(period-period0)<max(2,.25*period0)).mean()<.54 and weight<.75:continue
                weight*=.6
            candidates.append((float((r-x)*weight**2),int(y),int(x),int(r)))
    # Combine parallel traces of a wall, using the longest trace as anchor.
    groups=[]
    for w,y,a,b in sorted(candidates,reverse=True):
        for g in groups:
            if abs(g[0]-y)*cross <= .30 and (max(a,g[1])-min(b,g[2]))*step <= 2.02:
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
    # 多条踏步及印刷填充短线不能隔房。对齐同一墙束上被门和柱截断的段。
    aligned=[]
    for y,a,b in sorted(out,key=lambda z:z[0]):
        if (b-a)*step<3.6 and sum(abs(t-y)*cross<1.26 and min(b,r)-max(a,l)>.63*(b-a)
                                   for t,l,r in out)>=5:continue
        if aligned and abs(aligned[-1][0]-y)*cross<.17:
            y=aligned[-1][0]
            if (max(a,aligned[-1][1])-min(b,aligned[-1][2]))*step<=2.05:
                _,l,r=aligned.pop()
                a,b=min(a,l),max(b,r)
        aligned.append((y,a,b))
    return aligned



def complete_walls(tracks,ink,along,across):
    """补回被柱、门垛和浅色扫描条纹打断的长墙。检验原线覆盖和交点。"""
    wide=ndi.maximum_filter1d(ink,1+2*round(.12/across),axis=0)
    margin=max(1,round(.23/across))
    clear=~(np.roll(wide,margin,0)&np.roll(wide,-margin,0))
    # 只在两侧已有足够长的实线时越过空档。
    size=1+2*round(.25/along)
    runs=ndi.minimum_filter1d(ndi.maximum_filter1d(wide,size),size)
    size=1+2*round(.59/along)
    kept=ndi.maximum_filter1d(ndi.minimum_filter1d(runs,size),size)
    size=1+2*round(1.01/along)
    closed=ndi.minimum_filter1d(ndi.maximum_filter1d(kept,size,mode='constant'),size)
    ys,ls,rs=spans(closed)
    candidates=[]
    for i in np.flatnonzero((rs-ls)*along>7):
        y,l,r=map(int,(ys[i],ls[i],rs[i]))
        if y*across<.45 or (len(ink)-y)*across<.45:continue
        total=wide[y,l:r].mean()
        direct=ink[y,l:r].mean()
        if total<.61 or direct<.34 or clear[y,l:r].mean()<.58:continue
        if r-l>.73*ink.shape[1] and total<.74:continue
        candidates.append(((r-l)*total*direct,y,l,r))
    for _,y,l,r in sorted(candidates,reverse=True):
        hit=False
        for j,(m,a,b) in enumerate(tracks):
            if abs(m-y)*across>.32 or (min(r,b)-max(l,a))*along<1:continue
            if abs(m-y)*across<=.24 and (b-a)*along>2:
                tracks[j]=(m,min(a,l),max(b,r))
                hit=True
                break
        if not hit and not any(abs(m-y)*across<.32 and max(l,a)<min(r,b) for m,a,b in tracks):
            tracks.append((y,l,r))



def lines(c, im, d):
    box=d['bbox_px']
    rgb=np.asarray(im.crop(box).convert('RGB'))
    gray=rgb.max(axis=2)
    low,high=np.percentile(gray[::3,::3],[2,86])
    contrast=ndi.maximum_filter(gray,11)-gray
    mask=(gray<np.clip(.53*low+.47*high,155,215)) & (contrast>25)
    if mask.mean()<.026:mask=(gray<219)&(contrast>23)
    mat=np.array(c['affine'])
    step=np.sqrt(abs(np.linalg.det(mat[:,:2])))
    # 移除孤立字形、面积框。细虚线保留，限定墨迹本身须细长。
    if step>.047:mask=(gray<np.clip(.46*low+.54*high,166,217)) & (contrast>25)
    labels,_=ndi.label(mask,np.ones((3,3)))
    objects=ndi.find_objects(labels)
    keep=[False]
    for rows,cols in objects:
        a,b=sorted([rows.stop-rows.start,cols.stop-cols.start])
        keep.append((b*step>2.08 and not (.42<a*step<1.35 and 2.4*a<b<8*a and b*step<(5.5 if step>.047 else 3.95))) or a*step<.19 and b>=a*1.35)
    frame=np.asarray(keep)[labels]
    result=[]
    faint=(gray<223)&(contrast>21)
    thin=faint & ~ndi.minimum_filter(faint,max(3,round(.18/step)))
    for i,ink in enumerate([frame.T,frame]):
        axis=int(mat[0,i]==0)
        sx=mat[1-axis,1-i]
        sy=mat[axis,i]
        tracks=rails(ink,abs(sx),abs(sy))
        # 浅灰虚线常比隔墙淡。只接受长且周期稳定的等距断线。
        light=thin if i else thin.T
        width=1+2*round(.09/abs(sy))
        broad=ndi.maximum_filter1d(light,width,axis=0)
        gap=1+2*round(.33/abs(sx))
        filled=ndi.minimum_filter1d(ndi.maximum_filter1d(broad,gap),gap)
        rows,left,right=spans(filled)
        dashed=[]
        for j in np.flatnonzero((right-left)*abs(sx)>3.2):
            y,a,b=map(int,(rows[j],left[j],right[j]))
            row=broad[y,a:b]
            if not .23<row.mean()<.98:continue
            _,l,r=spans(row[None,:])
            if len(l)<6:continue
            delta=round(.45/abs(sy))
            if y<delta or y+delta>=len(broad):continue
            if min(broad[y-delta,a:b].mean(),broad[y+delta,a:b].mean())>row.mean()*.7:continue
            period=np.diff(l)
            lag=np.median(period)
            if not .14<lag*abs(sx)<1.15:continue
            if (abs(period-lag)<=max(1.5,.24*lag)).mean()>.65 and np.median(r-l)*abs(sx)>.065:
                # 宽灰水印与真正的短划在垂直方向厚度不同。
                thickness=np.mean(light[max(0,y-width):y+width+1,a:b].sum(0))
                if thickness*abs(sy)<.19 and ((b-a)*abs(sx)>7 or len(l)>=14):
                    dashed.append((b-a,y,a,b))
        # 低分辨率扫描中每段短划只有两三个像素，二值化后常连成实线。
        # 用沿线明暗周期复核，并检查左右白带，排除字、柱及密排踏步。
        tone=gray if i else gray.T
        if step>.075:
            peaks=ndi.minimum_filter1d(tone,3,axis=0)
            smoothed=ndi.uniform_filter1d(peaks.astype(float),max(3,round(1.8/abs(sx))))
            distance=max(3,round(.5/abs(sy)))
            clear=ndi.minimum_filter1d(smoothed,3,axis=0)
            runs=(smoothed<162)&(np.roll(clear,distance,0)>185)&(np.roll(clear,-distance,0)>185)
            pad=round(2/abs(sx))
            ys,ls,rs=spans(ndi.minimum_filter1d(ndi.maximum_filter1d(runs,pad),pad))
            for j in np.flatnonzero((rs-ls)*abs(sx)>6):
                row,l,r=map(int,(ys[j],ls[j],rs[j]))
                v=peaks[row,l:r].astype(float)
                _,starts,ends=spans((v<smoothed[row,l:r]-10)[None,:])
                if len(starts)<9 or np.std(v)<31:continue
                diff=np.diff(starts)
                if np.median(diff)*abs(sx)<.65 and (abs(diff-np.median(diff))<=1.1).mean()>.62:
                    dashed.append((r-l,row,l,r))
        for _,y,a,b in sorted(dashed,reverse=True):
            # 把两侧断续线合成一条，延长到最后一个短划。
            if (b-a)*abs(sx)<5.5:continue
            # 周期线应有局部对比。浅色水印在同列上下仍有墨迹。
            stripe=tone[max(0,y-width):y+width+1,a:b]
            if np.percentile(stripe.min(0),30)>172 and (b-a)*abs(sx)<8 and step<.047:continue
            for j,(m,l,h) in enumerate(tracks):
                if abs(m-y)*abs(sy)<.31 and max(a,l)-min(b,h)<.75/abs(sx):
                    tracks[j]=(m,min(l,a),max(h,b))
                    break
            else:tracks.append((y,a,b))
        complete_walls(tracks,(mask if i else mask.T),abs(sx),abs(sy))
        # 沿同一条已确认的长墙，用较宽的带追回斜扫、浅墨造成的断段。
        extension=ndi.maximum_filter1d(faint if i else faint.T,1+2*round(.135/abs(sy)),axis=0)
        for y,a,b in tracks:
            if (b-a)*abs(sx)>6 and step<.047:
                row=extension[round(y)]
                size=round(.42/abs(sx))
                connected=ndi.minimum_filter1d(ndi.maximum_filter1d(row,size),size)
                left=np.flatnonzero(~connected[:a])
                right=np.flatnonzero(~connected[b:])
                if not left.size or a*abs(sx)<3.4 and row[:a].size and row[:a].mean()>.42:a=0
                if not right.size or (len(row)-b)*abs(sx)<3.4 and row[b:].size and row[b:].mean()>.42:b=len(row)
            # 最后一段虚线常被柱或浅色网纹吃掉。只在已有墨迹时延到外缘。
            if step>.045 and (b-a)*abs(sx)>8:
                row=extension[round(y)]
                margin=round(3.4/abs(sx))
                if 0<a<margin and row[:a].mean()>.33:a=0
                if 0<len(row)-b<margin and row[b:].mean()>.33:b=len(row)
            if step>.075 and (b-a)*abs(sx)>6:
                row=extension[round(y)]
                size=1+2*round(.97/abs(sx))
                link=ndi.minimum_filter1d(ndi.maximum_filter1d(row,size),size)
                left=np.flatnonzero(~link[:a])
                right=np.flatnonzero(~link[b:])
                if not left.size and row[:a].sum()>.42*a:a=0
                if not right.size and row[b:].sum()>.42*(len(row)-b):b=len(row)
            mid=(box[i]+y)*sy+mat[axis,2]
            ends=sorted((box[1-i]+t)*sx+mat[1-axis,2] for t in (a,b-1))
            result.append([axis,mid,*ends])
    return np.array(result).reshape(-1,4),mask,gray



def oblique(shell,mask,c,d):
    """有成组斜外墙时也检查 45 度隔墙。用原图像素确认，短叉不参与切分。"""
    sides=np.vstack([np.abs(np.diff(sh.get_coordinates(p.exterior),axis=0)) for p in sh.get_parts(shell)])
    length=np.linalg.norm(sides,axis=1)
    if length[(length>3)&(sides.min(1)>.6*sides.max(1))].sum()<.20*shell.length:return []
    mat=np.array(c['affine'])
    step=np.sqrt(abs(np.linalg.det(mat[:,:2])))
    turned=ndi.rotate(mask,45,reshape=True,order=0)
    mid=(np.array(turned.shape[::-1])-1)*.5
    origin=(np.array(mask.shape[::-1])-1)*.5+np.array(d['bbox_px'][:2])
    rotation=np.array([[1.,1.],[-1.,1.]])/np.sqrt(2.)
    lines=[]
    inside=shell.buffer(-.65)
    for axis,source in enumerate((turned,turned.T)):
        for y,l,r in rails(source,step,step):
            if (r-l)*step<3.5:continue
            points=np.array([[l-2/step,y],[r+2/step,y]])[:,::1-2*axis]
            raw=(points-mid)@rotation+origin
            segment=sh.LineString(raw@mat[:,:2].T+mat[:,2])
            if not segment.intersects(inside):continue
            lines.append(segment)
    return lines



def divide(shell, strokes,mask,c,d):
    # 网格自交修复有时只留下角部一条细带，外角应由整条边的端点确定。
    if shell.geom_type=='MultiPolygon' and max(p.area for p in shell.geoms)>.98*shell.area and shell.area>.95*shell.convex_hull.area:
        shell=shell.convex_hull
    edges=[shell.boundary,*oblique(shell,mask,c,d)]
    # 入口常退进半米，两条错开的平行墙在门垛处短接。先补短边，
    # 否则两间单元会从门口绕通，长隔墙也无法生成闭环。
    offsets=[]
    for axis,mid,lo,hi in strokes:
        same=strokes[(strokes[:,0]==axis)&(abs(strokes[:,1]-mid)>.28)&(abs(strokes[:,1]-mid)<1.38)]
        for other,begin in same[abs(same[:,2]-hi)<.28,1:3]:
            offsets.append([1-axis,(hi+begin)/2,min(mid,other),max(mid,other)])
    if offsets:strokes=np.vstack((strokes,offsets))
    # 斜切的门角不会在另一根轴线结束。沿两条对角方向找连续实墨，
    # 远端仍须落在相邻墙上，避免把尺寸引线或门扇当墙。
    inv=np.linalg.inv(np.vstack([c['affine'],[0,0,1]]))
    inv[:2,2]-=d['bbox_px'][:2]
    ppm=np.sqrt(abs(np.linalg.det(inv)))
    support=ndi.maximum_filter(mask,1+2*round(.075*ppm))
    def diagonal(axis,mid,t,side):
        u=np.arange(.1,4.1,.075)
        slopes=np.array([1,-1,.92,-.92,1.08,-1.08])
        for offset in (0,-.14,.14,-.28,.28):
            origin=t+side*offset
            pts=np.stack((mid+slopes[:,None]*u, np.broadcast_to(origin+side*u,(len(slopes),len(u)))),axis=2)[:,:,::1-2*int(axis)]
            px=np.rint(pts@inv[:2,:2].T+inv[:2,2]).astype(int)
            good=support[px[:,:,1].clip(0,len(mask)-1),px[:,:,0].clip(0,mask.shape[1]-1)]
            if good[:,:12].mean(1).max()<.85:continue
            for dist in sorted(side*(cross[:,1]-origin)):
                if dist<.9 or dist>4:continue
                ends=cross[abs(cross[:,1]-origin-side*dist)<.01]
                scores=good[:,u<dist].mean(1)
                if scores.max()<.89:break
                x=mid+slopes[scores.argmax()]*dist
                if not any(l-3<x<h+3 for l,h in ends[:,2:]):continue
                q=(x,origin+side*dist)[::1-2*int(axis)]
                edges.append(sh.LineString([(mid,origin)[::1-2*int(axis)],q]))
                for l,h in ends[:,2:]:
                    if 0<min(abs(x-l),abs(x-h))<3 and not l<x<h:
                        edges.append(sh.LineString([q,(np.clip(x,l,h),q[int(1-axis)])[::1-2*int(axis)]]))
                return offset
        return False
    bounds=shell.bounds
    for axis,mid,lo,hi in strokes:
        if min(abs(mid-bounds[int(axis)]),abs(mid-bounds[int(axis)+2]))<.24:continue
        cross=strokes[strokes[:,0]!=axis]
        pos=cross[(cross[:,2]<mid+.48)&(cross[:,3]>mid-.48),1]
        ends=[]
        for side,t in [(-1,lo),(1,hi)]:
            dif=(pos-t)*side
            ahead=dif[(dif>-.21)&(dif<2.03)]
            gap=max(.08,ahead.min()+.04) if len(ahead) else (2.02 if hi-lo>3.1 else .65)
            if not len(ahead) and hi-lo>3.5:
                # 门洞远端有短门垛，长度不足以单独形成轨迹。验明实墨后接上。
                further=dif[(dif>=2.03)&(dif<3.5)]
                if len(further):
                    dist=further.min()
                    span=np.arange(1.93,dist,1/ppm)
                    pts=np.column_stack((np.full(len(span),mid),t+side*span))[:,::1-2*int(axis)]
                    uv=np.rint(pts@inv[:2,:2].T+inv[:2,2]).astype(int)
                    hit=support[uv[:,1].clip(0,len(mask)-1),uv[:,0].clip(0,mask.shape[1]-1)]
                    if len(hit) and hit.mean()>.78:gap=dist+.04
                    elif gap>1 and dist<3.15:
                        # 门向内退进时，先证实短折边与对面门垛，再跨中间的空档。
                        shifts=np.r_[np.arange(.36,1.31,.08),np.arange(-.36,-1.31,-.08)]
                        front=np.column_stack((mid+shifts,np.full(len(shifts),t)))
                        start=np.broadcast_to((mid,t),front.shape)
                        tail=front+[0,side*dist]
                        xyz=np.vstack((np.linspace(start,front,14),np.linspace(front,tail,32)))[:,:,::1-2*int(axis)]
                        uv=np.rint(xyz@inv[:2,:2].T+inv[:2,2]).astype(int)
                        hits=support[uv[:,:,1].clip(0,len(mask)-1),uv[:,:,0].clip(0,mask.shape[1]-1)]
                        score=hits[:14].mean(0)+hits[14:].mean(0)
                        if score.max()>1.55:
                            idx=score.argmax()
                            path=np.vstack((start[idx],front[idx],tail[idx]))[:,::1-2*int(axis)]
                            edges.append(sh.LineString(path))
                            gap=0
            # 短斜门角两头的轴线几乎正交，沿实墨连接两个端点。
            if hi-lo>5 and not len(ahead):
                for other,x1,x2 in cross[(cross[:,1]-t)*side>.3,1:]:
                    if abs(other-t)>1.4:continue
                    target=min((x1,x2),key=lambda x:abs(x-mid))
                    if abs(abs(other-t)-abs(target-mid))>.32 or abs(target-mid)<.44:continue
                    points=np.array([(mid,t),(target,other)])[:,::1-2*int(axis)]
                    uv=np.rint(np.linspace(*points,18)@inv[:2,:2].T+inv[:2,2]).astype(int)
                    ink=support[uv[:,1].clip(0,len(mask)-1),uv[:,0].clip(0,mask.shape[1]-1)]
                    if ink.mean()>.86:
                        edges.append(sh.LineString(points))
                        gap=0
                        break
            if gap>1 and hi-lo<2.15:gap=.55
            corner=diagonal(axis,mid,t,side) if gap>1.6 and hi-lo>5 else False
            if corner is not False:
                gap=corner
            elif hi-lo>4.5:
                far=(mid,t+side*2.05)[::1-2*int(axis)]
                end=(mid,t)[::1-2*int(axis)]
                if sh.LineString([end,far]).intersects(shell.boundary):
                    gap=2.05
                elif gap>1.6 and hi-lo>8:
                    # 虚线分隔常在幕墙内侧的柱上收笔。仅等距短划向外投到近处外墙。
                    far=(mid,t+side*3.1)[::1-2*int(axis)]
                    if sh.LineString([end,far]).intersects(shell.boundary):
                        points=np.array([(mid,v)[::1-2*int(axis)] for v in np.arange(lo,hi,1/ppm)])
                        uv=np.rint(points@inv[:2,:2].T+inv[:2,2]).astype(int)
                        row=support[uv[:,1].clip(0,len(mask)-1),uv[:,0].clip(0,mask.shape[1]-1)]
                        _,starts,stops=spans(row[None,:])
                        periods=np.diff(starts)
                        if len(periods)>=5 and (abs(periods-np.median(periods))<.25*ppm).mean()>.65:
                            gap=3.1
            pt=(mid,t+side*gap)[::1-2*int(axis)]
            ends.append(pt)
        edges.append(sh.LineString(ends))
    faces=[g for g in polygonize(overlay.union_all(edges)) if shell.contains(g.representative_point())]
    faces=consolidate(faces,mask,c,d)
    # 走廊局部漏线时，长隔墙会成悬边。只在大块内部找从一边通到对边的墙，
    # 允许墙端有门洞，避开文字、家具和短尺寸标记。
    from shapely.ops import split
    result=[]
    for face in faces:
        parts=[face]
        if face.area>58:
            for axis,mid,lo,hi in strokes:
                if hi-lo<4.6:continue
                for p in parts.copy():
                    x,y,X,Y=p.bounds
                    if axis:x,y,X,Y=y,x,Y,X
                    if not x+1.7<mid<X-1.7 or min(hi,Y)-max(lo,y)<5:continue
                    # 一条轴可以横过多个凹口，逐段检查，不横穿走廊。
                    line=sh.LineString([(mid,a)[::1-2*int(axis)] for a in (y-1,Y+1)])
                    for s in sh.get_parts(line.intersection(p)):
                        if s.length<5:continue
                        l,r=s.bounds[1-int(axis)],s.bounds[3-int(axis)]
                        if lo-l>2.1 or r-hi>2.1 or min(r,hi)-max(l,lo)<.63*s.length:continue
                        coords=sh.get_coordinates(sh.line_interpolate_point(s,np.linspace(.02,.98,80),normalized=True))
                        if sh.contains_xy(p,*coords.T).mean()<.96:continue
                        uv=np.rint(coords@inv[:2,:2].T+inv[:2,2]).astype(int)
                        if support[uv[:,1].clip(0,len(mask)-1),uv[:,0].clip(0,mask.shape[1]-1)].mean()<.58:continue
                        cut=sh.LineString([(mid,a)[::1-2*int(axis)] for a in (l-.02,r+.02)])
                        cells=list(split(p,cut).geoms)
                        if len(cells)!=2 or min(q.area for q in cells)<12:continue
                        parts.remove(p)
                        parts.extend(cells)
                        break
        result.extend(parts)
    tidy=[]
    for p in result:
        if p.area>72 and p.area<.84*p.envelope.area:
            wide=p.buffer(-1.45,join_style=2).buffer(1.45,join_style=2).intersection(p)
            if wide.area>.56*p.area and wide.area<.98*p.area:
                arms=[g for g in sh.get_parts(p.difference(wide)) if g.area>7 and g.area/g.length<1.36 and g.length>14]
                if arms:
                    tidy.extend(arms)
                    tidy.extend(q for q in sh.get_parts(overlay.difference(p,overlay.union_all(arms))) if q.area>.1)
                    continue
        tidy.append(p)
    return tidy


def consolidate(faces,mask,c,d):
    # Join tiny cells through their longest shared edge. Update the contact graph
    # rather than re-intersecting the whole floor for each fragment.
    graph=[{} for _ in faces]
    i,j=sh.STRtree(faces).query(faces,predicate='intersects')
    a,b=i[i<j],j[i<j]
    f=np.array(faces)
    for x,y,length in zip(a,b,sh.length(overlay.intersection(f[a],f[b]))):
        if length>1e-7:
            graph[x][y]=graph[y][x]=length
    def join(i,j):
        f[j]=overlay.union(f[i],f[j])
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
    ppm=np.sqrt(abs(np.linalg.det(inv)))
    # 长窄尺寸带通常紧贴一面连续墙，另一面较细且没有任何相交隔墙。
    for i,p in enumerate(f):
        if p is None or not graph[i]:continue
        x,y,X,Y=p.bounds
        small,big=sorted((X-x,Y-y))
        if small>1.48 or big<8 or big<7*small or p.area<.85*small*big:continue
        along=int(X-x<Y-y)
        sides=[]
        for pos in (p.bounds[1-along],p.bounds[3-along]):
            ts=np.linspace(p.bounds[along],p.bounds[along+2],round(big*ppm))
            xy=np.column_stack((ts,np.full(len(ts),pos)))[:,::1-2*along]
            uv=np.rint(xy@inv[:2,:2].T+inv[:2,2]).astype(int)
            dx=np.argmax(abs(inv[:2,1-along]))
            points=uv[None,:,:]+np.arange(-round(.19*ppm),round(.19*ppm)+1)[:,None,None]*np.eye(2,dtype=int)[dx]
            weights=mask[points[:,:,1].clip(0,len(mask)-1),points[:,:,0].clip(0,mask.shape[1]-1)].sum(0)
            sides.append((weights.mean(),pos))
        if min(sides)[0]>.82*max(sides)[0]:continue
        for j,v in graph[i].items():
            if v<big*.85:continue
            seg=p.intersection(f[j])
            if abs(seg.centroid.coords[0][1-along]-min(sides)[1])<.28:
                join(i,j)
                break
    # Remove unsupported bridges between rooms before testing parking marks.
    for i,g in enumerate(f):
        if g is None:
            continue
        for j,v in list(graph[i].items()):
            if v<.85 or v>2.7:
                continue
            seg=overlay.intersection(g,f[j])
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


def dashes(src,x,r,y,width,scale):
    """一条横带里是不是等距断线。"""
    stripe=src[max(y-width,0):max(y+width+1,0),x:r]
    if not stripe.size:return False
    profile=stripe.min(axis=0).astype(float)
    # A solid line next to dashes is still a solid wall.
    low,high=np.percentile(profile,[20,94])
    if high<145 or high-low<31:return False
    dark=profile<min(220,.35*low+.65*high)
    _,u,v=spans(dark[None,:])
    if len(u)<5 or not .23<dark.mean()<.95:return False
    periods=np.diff(u)
    lag=np.median(periods)
    return bool(.18<lag/scale<1.8 and (abs(periods-lag)<=max(1.25,lag*.22)).mean()>=.6)


def along(line,*rooms):
    """虚线落在两间之间的那段。核心筒对齐会把单元边挪几厘米，差 0.3 米以内都算。"""
    for room in rooms:line=line.intersection(room.buffer(.3,cap_style=3,join_style=2))
    return line


def virtual_edges(faces, inv, gray):
    """Report only shared, straight boundaries with a repeating gap pattern."""
    edges=[]
    a,b=sh.STRtree(faces).query(faces,predicate='touches')
    for i,j in zip(a[a<b],b[a<b]):
        common=sh.line_merge(overlay.intersection(faces[i],faces[j])).simplify(0)
        for line in sh.get_parts(common):
            for p,q in zip(line.coords,list(line.coords)[1:]):
                length=np.linalg.norm(np.subtract(p,q))
                if length<1.6 or min(abs(q[0]-p[0]),abs(q[1]-p[1]))>.02:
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
                if r-x<12:
                    continue
                scale=(r-x)/length
                hit=dashes(src,x,r,y,width,scale)
                thin=max(1,round(.05*scale))
                core=src[max(y-thin,0):max(y+thin+1,0),x:r]
                if not hit and core.size and np.percentile(core.min(0),25)>200:
                    # 边线被吸到邻墙上、自己那里没有印线时，看两侧。
                    hit=any(dashes(src,x,r,round(y+k*.3*scale),width,scale) for k in (-1,1))
                if hit:edges.append(dict(between=[int(i+1),int(j+1)],xy=[p,q]))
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

    if min(w,h)>ppm*1.15 and min(w,h)<ppm*4.3 and max(w,h)<ppm*10:
        # 踏步可能只占半跑、两旁有扶手。逐条窄带找连续等距墨线。
        for img in (tone,tone.T):
            W=img.shape[1]
            span=round(1.03*ppm)
            for start in range(round(.12*ppm),W-span,max(1,span//2)):
                f=img[:,start:start+span].astype(float).mean(1)
                strength=ndi.maximum_filter1d(f,max(3,round(.29*ppm)))-f
                _,l,r=spans((strength>max(36,.35*strength.max()))[None,:])
                delta=np.diff((l+r)*.5)/ppm
                if len(delta)<6:continue
                trains=np.lib.stride_tricks.sliding_window_view(delta,6)
                if np.any((trains.min(1)>.19)&(trains.max(1)<.38)&(trains.std(1)<.031)) and np.median((r-l)/ppm)<.15:
                    return hint('stair',.82,'等距踏步')
    if max(w,h)<ppm*10.5 and min(w,h)>ppm*1.25:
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
        # 斜叉在中部常被 L.W.、井号遮断，查四角的斜线和两侧空白。
        t=np.linspace(.105,.34,22)
        if min(w,h)>ppm*1.65:
            dark=ndi.minimum_filter(tone,max(3,round(.15*ppm)))
            scores=[]
            for corner in (dark,dark[::-1],dark[:,::-1],dark[::-1,::-1]):
                line=corner[(t*h).astype(int),(t*w).astype(int)]
                flank=corner[(t*h).astype(int),((t+.14)*w).astype(int)]
                scores.append(np.mean(line.astype(float)+30<flank))
            if min(scores)>.36 and np.mean(scores)>.58:return hint('shaft',.8,'井角斜线')
        if 1.6<min(w,h)/ppm and max(w,h)/ppm<4.3 and min(w,h)/max(w,h)>.59:
            inner=crop[round(.23*h):round(.77*h),round(.23*w):round(.77*w)]
            if inner.mean()<.18:
                sides=[s[round(.073*len(s)):round(.245*len(s)),round(.2*s.shape[1]):round(.8*s.shape[1])].mean(1).max()
                       for s in (crop,crop[::-1],crop.T,crop.T[::-1])]
                if min(sides)>.41 and np.mean(sides)>.72:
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



def read_numbers(gray,ink,root):
    """孤零零的一位房号常被跳过。把四周有空白的短字串排到同一张识别图。"""
    from PIL import Image,ImageDraw,ImageFont
    import math
    height,width=gray.shape
    size=max(width,height)
    groups=ndi.maximum_filter(ink,size=(3,max(4,round(.014*size))))
    lab,_=ndi.label(groups)
    cells=[]
    for j,(ys,xs) in enumerate(ndi.find_objects(lab),1):
        if ys.stop-ys.start<max(9,.006*size) or ys.stop-ys.start>.063*size:continue
        yy,xx=np.where((lab[ys,xs]==j)&ink[ys,xs])
        if not len(yy):continue
        x,y=xs.start+xx.min(),ys.start+yy.min()
        w,h=xx.max()-xx.min()+1,yy.max()-yy.min()+1
        if w<.15*h or w>2.7*h or len(yy)<.12*w*h or len(yy)>.72*w*h:continue
        pad=max(2,round(.4*h))
        if min(x,y,width-x-w,height-y-h)<pad:continue
        if ink[y-pad:y+h+pad,x-pad:x+w+pad].sum()>len(yy)+3:continue
        if np.percentile(gray[yy+ys.start,xx+xs.start],50)>144:continue
        cells.append((x,y,w,h))
    if not cells:return {}
    # 识别器限制单张图片的像素边长，超出则续页。
    cw,ch=182,62
    cols=min(16,math.ceil(math.sqrt(len(cells)*ch/cw)))
    rows=48
    try:font=ImageFont.truetype('arial.ttf',35)
    except OSError:return {}
    sheets={}
    for start in range(0,len(cells),rows*cols):
        batch=cells[start:start+rows*cols]
        canvas=Image.new('L',(cols*cw,ch*math.ceil(len(batch)/cols)),255)
        pen=ImageDraw.Draw(canvas)
        coords={}
        for i,(x,y,w,h) in enumerate(batch):
            a,b=i%cols*cw,i//cols*ch
            pen.text((a+5,b+45),'90',fill=0,anchor='ls',font=font)
            cut=gray[y:y+h,x:x+w]
            img=Image.fromarray(np.where(ink[y:y+h,x:x+w],cut,255).astype('uint8'))
            canvas.paste(img.resize((round(28*w/h),28),Image.Resampling.BICUBIC),(a+49,b+17))
            pen.text((a+52+round(28*w/h),b+45),'0',fill=0,anchor='ls',font=font)
            coords[(i%cols,i//cols)]=((x+w/2)/width,(y+h/2)/height)
        name=f'n{start}'
        canvas.save(root/(name+'.png'),compress_level=1)
        sheets[name]=(canvas.width/cw,canvas.height/ch,coords)
    return sheets



def room_text(pic,box,out):
    """只给 OCR 看转正框，擦掉与长墙相连的网线，保留独立小字。"""
    import os,subprocess,tempfile,json,re
    from pathlib import Path
    from PIL import Image
    if os.name!='nt':return []
    crop=pic.crop(box).convert('L')
    crop.thumbnail((2800,2800))
    gray=np.asarray(crop)
    bg=ndi.maximum_filter(gray,15)
    ink=(bg-gray>38)&(gray<196)
    lab,_=ndi.label(ink,np.ones((3,3)))
    sizes=ndi.find_objects(lab)
    dim=max(crop.size)
    keep=[False]
    for pair in sizes:
        h,w=[a.stop-a.start for a in pair]
        keep.append(max(w,h)<max(56,dim*.075) and w+h>=4)
    clean=Image.fromarray(np.where(np.array(keep)[lab],np.minimum(gray,110),255).astype('uint8'))
    if dim<2000:clean=clean.resize(tuple(round(n*min(2.4,2000/dim)) for n in crop.size),Image.Resampling.BICUBIC)
    with tempfile.TemporaryDirectory(dir=out) as temp:
        root=Path(temp).resolve()
        clean.save(root/'words.png',compress_level=1)
        sheets=read_numbers(gray,np.array(keep)[lab],root)
        body=Path(__file__).with_name('ocr.ps1').read_text(encoding='utf-8-sig')
        r=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',body],
                         env={**os.environ,'SIMBIM_IMAGES':str(root)},capture_output=True)
        if r.returncode:raise ValueError('本机 OCR 不可用')
        result=[]
        for line in (root/'result.txt').read_text(encoding='utf-8-sig').splitlines():
            key,text,x,y=json.loads(line)
            if key in sheets:
                m=re.fullmatch(r'90(\d{1,3})0',text.strip().upper().replace(' ',''))
                if not m:continue
                nx,ny,coords=sheets[key]
                cell=int(x*nx),int(y*ny)
                if cell not in coords:continue
                x,y=coords[cell]
                text=m[1]
                if int(text)==0:continue
            result.append([text,box[0]+x*(box[2]-box[0]),box[1]+y*(box[3]-box[1])])
        return result


def read_label(text):
    import re
    t=re.sub(r'(?<=[一-鿿])\s+(?=[一-鿿])','',text.upper().strip())
    t=re.sub(r'(?<=\d)\s+(?=\d)','',t.strip('•()[]{}（）:：,. '))
    # 先匹配用途词组，再试单独的房号。勿把尺寸或面积小数读成单元号。
    if re.search(r'\b(?:FLAT|MAINTENANCE)\s*ROOF\b',t):return 'ROOF','?'
    patterns=[
        ('circulation.lobby',r'(?:LIFT\s*)?LOBBY|電梯大堂|电梯厅|大堂'),
        ('plant.general',r'(?:LIFT\s*)?MACHINE\s*(?:RM|ROOM)|\b(?:AHU|ELECTRICAL|SWITCH|METER|PUMP|PLANT|TRANSFORMER|FAN)\b|機房|机房|電表|水泵'),
        ('circulation.corridor',r'\b(?:PASSAGE|CORRIDOR|PASSAGEWAY)\b|走廊|通道'),
        ('service.toilet',r'\b(?:TOILETS?|LAVATORY|W\.?\s*C|M\.?L|F\.?L|LAV|MALE|FEMALE|GENTS|LADIES)\b|[男女洗手衛生]*[廁厕]|洗手間'),
        ('shaft.general',r'\b(?:L\.?\s*W|PIPE|DUCT|SHAFT|LIGHT\s*WELL|VOID)\b|天井|管井|風井'),
        ('stair.general',r'\bSTAIR(?:S|CASE)?\b|樓梯|楼梯'),
        ('shaft.lift',r'\b(?:LIFT|ELEVATOR)\s*\d*\b|電梯|电梯'),
        ('unit',r'\b(?:FLAT|OFFICE|UNIT|FACTORY|WORKSHOP|GODOWN|SHOP|SUITE|WAREHOUSE|STUDIO)\b(?:\s*[A-Z]?\d{1,4}[A-Z]?|\s+[A-Z]\b)?|(?:工場|工廠|工厂|辦公室|單位|單元|办公室|单元|貨倉|倉庫)\s*[A-Z0-9]*')]
    for role,pat in patterns:
        match=re.search(pat,t)
        if match:return match[0].strip(),role
    if re.fullmatch(r'[A-Z]?0+',t):return '',None
    if re.fullmatch(r'(?:[A-Z]?\d{1,3}[A-Z]?|[A-Z]\d{4})',t):return t,'unit'
    if re.fullmatch(r'工[埸煬塲]',t):return '工場','unit'
    if re.fullmatch(r'CO\s*R(?:\s*R)?',t):return t,'circulation.corridor'
    return '',None


def advise(p,hint,words):
    x,y,X,Y=p.bounds
    short,long=sorted((X-x,Y-y))
    density=p.area/(short*long)
    if density<.56 and p.area>=20:
        oriented=p.minimum_rotated_rectangle
        if oriented.area<p.area/.57:
            short,long=sorted(np.linalg.norm(np.diff(sh.get_coordinates(oriented)[:3],axis=0),axis=1))
            density=p.area/oriented.area
    if density<.7:
        inner=p.buffer(-.18,join_style=2)
        if not inner.is_empty:
            X0,Y0,X1,Y1=inner.bounds
            short,long=sorted((X1-X0+.36,Y1-Y0+.36))
            density=max(density,p.area/(short*long))
    role='?'
    label=''
    if hint:
        role={'stair':'stair.general','shaft':'shaft.general'}.get(hint['use'],hint['use'])
        if '轿厢' in hint['evidence']:role='shaft.lift'
    # 文字落在房间代表点附近的优先，多间粘连时不拿局部字样给整层定性。
    center=p.representative_point()
    valid=[]
    for word,use,u,v in words:
        if not sh.contains_xy(p,u,v):continue
        if use=='unit' and p.area<8:continue
        if use.startswith('circulation.') and p.area>180 and density>.54:continue
        if use in ('shaft.lift','shaft.general','stair.general') and p.area>65:continue
        if use not in ('unit','circulation.corridor','circulation.lobby') and p.area>110:continue
        if word.isdigit() and (role!='?' or short<2.25 or p.area<15 or density<.5):continue
        if word in ('COR','COR R') and long<short*2.2:continue
        valid.append((word.isdigit(),(center.x-u)**2+(center.y-v)**2,word,use))
    if valid:
        _,_,label,role=min(valid)
    if role=='?':
        if p.area/p.length<1.45 and p.area>16 and long>max(8,4.1*short):
            role='circulation.corridor'
        elif short<=3.15 and long>max(7,3.45*short) and density>.65:
            role='circulation.corridor'
        elif p.area>=24 and short>=2.7 and density>.56:role='unit'
    return label,role




def lift_banks(cells,tree):
    """厅两侧都要有整排同尺度的小间，单侧厕所隔间不算电梯。"""
    for i,(p,label,role,hint) in enumerate(cells):
        if label or role not in ('?','unit','circulation.corridor','circulation.lobby'):continue
        x,y,X,Y=p.bounds
        dx,dy=X-x,Y-y
        if not 2.25<min(dx,dy)<5.6 or max(dx,dy)<5.4 or p.area<.70*dx*dy:continue
        axis=int(dx>dy)
        banks=[[],[]]
        for j in tree.query(p,predicate='dwithin',distance=.12):
            if i==j:continue
            q,name,use,_=cells[j]
            if name or use not in ('?','shaft.lift','shaft.general'):continue
            u,v,U,V=q.bounds
            if not (1.95<=min(U-u,V-v) and max(U-u,V-v)<=4.1 and q.area>.77*(U-u)*(V-v)):continue
            edge=q.intersection(p).length
            if edge<1.65:continue
            side=int(q.centroid.coords[0][axis]>p.centroid.coords[0][axis])
            banks[side].append((q.centroid.coords[0][1-axis],j))
        if min(map(len,banks))<2:continue
        # 轿厢在对面成对，或至少一侧连续三间。
        pairs=[(u,v) for a,u in banks[0] for b,v in banks[1] if abs(a-b)<.85]
        if len(pairs)<2:continue
        cells[i]=(p,label,'circulation.lobby',hint)
        for side in banks:
            for pos,j in side:
                q,name,use,e=cells[j]
                if not any(j in pair for pair in pairs):continue
                cells[j]=(q,name,'shaft.lift',e)




    # 单侧也有一列轿厢。三间同宽、共墙且近方形，或有轿厢框/打叉佐证。
    boxes=np.array([q.bounds for q,*_ in cells])
    active={j for j,(q,name,role,hint) in enumerate(cells)
            if not name and role in ('?','shaft.general','shaft.lift')
            and q.area>=4.8 and q.area>.77*q.envelope.area
            and 1.95<=min(boxes[j,2:]-boxes[j,:2]) and max(boxes[j,2:]-boxes[j,:2])<=4.2
            and min(boxes[j,2:]-boxes[j,:2])>=.57*max(boxes[j,2:]-boxes[j,:2])}
    verified={j for j in active if cells[j][2]=='shaft.lift'}
    for axis in (0,1):
        for j in sorted(active):
            q=cells[j][0]
            row=[j]
            for k in tree.query(q,predicate='touches'):
                if k==j or k not in active:continue
                span=np.abs((boxes[k]-boxes[j])[axis::2])
                if max(span)>.74 or min(span)>.32:continue
                if cells[k][0].intersection(q).length<1.76:continue
                row.append(k)
            if len(row)<2:continue
            if len(row)==2 and not verified.intersection(row):continue
            for k in row:
                g,word,_,ev=cells[k]
                cells[k]=(g,word,'shaft.lift',ev)
    # 隔着电梯厅正对的同尺寸小间，也是电梯。
    size=boxes[:,2:]-boxes[:,:2]
    middle=(boxes[:,2:]+boxes[:,:2])/2
    known=[j for j in active if cells[j][2]=='shaft.lift']
    for j in active:
        if cells[j][2]!='?':continue
        for k in known:
            away=np.sort(abs(middle[j]-middle[k]))
            if max(abs(size[j]-size[k]))<.4 and away[0]<.5 and 3<away[1]<9:
                g,word,_,ev=cells[j]
                cells[j]=(g,word,'shaft.lift',ev)
                break



def stairwells(crop,faces,shell,strokes,c,d):
    """认准的梯间整间切出来，单独成块。返回切好的块和其中的梯间。"""
    from stairs import wells
    mat=np.array(c['affine'],float)
    ppm=1/np.sqrt(abs(np.linalg.det(mat[:,:2])))
    origin=np.array(d['bbox_px'][:2],float)
    steps=[]
    for x,y,X,Y in wells(crop,ppm):
        a=np.sort((np.array([[x,y],[X,Y]])+origin)@mat[:,:2].T+mat[:,2],axis=0)
        box=[*a[0],*a[1]]
        for side in range(4):
            k=side%2
            lo,hi=box[1-k],box[3-k]
            near=[(abs(mid-box[side]),mid) for axis,mid,l,h in strokes
                  if int(axis)==k and abs(mid-box[side])<.3 and min(h,hi)-max(l,lo)>.4*(hi-lo)]
            if near:box[side]=float(min(near)[1])
        room=overlay.intersection(sh.box(*box),shell)
        if room.geom_type!='Polygon' or room.area<3 or any(overlay.intersection(room,s).area>.2*room.area for s in steps):continue
        for s in steps:room=overlay.difference(room,s)
        if room.geom_type=='Polygon':steps.append(room)
    if not steps:return faces,steps
    taken=overlay.union_all(steps)
    rest=[]
    for p in faces:
        if overlay.intersection(p,taken).area<.05:
            rest.append(p)
            continue
        rest.extend(g for g in sh.get_parts(overlay.difference(p,taken))
                    if g.geom_type=='Polygon' and g.area>1.5 and not g.buffer(-.3).is_empty)
    return rest+steps,steps


def survey(im,pack,d,ocr=None):
    c=d['candidates'][0]
    shell=footprint(pack,c)
    strokes,mask,gray=lines(c,im,d)
    d['rails']=[[int(a),*map(float,np.round(r,2))] for a,*r in strokes]
    # 持续明暗纹理不算围墙。色块图要求底色足够平坦。
    sample=np.asarray(im.crop(d['bbox_px']).convert('L').resize((480,480)),float)
    if (sample<185).mean()>.42 and (abs(np.diff(sample,axis=1))<3).mean()<.38 and mask.mean()>.18:return
    faces=sorted(divide(shell,strokes,mask,c,d),key=lambda p:-p.area)
    if not faces or not all(p.is_valid for p in faces):return
    faces,steps=stairwells(im.crop(d['bbox_px']),faces,shell,strokes,c,d)
    inv=np.linalg.inv(np.vstack([c['affine'],[0,0,1]]))
    inv[:2,2]-=d['bbox_px'][:2]
    ink=ndi.maximum_filter(mask|((gray<221)&(ndi.maximum_filter(gray,9)-gray>27)),1+2*round(.18*np.sqrt(abs(np.linalg.det(inv)))))
    words=[]
    text_rows=[]
    if ocr:
        try:
            for text,u,v in ocr.result():
                word,role=read_label(text)
                # 原文的面积标注也参与走道复核，不再另跑一次 OCR。
                x,y=np.array(c['affine'])@[u,v,1]
                text_rows.append((text,x,y))
                if word:
                    words.append((word,role,x,y))
        except (OSError,ValueError) as e:
            d['ocr_warning']=str(e)
    # 成排房号中孤立的大数多为面积或尺寸。只剔除离群项，不推算缺号。
    nums=[int(w) for w,_,_,_ in words if w.isdigit()]
    if len(set(nums))>=6:
        median=np.median(nums)
        words=[v for v in words if not v[0].isdigit() or int(v[0])<=4*median]
    def px(xy):
        return np.asarray(xy)@inv[:2,:2].T+inv[:2,2]
    def paper(xy):
        return (px(xy)+d['bbox_px'][:2]).round(5).tolist()
    d['_fragments']=[paper(p.representative_point().coords[0]) for p in faces if .15<p.area<18]
    chosen=[]
    for p in faces:
        x,y,X,Y=p.bounds
        short,long=sorted((X-x,Y-y))
        if short<1.05 or p.area<2.15:continue
        found=any(p is s for s in steps)
        if found:
            chosen.append((p,'','stair.general',dict(use='stair',confidence=.95,evidence='踏步')))
            continue
        hint=guess(p,inv,mask,gray)
        # 贴着已认准的梯间，又没有自己的踏步，多半是平台或隔壁的厕所。
        if hint and hint['use']=='stair' and any(p.distance(s)<.3 for s in steps):hint=None
        label,role=advise(p,hint,words)
        pts=sh.get_coordinates(sh.line_interpolate_point(p.exterior,np.arange(0,p.exterior.length,.15)))
        u,v=np.rint(px(pts)).astype(int).T
        support=ink[v.clip(0,len(ink)-1),u.clip(0,ink.shape[1]-1)].mean()
        if support<.35 and not label:continue
        if role=='?':
            if short<1.5 or p.area<5.5 or support<.74 and p.area<60 or p.area<.67*short*long and p.area<60:continue
        if not label and role=='unit' and p.area<32 and support<.58:continue
        if role=='unit' and p.area<30 and 1.85<short<3.3 and 3.9<long<6.6 and sum(
                abs(t.bounds[2]-t.bounds[0]-X+x)<.4 and abs(t.bounds[3]-t.bounds[1]-Y+y)<.4
                and p.distance(t)<.35 for t in faces)>=3:continue
        chosen.append((p,label,role,hint))
    if not chosen:return
    # 成排井面向同一块狭长空地，这块更可能是电梯厅。穿过多间单元的狭长带是走廊。
    polys=[p for p,*_ in chosen]
    tree=sh.STRtree(polys)
    lift_banks(chosen,tree)
    for i,(p,label,role,hint) in enumerate(chosen):
        if label or role not in ('?','unit','circulation.corridor'):continue
        x,y,X,Y=p.bounds
        a,b=sorted((X-x,Y-y))
        neighbors=[j for j in tree.query(p,predicate='dwithin',distance=.25) if j!=i]
        nearby=[chosen[j][2] for j in neighbors]
        # 狭长单元也可能临接三间以上。若旁边是平行排间，保留单元建议。
        parallel=False
        if 2.7<a<6.5 and b>7 and p.area>.70*a*b:
            axis=int(X-x>Y-y)
            for j in neighbors:
                q=chosen[j][0]
                bounds=q.bounds
                width=bounds[axis+2]-bounds[axis]
                depth=bounds[3-axis]-bounds[1-axis]
                if .65*a<width<1.6*a and abs(depth-b)<.24*b and abs(p.centroid.coords[0][1-axis]-q.centroid.coords[0][1-axis])<.2*b:
                    parallel=True
                    break
        if parallel:
            role='unit'
        elif a<5.5 and b>4 and nearby.count('shaft.lift')>=2 and p.area>10 and b>1.9*a:
            role='circulation.lobby'
        elif a<4.4 and b>7 and nearby.count('unit')>=3 and p.area/p.length<1.8:
            role='circulation.corridor'
        elif role=='unit' and p.area<42 and p.area/p.length<1.36 and len(nearby)>=4 and not p.interiors:
            role='?'
        # 无房号、处于核心内部的小块先交给人核。并排同深的内铺仍保留。
        if role=='unit' and not parallel and p.area<90 and p.distance(shell.boundary)>1.0:
            if len(nearby)>=4 or 'shaft.lift' in nearby or 'stair.general' in nearby:
                role='?'
        chosen[i]=(p,label,role,hint)
    chosen=join_open(chosen,np.asarray(im.crop(d['bbox_px']).convert('L')),px,np.sqrt(abs(np.linalg.det(inv))))
    chosen=tidy_blocks(chosen)
    chosen=[v for v in chosen if v[2]!='?' or v[1] or v[0].area>=15]
    # 大块和核心仍兼容旧 blocks 写法。面积相同时按纸面位置稳定编号。
    chosen.sort(key=lambda v:(-round(v[0].area,2),*paper(v[0].centroid.coords[0])[::-1]))
    blocks=[]
    chars=nums=0
    for p,label,role,hint in chosen:
        core={'stair.general':'stair','shaft.lift':'shaft','shaft.general':'shaft'}.get(role,'')
        if core:
            key=letters(chars)
            chars+=1
        else:
            nums+=1
            key=str(nums)
        blocks.append(dict(id=key,outer=paper(list(p.exterior.coords)[:-1]),
                           holes=[paper(list(t.coords)[:-1]) for t in p.interiors],
                           center=paper(sh.maximum_inscribed_circle(p,tolerance=.10).coords[0]),
                           area=round(p.area,2),hint=core,label=label,suggestion=role))
    d['blocks']=blocks
    import circulation
    groups=circulation.annotate(shell,chosen,blocks,text_rows,gray,px)
    if groups:d['corridor_groups']=groups
    else:d.pop('corridor_groups',None)
    virtual=virtual_edges([p for p,*_ in chosen],inv,gray)
    d['virtual']=[dict(between=[blocks[i-1]['id'] for i in e['between']],xy=paper(e['xy'])) for e in virtual]


def wall_ink(dark,box,ppm):
    """分界线两侧各一米内，找一条够粗又连得上的墨线，返回它占分界长度的比例。"""
    x,y,X,Y=box
    pad=int(ppm)
    if Y-y>X-x:
        m,lo,hi=round((x+X)/2),int(y+.08*(Y-y)),int(Y-.08*(Y-y))
        part=dark[max(0,lo):hi,max(0,m-pad):m+pad+1]
    else:
        m,lo,hi=round((y+Y)/2),int(x+.08*(X-x)),int(X-.08*(X-x))
        part=dark[max(0,m-pad):m+pad+1,max(0,lo):hi].T
    if part.shape[0]<8 or part.shape[1]<3:return 1.
    run=np.zeros(part.shape,int)
    count=np.zeros(len(part),int)
    for i in range(part.shape[1]):
        count=np.where(part[:,i],count+1,0)
        run[:,i]=count
    for i in range(part.shape[1]-2,-1,-1):
        run[:,i]=np.where(part[:,i]&part[:,i+1],run[:,i+1],run[:,i])
    thick=(run>=max(3,.095*ppm))&(run<=.75*ppm)
    return max(thick[:,max(0,i-1):i+2].any(1).mean() for i in range(thick.shape[1]))


def join_open(chosen,gray,px,ppm):
    """墙画得粗的图，轴线、尺寸线和走廊里的短线切出来的块，两块之间没有墙，就并回一间。"""
    dark=gray<150
    core=[hint in ('stair','shaft') or role.startswith(('stair','shaft')) for _,_,role,hint in chosen]
    polys=[p for p,*_ in chosen]
    tree=sh.STRtree(polys)
    rows=[]
    for i,p in enumerate(polys):
        if core[i]:continue
        for j in tree.query(p,predicate='dwithin',distance=.25):
            if j<=i or core[j]:continue
            q=polys[j]
            for part in sh.get_parts(overlay.intersection(p.buffer(.13,join_style=2),q.buffer(.13,join_style=2))):
                if part.geom_type!='Polygon':continue
                x,y,X,Y=part.bounds
                long,short=max(X-x,Y-y),min(X-x,Y-y)
                if long<1.2 or short>.5:continue
                k=int(Y-y>X-x)
                need=min(p.bounds[k+2]-p.bounds[k],q.bounds[k+2]-q.bounds[k])
                a,b=np.sort(px(np.array([[x,y],[X,Y]])),axis=0)
                rows.append((wall_ink(dark,(*a,*b),ppm),long,long/need,i,j))
    total=sum(r[1] for r in rows if r[1]>=2.5)
    # 墙普遍画成细线的图分不出墙和轴线，整张不动。
    if not total or sum(r[1] for r in rows if r[1]>=2.5 and r[0]>=.7)<.45*total:return chosen
    group=list(range(len(chosen)))
    def root(i):
        while group[i]!=i:i=group[i]
        return i
    items=list(chosen)
    for score,_,share,i,j in sorted(rows):
        if score>=.15 or share<.8:continue
        i,j=root(i),root(j)
        if i==j:continue
        (p,a,r,h),(q,b,s,_)=items[i],items[j]
        if a and b and a!=b:continue
        whole=overlay.union(p,q)
        # 轴线切开的一间，并回去仍是一块完整的方正面。大堂、走廊敞着通进办公区的不并。
        if whole.geom_type!='Polygon' or whole.area<.93*whole.convex_hull.area:continue
        if p.area<q.area:i,j,a,b,r,s=j,i,b,a,s,r
        items[i]=(whole,a or b,r if a or not b else s,'')
        group[j]=i
    return [v for k,v in enumerate(items) if root(k)==k]


def tidy_blocks(chosen):
    """出图前先并好：连着的走廊、同一部楼梯的几段、同一间厕所的零头各算一块，模型少认几块。"""
    from declare import canonical,role_name
    def use(role):return 'unit' if role=='unit' else 'unknown' if role=='?' else role_name(role)
    rows=[(str(i),role if role in ('unit','?') else canonical(role),p,hint in ('stair','shaft') or role.startswith(('stair','shaft')))
          for i,(p,label,role,hint) in enumerate(chosen)]
    # 写着不同字的厕所、楼梯各是各的，只有走廊不分字。
    named={str(i) for i,(p,label,role,hint) in enumerate(chosen)
           if label and not role.startswith('circulation') or hint and hint.get('evidence')=='踏步'}
    try:kept,gone=gather(rows,{str(i) for i in range(len(chosen))},use,named)
    except sh.errors.GEOSException:return chosen
    words={}
    for a,b in gone.items():
        if chosen[int(a)][1]:words.setdefault(b,chosen[int(a)][1])
    return [(q,chosen[int(n)][1] or words.get(n,''),chosen[int(n)][2],chosen[int(n)][3]) for n,_,q,_ in kept]

def numbers(raw):
    import re
    from syntax import InputError
    # "25,26,28" means the same as [25,26,28].
    for token in (t for v in (raw if isinstance(raw,list) else [raw]) for t in re.split(r'[\s,，、;；]+',str(v).strip())):
        # Readers may copy the whole label printed on a block: number, unit name, one-word hint.
        token=re.sub(r'^([1-9]\d*|[a-z]{1,2})(?:/[^\s/]+)?[?？\u4e00-\u9fff]+\d*$',r'\1',token)
        if re.fullmatch(r'd[1-9]\d*',token):continue
        seq=re.fullmatch(r'([a-z]+)-([a-z]+)',token)
        if seq:
            def index(label):
                value=0
                for ch in label:value=value*26+ord(ch)-96
                return value-1
            a,b=map(index,seq.groups())
            if b<a:raise InputError('块号范围应递增')
            yield from map(letters,range(a,b+1))
            continue
        m=re.fullmatch(r'([1-9]\d*|[a-z]+)(?:-([1-9]\d*))?',token)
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
            p=overlay.union_all(parts).simplify(.012)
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
    return overlay.union_all(result)


def gather(added,fixed,role_name=None,named=()):
    """底稿切得比房间细。同一条走廊、同一部楼梯、同一间厕所的相邻块并回一间，
    认不出的小块归给贴得最紧的邻居。fixed 是声明里点名为未知的块，不动。返回并掉的名字去向。"""
    if role_name is None:from declare import role_name
    rows={name:[role,q,core] for name,role,q,core in added}
    gone={}
    def contact(p,q):
        if p.distance(q)>.06:return 0
        return p.buffer(.05,join_style=2).intersection(q.boundary).length
    def join(keep,name,reach=.04):
        p,q=rows[keep][1],rows[name][1]
        g=overlay.surfaces(overlay.union(p.buffer(reach,join_style=2),q.buffer(reach,join_style=2))).buffer(-reach,join_style=2)
        if reach>.1:g=overlay.surfaces(overlay.difference(g,overlay.union_all([r[1] for n,r in rows.items() if n not in (keep,name)])))
        if g.geom_type!='Polygon' or not g.is_valid or g.area<.9*(p.area+q.area):return False
        rows[keep][1]=g.simplify(.01)
        del rows[name]
        gone[name]=keep
        return True
    def near(name):
        q=rows[name][1]
        x,y,X,Y=q.bounds
        for n,(role,p,core) in rows.items():
            if n==name:continue
            a,b,c,d=p.bounds
            if a>X+.06 or c<x-.06 or b>Y+.06 or d<y-.06:continue
            w=contact(p,q)
            if w>=.4:yield n,role_name(role),w
    weight=dict(restroom=1.3,stairwell=1.2,corridor=1,lobby=.8)
    for name in sorted(rows,key=lambda n:rows[n][1].area):
        role,q,core=rows[name]
        if core or name in fixed or role_name(role)!='unknown':continue
        if q.area>8 and not q.buffer(-.6).is_empty:continue
        for _,n in sorted(((w*weight.get(use,.5),n) for n,use,w in near(name) if use not in ('shaft','atrium','unknown')),reverse=True):
            if join(n,name):break
    changed=True
    while changed:
        changed=False
        for name in sorted(rows,key=lambda n:rows[n][1].area):
            if name not in rows or name in named:continue
            role,q,core=rows[name]
            use=role_name(role)
            if use not in ('corridor','stairwell','restroom') and not (q.area<3 and use not in ('shaft','atrium','lobby','unknown')):continue
            for n,_,w in sorted(near(name),key=lambda v:-v[2]):
                p=rows[n][1]
                if rows[n][0]!=role or p.area<q.area and use!='corridor':continue
                if use=='stairwell' and p.area+q.area>45:continue
                if use=='restroom' and q.area>5:continue
                if w<(.8 if use=='corridor' else .5):continue
                if join(n,name):
                    changed=True
                    break
    # 双跑楼梯两跑之间隔着一道梯井墙，并成一部。
    for name in sorted((n for n in rows if role_name(rows[n][0])=='stairwell'),key=lambda n:rows[n][1].area):
        if name not in rows or name in named:continue
        q=rows[name][1]
        for n in [n for n in rows if n!=name and rows[n][0]==rows[name][0]]:
            p=rows[n][1]
            if p.distance(q)<.7 and p.area+q.area<45 and p.buffer(.72,join_style=2).intersection(q).area>.3*min(q.length/2*.6,q.area):
                if join(n,name,.36):break
    def last(n):
        while n in gone:n=gone[n]
        return n
    return [(n,*v) for n,v in rows.items()],{n:last(n) for n in gone}

def loose_unit(geom,whole,out,cores=()):
    """图上没写字的大块：靠外墙、够宽、不贴梯井、没被手写房间占去大半，多半是漏了字的单元。"""
    if geom.is_empty or geom.area<max(25,.6*whole):return False
    # 贴着楼梯电梯的是走廊或梯厅。
    if any(geom.buffer(.4,join_style=2).intersection(q.boundary).length>=1 for q in cores if q.dwithin(geom,.4)):return False
    inner=geom.buffer(-1.5,join_style=2)
    if inner.area<.2*geom.area:return False
    return out.boundary.intersection(geom.buffer(.8)).length>=3

def ring(geom,out,cores=()):
    """门牌常印在走廊里。不靠外墙、贴着梯井、细长的块是绕核心筒的走廊或梯厅。"""
    if geom.is_empty or geom.area<4 or out.boundary.dwithin(geom,.9):return False
    r=sh.maximum_inscribed_circle(geom,tolerance=.05).length
    if r>2.1 or geom.area<2.2*np.pi*r*r:return False
    return sum(geom.buffer(.4,join_style=2).intersection(q.boundary).length for q in cores if q.dwithin(geom,.4))>=1

def draft(plan,drawings):
    """在纸面切块，再变换一次。保留手写房间的名字和优先级。"""
    from syntax import InputError
    from declare import canonical,role_name
    import paper
    raw=plan['raw']
    c=plan['c'] or plan.get('basis')
    if not c or not raw.get('image'):raise InputError('draft 需要 image 图号')
    d=next(t for t in drawings if t['file']==c['file'])
    default=raw['draft']
    if not isinstance(default,str):raise InputError('draft 填单元用途')
    role_name(default)
    src={b['id']:b for b in d.get('blocks',[])}
    if not src:raise InputError(d['id']+' 无底稿，请手写 rooms')
    if d.get('frame_review'):plan.setdefault('notices',[]).append('框待核 '+d['frame_review'])
    # 一条写错只略过那一条，整张底稿照用。
    def note(text):plan.setdefault('notices',[]).append('底稿 '+d['id']+' '+text+'，这一条没有用上')
    def known(raw_ids,where):
        try:ids=list(dict.fromkeys(numbers(raw_ids)))
        except InputError as e:
            note(where+' '+str(e))
            return []
        lost=[i for i in ids if i not in src]
        if lost:note(where+' 里的 '+'、'.join(lost)+' 号块图上没有')
        return [i for i in ids if i in src]
    edits=raw.get('use') or {}
    split=raw.get('split') or {}
    if not isinstance(edits,dict) or not isinstance(split,dict):raise InputError('use、split 用块号作键')
    roles={}
    for k,role in edits.items():
        try:
            if not isinstance(role,str):raise InputError('请填用途代码')
            role_name(role)
        except InputError as e:
            note(f'use {k} {e}')
            continue
        roles.update(dict.fromkeys(known(k,'use'),role))
    skip=set(known(raw.get('drop') or [],'drop'))
    labels=plan.setdefault('block_names',{})
    skip.update(labels)
    sheet=paper.matrix(paper.frame(d))
    world=paper.matrix(c)@np.linalg.inv(sheet)
    def shape(i):
        b=src[i]
        return paper.geometry(sheet,sh.Polygon(b['outer'],b.get('holes',[])))
    groups={}
    taken=set()
    for row in raw.get('join') or []:
        ids=[i for i in known(row,'join') if i not in skip and i not in taken]
        if len(ids)<2:continue
        pieces=list(sh.get_parts(overlay.union_all([shape(i) for i in ids],grid_size=.0001)))
        if len(pieces)>1:note('join '+'、'.join(ids)+' 不全相邻，只并了挨着的')
        for g in pieces:
            near=[i for i in ids if g.contains(shape(i).representative_point())]
            if len(near)<2:continue
            groups[near[0]]=near
            taken.update(near)
    for k in list(split):
        if k not in src or k in skip or k in taken and k not in groups:
            note(f'split {k} 不是保留的块号，合并后用首号')
            split={i:v for i,v in split.items() if i!=k}
    def slabs(g,s):
        if not s:return [g]
        if not isinstance(s,dict) or s.get('axis') not in ('x','y') or not isinstance(s.get('at'),list) or not s['at']:
            raise InputError('split 写 axis 和 at 坐标数组')
        dim='xy'.index(s['axis'])
        box=list(g.bounds)
        cuts=[box[dim],*s['at'],box[dim+2]]
        parts=[]
        for a,b in zip(cuts,cuts[1:]):
            if not b>a:raise InputError('at 应在块内递增')
            box[dim],box[dim+2]=a,b
            parts.extend(t for t in sh.get_parts(g.intersection(sh.box(*box))) if t.area>.001)
        return parts
    manual={**plan['rooms'],**plan['core']}
    reserved=overlay.union_all([q for _,q in manual.values() if q is not None])
    reserved_core=overlay.union_all([q for _,q in plan['core'].values() if q is not None])
    built={i:[name] for i,name in labels.items()}
    wells=[q for _,q in plan['core'].values() if q is not None]
    wells+=[paper.geometry(world,shape(i)) for i,b in src.items() if not i.isdigit() and i not in skip]
    names=set(manual)
    added,halls=[],[]
    for i,b in src.items():
        if i in skip or i in taken and i not in groups:continue
        ids=groups.get(i,[i])
        g=overlay.union_all([shape(j) for j in ids],grid_size=.0001)
        if g.geom_type!='Polygon':g=max(sh.get_parts(g),key=lambda q:q.area)
        use=b.get('suggestion') or {'shaft':'shaft.general','stair':'stair.general'}.get(b.get('hint'),'unit')
        role=canonical(roles.get(i,default if use=='unit' else 'unknown' if use=='?' else use))
        core=role_name(role) in ('shaft','stairwell') or role=='circulation.atrium'
        # 核心筒由模型照放大图画，代码只收单元。别的块点了名才用。
        blank=use!='unit' and not roles.keys()&set(ids)
        # 内铺也会贴着扶梯，商场的底稿不改。
        guessed=not roles.keys()&set(ids) and use in ('unit','?') and not default.startswith(('retail','dining'))
        if blank and use!='?':continue
        if blank:role=canonical(default)
        try:sub=slabs(g,split.get(i))
        except (InputError,TypeError,ValueError) as e:
            note(f'split {i} {e}')
            sub=[g]
        for n,p in enumerate(sub,1):
            geom=paper.geometry(world,p)
            whole=geom.area
            # 手写井梯或房间即使比自动块大也先占。跨层核心不能留下裁薄的碎条。
            occupied=reserved_core if core and roles.keys()&set(ids)else reserved
            if not occupied.is_empty and geom.intersects(occupied):
                before=geom.area
                geom=overlay.surfaces(overlay.difference(geom,occupied))
                # 同一处井梯已经手画，自动块剩下的边角不再另算一口井。
                if core and geom.area<.55*before:continue
            if blank:
                if not loose_unit(geom,whole,plan['out'],wells):continue
                plan.setdefault('notices',[]).append(f"底稿 {d['id']} {i} 号块图上没写字，靠外墙，先按 {role} 收了，请核用途")
            for q in sh.get_parts(geom):
                if q.geom_type!='Polygon' or q.area<.1 or q.buffer(-.09).is_empty:continue
                if q.area<.04*p.area and q.buffer(-.23).is_empty:continue
                name='B'+i+('_'+str(n) if len(sub)>1 else '')
                while name in names:name+='_'
                names.add(name)
                hall=guessed and ring(q,plan['out'],wells)
                if hall:halls.append(i)
                added.append((name,'circulation.corridor' if hall else role,q.simplify(.01),core))
                for j in ids:built.setdefault(j,[]).append(name)
    if halls:plan.setdefault('notices',[]).append(f"底稿 {d['id']} {'、'.join(dict.fromkeys(halls))} 号块细长、不靠外墙、贴着梯井，按走廊收了，是单元就在 use 里写明")
    fixed={n for i in roles for n in built.get(i,[])}
    try:
        added,gone=gather(added,fixed)
        for i,names_ in built.items():built[i]=list(dict.fromkeys(gone.get(n,n) for n in names_))
        if gone:plan.setdefault('gathered',{}).update(gone)
    except sh.errors.GEOSException:pass
    for name,role,q,core in added:
        plan['core' if core else 'rooms'][name]=(role,q)
        if core:plan['specs'][name]=dict(role=role,box=q)
    labels.update({k:v[0] for k,v in built.items()})
    plan['draft_names']={name for name,*_ in added}
    plan['guess_names']=plan['draft_names']-fixed
    plan['virtual']=[]
    for e in d.get('virtual',[]):
        a,b=e['between']
        line=paper.geometry(paper.matrix(c),sh.LineString(e['xy']))
        if not built.get(a) or not built.get(b):
            plan['virtual'].append((None,None,line))
            continue
        for x in built.get(a,[]):
            for y in built.get(b,[]):
                if x==y:continue
                pair=[(plan['rooms'].get(key) or plan['core'][key])[1] for key in (x,y)]
                for part in sh.get_parts(along(line,*pair)):
                    if part.geom_type=='LineString' and part.length>.01:plan['virtual'].append((x,y,part))

