"""从已准入的 GLB、原图和清单生成几何与配准候选。

python prepare.py [run目录] [pack目录]
python prepare.py fit 图名 u0,v0,u1,v1 [逆时针角度] [--run run] [--out pack]
go.py 可调 fit(name,box,angle,run=...,out=...)。返回新 drawing，旧编号保留。
坐标以左上为原点，右、下为正。affine 把转正图像素映到东、北米坐标。
无网格时可在 inputs.json 的 images[图名] 附带以下任一项。
dimension_chain 为含 start_px、end_px、length_m 的线段列表。
scale_bar 含 pixels、metres。比例分母 scale_denominator 须配原始 dpi。
"""
import argparse
import re
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
import json
import math
import sys
from time import perf_counter
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import shapely as sh
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage as nd

for parent in Path(__file__).resolve().parents:
    if (parent / 'repo/src/agent').is_dir():
        sys.path.insert(0, str(parent / 'repo'))
        break
def MeshObservation(*args,**kwargs):
    from src.agent.geometry.mesh_observation import MeshObservation as observation
    return observation(*args,**kwargs)

if __package__: from . import site_info
else: import site_info

JITTER = .199  # 米，平面简化及相邻截面合并容差
Z_CLUSTER = .18  # 米，成簇的顶点标高视为同一变化面
AXIS_DEG = 2.5  # 近水平、竖直边的拉直角度
SIDES = {'South': (0,-1,0), 'North': (0,1,0), 'West': (-1,0,0), 'East': (1,0,0)}


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def write(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False,separators=(',',':')), encoding='utf-8-sig')


def frame_for(mesh,north=0):
    axis = mesh.surface_direction_evidence()['candidates'][0]['area_weighted_direction_degrees']
    yaw = round((45-axis+north) % 90 - 45 - north, 5)
    yaw = round((yaw+180)%360-180,5)
    pts = np.vstack([v for _, v, _ in mesh._operation_parts(yaw, None)[0]])
    shift = -pts.min(axis=0)
    frame = dict(mesh_sha256=mesh.mesh_sha256, yaw_degrees=yaw, translation_m=shift.round(6).tolist(),
                 reason='按主墙轴线就近取北，包围盒最低点为 Z 零点，街面另核。',
                 source_refs=['mesh: GLB surface_direction_evidence and vertex bounds'])
    return frame, pts + shift


def snap_ring(ring):
    xy = np.array(ring.coords[:-1])
    for axis in (0, 1):
        d = np.abs(np.roll(xy, -1, axis=0)-xy)
        mask = (d[:,axis] < JITTER) & (d[:,axis] <= math.tan(math.radians(AXIS_DEG))*d[:,1-axis])
        runs=[]
        for start in np.flatnonzero(mask & ~np.roll(mask, 1)):
            ids = [start]
            while mask[ids[-1]]:
                ids.append((ids[-1]+1) % len(xy))
            runs.append((np.mean(xy[ids,axis]),ids))
        # Align separated collinear returns, e.g. the fronts of a row of columns.
        clusters=[]
        for value,ids in sorted(runs):
            if not clusters or value-clusters[-1][0][0]>=JITTER:
                clusters.append([])
            clusters[-1].append((value,ids))
        for cluster in clusters:
            target=np.median([value for value,_ in cluster])
            for _,ids in cluster:
                xy[ids,axis]=target
    return xy.round(3).tolist()


def resolve_north(pack,c,ws):
    # 声明不是原话；包括旧备料已算出的角度，也必须重新核原话。
    import authoring
    declared=authoring.user_crs(pack.get('said',[]))
    frame=pack.get('mesh_frame')
    cs=c.get('coordinate_system',{})
    old=pack.get('bearings') or {}
    if not declared:
        c.pop('coordinate_system',None)
        c['assumptions']=[a for a in c.get('assumptions',[]) if not re.search(
            r'EPSG\s*[:：]?\s*\d+|香港\s*1980|HK\s*1980',str(a),re.I)]
        pack['bearings']=bearings({},frame['yaw_degrees'] if frame else 0,dict(
            grid=old.get('grid'),source='用户未说明坐标系'))
        return
    cs=c['coordinate_system']=dict(cs,crs=declared)
    if not frame:
        if cs:c['warn'].add('坐标系缺网格参照')
        return
    old=pack.get('bearings') or {}
    grid=old.get('grid')
    if not grid and not old.get('true_deg'):
        path=Path(pack.get('mesh_path') or Path(pack.get('input_dir',ws/'run'))/'assets/input.glb')
        if path.is_file():grid=site_info.grid_origin(site_info.header(path))
    if grid and not old.get('grid'):
        pack['bearings']=dict(bearings({},frame['yaw_degrees'],dict(old,grid=grid)),**old)
    if not cs:return
    pack['bearings']=bearings({},frame['yaw_degrees'],dict(grid=grid,source='用户坐标系待网格核实'))
    crs=cs.get('crs')
    code=str(crs).strip().upper().removeprefix('EPSG:')
    angle=site_info.convergence(grid['east_m'],grid['north_m'],code) if grid and isinstance(crs,(str,int)) else None
    if angle is None:
        c['warn'].add('坐标系或网格原点无法核实')
        return
    crs='EPSG:'+code if code.isdigit() else code
    ref=dict(grid=grid,crs=crs,convergence_deg=round(angle,7),north_deg=angle,source='声明坐标系 '+crs)
    pack['bearings']=bearings({},frame['yaw_degrees'],ref)


def bearings(manifest, yaw, ref=None):
    ref=ref or site_info.reference(manifest,{})
    def angles(offset):
        return {s:round(offset+i*90,5)%360 for i,s in enumerate('NESW')}
    b=dict(ref,mesh_deg=angles(yaw),true_deg=None)
    if 'north_deg' in ref:
        offset=ref['north_deg']+yaw
        b['axis_deg']=round((offset+180)%360-180,5)
        b['candidate_deg' if ref.get('tentative') else 'true_deg']=angles(offset)
    return b


def cut_segments(mesh,frame,z,triangles):
    # 在两个顶点标高之间，每个相交三角形恰有两条跨面边。批量求交，无需逐面建档。
    if triangles is not None and not np.any(abs(triangles[:,:,2]-z)<=1e-8):
        above=triangles[:,:,2]>z
        i,j=np.nonzero(above!=np.roll(above,-1,axis=1))
        a=triangles[i,j]
        v=triangles[i,(j+1)%3]-a
        segments=(a[:,:2]+v[:,:2]*((z-a[:,2])/v[:,2])[:,None]).reshape(-1,2,2)
        return segments[np.linalg.norm(segments[:,0]-segments[:,1],axis=1)>1e-8]
    # 过顶点或共面时交给开发仓处理。
    from src.agent.geometry.mesh_section import section_mesh
    rows = section_mesh(mesh, height_m=z, yaw_degrees=frame['yaw_degrees'],
                        translation_m=frame['translation_m'])['segments']
    return [np.array(r['endpoints_xyz'])[:,:2] for r in rows]


def slice_at(mesh, frame, z, triangles=None):
    segments=cut_segments(mesh,frame,z,triangles)
    if not len(segments):
        return sh.Polygon()
    lines = sh.multilinestrings(segments)
    graph = sh.node(sh.set_precision(lines, .002))
    # Join only nearby dangling ends. Large open traces at terrain level stay unfilled.
    ends = sh.get_parts(graph.boundary)
    for i,p in enumerate(ends):
        if i+1 < len(ends):
            q = min(ends[i+1:],key=p.distance)
            if p.distance(q) < JITTER:
                graph = graph.union(sh.LineString([p,q]))
    area = sh.build_area(graph)
    pieces = []
    for p in sh.get_parts(area):
        if p.area < JITTER**2:
            continue
        q = p.simplify(JITTER)
        clean = sh.Polygon(snap_ring(q.exterior), [snap_ring(h) for h in q.interiors])
        pieces.append(clean.simplify(0) if clean.is_valid and not clean.is_empty else q)
    return sh.union_all(pieces)


def outlines(mesh, frame, pts):
    heights = np.unique(pts[:,2])
    groups = []
    for z in heights:
        if not groups or z-groups[-1][0] > Z_CLUSTER:
            groups.append([])
        groups[-1].append(z)
    breaks = [0.] + [float(np.median(g)) for g in groups[1:-1]] + [float(heights[-1])]
    sections, missing = [], []
    triangles=np.concatenate([(v+frame['translation_m'])[p.faces]
                              for p,v,_ in mesh._operation_parts(frame['yaw_degrees'],None)[0]])
    for lo, hi in zip(breaks, breaks[1:]):
        p = slice_at(mesh, frame, (lo+hi)/2,triangles)
        if p.is_empty:
            missing.append([round(lo,3),round(hi,3)])
        elif sections and sections[-1][1] == lo and sh.hausdorff_distance(
                sections[-1][2].boundary, p.boundary, densify=.25) < JITTER:
            sections[-1][1] = hi
        else:
            sections.append([lo,hi,p])
    ring = lambda r: np.round(r.coords[:-1],3).tolist()
    return [dict(id=i, z=[round(lo,3),round(hi,3)], bbox=list(p.bounds), area=round(p.area,2),
                 polygons=[dict(outer=ring(q.exterior), holes=[ring(h) for h in q.interiors])
                           for q in sh.get_parts(p)]) for i,(lo,hi,p) in enumerate(sections)], missing


def polygon(row):
    return sh.union_all([sh.Polygon(p['outer'],p['holes']) for p in row['polygons']])


def skew(gray):
    # Maximise concentration of both projections. Interpolate between bins.
    y,x=np.where(gray<212)
    if len(x)<60: return 0.
    step=max(1,len(x)//16000)
    x,y=x[::step].astype(float),y[::step].astype(float)
    w=(245.-gray[y.astype(int),x.astype(int)])**.6
    def score(a):
        k=np.tan(np.deg2rad(a))
        total=0.
        for v in (x+y*k,y-x*k):
            v=v-v.min()
            i=v.astype(int)
            t=v-i
            bins=np.bincount(i,w*(1-t),i.max()+2)+np.bincount(i+1,w*t)
            p=bins[:-1]+bins[1:]
            total+=np.sum(p**3)
        return total
    coarse=np.arange(-6,6.01,.3).round(2)
    peak=max(coarse,key=score)
    fine=np.arange(peak-.3,peak+.301,.025).round(3)
    best=max(fine,key=score)
    return float(best) if score(best)>1.01*score(0) else 0.

def components(gray):
    ink=gray<min(225,np.median(gray)-20)
    groups,_=nd.label(nd.maximum_filter(ink,3),np.ones((3,3)))
    blocks=[]
    for j,(y,x) in enumerate(nd.find_objects(groups),1):
        w,h=x.stop-x.start,y.stop-y.start
        if min(w,h)<max(12,.095*min(gray.shape)) or w*h<.018*gray.size: continue
        part=ink[y,x] & (groups[y,x]==j)
        if part.mean()>.72: continue
        # A frame around a page has little connected ink in the middle.
        inner=part[h//6:-h//6,w//6:-w//6]
        if not inner.any() and part.mean()<.04 and np.median(gray)>240 and w*h>.62*gray.size and ink[y,x].mean()>part.mean()*2: continue
        blocks.append((x.start,y.start,x.stop-1,y.stop-1))
    return blocks

def overlaps(a,b):
    return max(0,min(a[2],b[2])-max(a[0],b[0]))*max(0,min(a[3],b[3])-max(a[1],b[1]))

def turn(box,size,angle):
    x,y,X,Y=box
    center=np.asarray(size)/2
    t=np.deg2rad(angle)
    c,s=np.cos(t),np.sin(t)
    xy=(np.array([[x,y],[x,Y],[X,y],[X,Y]])-center)@[[c,-s],[s,c]]+center
    return np.rint(np.clip([*xy.min(0),*xy.max(0)],0,np.tile(size,2)-1)).astype(int).tolist()

def deskew(im,angle):
    return im.rotate(angle,resample=Image.Resampling.BILINEAR,fillcolor='white') if angle else im

def line_groups(p,threshold,gap):
    ids=np.flatnonzero(p>threshold)
    return np.split(ids,np.where(np.diff(ids)>gap)[0]+1) if len(ids) else []

def ruled(g):
    # Count separated full-length rules. Test regular spacing to avoid wall bundles.
    counts=[]
    for a in (g,g.T):
        p=(a<219).mean(1)
        runs=line_groups(p,.61,max(2,len(p)*.009))
        centers=np.array([r.mean() for r in runs])
        d=np.diff(centers)
        regular=len(d)>=4 and np.mean(abs(d-np.median(d))<.24*np.median(d))>.55
        counts.append((len(runs),regular))
    return max([n for (n,regular),(m,_) in (counts,counts[::-1]) if regular and m>=2]+[0])

def trim(g,box):
    # Sparse callouts, dimension extensions and isolated border lines.
    x,y,X,Y=box
    a=g[y:Y+1,x:X+1]
    def edges(img):
        p=(img<210).mean(1)
        good=np.flatnonzero(p>=max(.015,p.max()*.055))
        if len(good)<2 or np.ptp(good)<.72*len(p):
            return 0,len(p)-1
        def outer(q,start):
            # Prefer a bundle of parallel wall strokes over single dimension lines.
            runs=line_groups(q[:round(.22*len(q))],.39,max(3,round(.005*len(q))))
            thick=[r for r in runs if len(r)>=3 and len(r)<.03*len(q)]
            if p.mean()<.27 and thick and (len(runs)>1 or thick[0][0]-start<.035*len(q)
                    or (len(thick[0])>=5 and q[thick[0]].max()>.6 and np.median(q[:thick[0][0]])<.015)):
                r=thick[0]
                # 拉通的尺寸线、街对面的柱列和主图之间通常有白带。
                for nxt in thick[1:]:
                    gap=q[r[-1]+1:nxt[0]]
                    if len(gap) and (np.mean(gap<.008)>.4 or (
                        len(nxt)>1.5*len(r) and q[nxt].max()>q[r].max()+.18 and np.median(q[:nxt[0]])<.01)):
                        r=nxt
                # 退台图的次外圈往往更长，不能把它当外框。
                if r is thick[0] and r[0]-start>.06*len(q) and q[start:r[0]].max()>.25 and q[r].max()<.6 and np.median(q[start:r[0]])>.008:return int(start)
                return int(np.median(r))
            return int(start)
        return outer(p,good[0]),len(p)-1-outer(p[::-1],len(p)-1-good[-1])
    l,r=edges(a.T)
    t,b=edges(a)
    return [x+l,y+t,x+r,y+b]

def locate(im):
    small=im.convert('L')
    small.thumbnail((1560,1560))
    gray=np.asarray(small)
    scale=np.tile(np.divide(im.size,small.size),2)
    tables,plans=[],[]
    for rect in sorted(components(gray),key=lambda b:-overlaps(b,b)):
        x,y,X,Y=rect
        a=gray[y:Y+1,x:X+1]
        angle=skew(a)
        source=np.rint(np.multiply(rect,scale)).astype(int).tolist()
        flat=np.asarray(deskew(Image.fromarray(a),angle))
        rules=ruled(flat)
        nested=any(overlaps(source,b)>.98*overlaps(source,source) for b,_ in plans)
        if rules>=(9 if nested else 6):
            tables.append(source)
            continue
        if any(overlaps(source,b)>.93*overlaps(source,source) for b,_ in plans): continue
        # Count enclosed voids and long strokes. Keep open sketches with long runs.
        mask=nd.maximum_filter(flat<222,3)
        areas=np.bincount(nd.label(~mask)[0].ravel())[1:]
        closed=np.count_nonzero((areas>mask.size*.001)&(areas<mask.size*.85))
        spans=[np.max(v.mean(0)) for v in (mask,mask.T)]
        if (closed or max(spans)>.35) and a.min()<200:
            plans.append((source,angle))
    # 图中断开的墙线会把同一张平面分成上下两半，重叠的外接框并回去。
    merged=[]
    for box,angle in plans:
        a,b,A,B=box
        hit=False
        for i,(prev,tilt) in enumerate(merged):
            share=overlaps(prev,box)/overlaps(box,box)
            if share<.035:continue
            if share<.65 and overlaps(box,box)>.35*overlaps(prev,prev):
                u,v,U,V=prev
                merged[i]=([min(u,a),min(v,b),max(U,A),max(V,B)],(angle+tilt)/2)
            hit=True
            break
        if not hit:merged.append((box,angle))
    return merged,tables

def camera(bounds,side,limit):
    lo,hi = np.array(bounds)
    axis = 0 if side in ('North','South') else 1
    w,h = (hi-lo)[[axis,2]]
    scale = (limit-88)/max(w,h)
    size = [round(v*scale)+88 for v in (w,h)]
    sign = 1 if side in ('South','East') else -1
    center = (hi+lo)/2
    def pixel(x,z):
        return size[0]/2+sign*scale*(x-center[axis]), size[1]/2-scale*(z-center[2])
    return center,axis,size,scale,pixel


def opaque_view(mesh,frame,side,target,axis,size,scale):
    """仅需颜色。正交投影用深度缓存，不导出逐像素世界坐标、面号及查询文件。"""
    from src.agent.geometry.mesh_observation import _BACKGROUND, _apply_linear_rgb_factor
    w,h=size
    depth=np.full((h,w),-np.inf)
    colors=np.empty((h,w,3),dtype=np.uint8)
    colors[:]=_BACKGROUND
    sign=1 if side in ('South','East') else -1
    normal=SIDES[side][1-axis]
    px=((np.arange(w)+.5)/w-.5)*(w/scale)
    py=(.5-(np.arange(h)+.5)/h)*(h/scale)
    fragments=[]
    for part,vertices,_ in sorted(mesh._operation_parts(frame['yaw_degrees'],None)[0],key=lambda t:t[0].alpha_mode=='BLEND'):
        xyz=vertices[part.faces]-target
        x=xyz[:,:,axis]*sign
        y=xyz[:,:,2]
        z=xyz[:,:,1-axis]*normal
        den=(y[:,1]-y[:,2])*(x[:,0]-x[:,2])+(x[:,2]-x[:,1])*(y[:,0]-y[:,2])
        l,r=np.ceil(x.min(1)*scale+w/2-.5-1e-9),np.floor(x.max(1)*scale+w/2-.5+1e-9)
        t,b=np.ceil(-y.max(1)*scale+h/2-.5-1e-9),np.floor(-y.min(1)*scale+h/2-.5+1e-9)
        bounds=np.column_stack([l,r+1,t,b+1]).astype(int)
        ids=np.flatnonzero((l<=r)&(t<=b)&(abs(den)>1e-14))
        if not len(ids):continue
        texture=np.asarray(part.texture)
        uv=part.uv[part.faces]
        # 基色因子逐通道独立。对 8 位样本查表，沿用开发仓的线性光转换。
        lut=_apply_linear_rgb_factor(np.repeat(np.arange(256)[:,None],3,axis=1),part.base_color_factor)
        for i in ids:
            a,A,b0,B=bounds[i]
            a,A,b0,B=max(0,a),min(w,A),max(0,b0),min(h,B)
            if a>=A or b0>=B: continue
            current=depth[b0:B,a:A]
            if current.min()>z[i].max():continue
            u,v=x[i],y[i]
            dx=px[a:A]-u[2]
            dy=py[b0:B,None]-v[2]
            p=((v[1]-v[2])*dx+(u[2]-u[1])*dy)/den[i]
            q=((v[2]-v[0])*dx+(u[0]-u[2])*dy)/den[i]
            r0=1-p-q
            d=p*z[i,0]+q*z[i,1]+r0*z[i,2]
            take=(p>=-1e-10)&(q>=-1e-10)&(r0>=-1e-10)&(d>current)
            if not take.any():continue
            tex=p[take,None]*uv[i,0]+q[take,None]*uv[i,1]+r0[take,None]*uv[i,2]
            tx=((tex[:,0]%1)*texture.shape[1]).astype(int)%texture.shape[1]
            ty=(((1-tex[:,1])%1)*texture.shape[0]).astype(int)%texture.shape[0]
            rgb=lut[texture[ty,tx,:3],[0,1,2]]
            if part.alpha_mode!='BLEND':
                current[take]=d[take]
                colors[b0:B,a:A][take]=rgb
                continue
            opacity=texture[ty,tx,3].astype('f')*(part.alpha_factor/255)
            live=opacity>0
            if live.any():
                yy,xx=np.nonzero(take)
                fragments.append((((yy+b0)*w+xx+a)[live].astype('i'),d[take][live],rgb[live],opacity[live]))
    if fragments:
        # 同一像素按深度从远到近覆盖，透明孔不写入深度。
        ix,z,rgb,alpha=map(np.concatenate,zip(*fragments))
        order=np.lexsort((z,ix))
        ix,z,rgb,alpha=(a[order] for a in (ix,z,rgb,alpha))
        start=np.flatnonzero(np.r_[True,np.diff(ix)!=0])
        stop=np.r_[start[1:],len(ix)]
        flat=colors.reshape(-1,3)
        while len(start):
            sel=ix[start]
            opacity=alpha[start,None]
            flat[sel]=np.rint(rgb[start]*opacity+flat[sel]*(1-opacity))
            start+=1
            live=start<stop
            start,stop=start[live],stop[live]
    return Image.fromarray(colors)


def render(mesh, frame, bounds, side, out, limit=1600):
    center,axis,size,scale,pixel = camera(bounds,side,limit)
    target = center-frame['translation_m']
    return opaque_view(mesh,frame,side,target,axis,size,scale)

def ruler(im,bounds,side,angles=None):
    _,axis,size,scale,pixel=camera(bounds,side,max(im.size))
    im=im.copy()
    draw = ImageDraw.Draw(im,'RGBA')
    font = ImageFont.load_default(size=15)
    def label(x,y,t):
        draw.text((x,y),t,font=font,fill='#002f49',anchor='mm',stroke_width=2,stroke_fill='white')
    step = max(1,math.ceil(10/scale))
    for dim in (axis,2):
        widest = max(len(str(math.floor(bounds[1][dim]))),len(str(math.ceil(bounds[0][dim]))))
        room = 9*widest+8 if dim==axis else 22
        every = next((k for k in (1,2,5,10,20,50,100) if k%step==0 and k*scale>=room),step*5)
        for v in range(math.ceil(bounds[0][dim]), math.floor(bounds[1][dim])+1, step):
            x,y = pixel(v,v)
            color = (0,166,213,150 if v%(step*5)==0 else 43)
            draw.line((x,29,x,size[1]-26) if dim==axis else (24,y,size[0]-24,y),fill=color)
            if not v%every:
                if dim==axis:
                    label(x,size[1]-14,str(v))
                else:
                    label(16,y,str(v))
    if angles:
        az=(angles.get('true_deg') or angles.get('candidate_deg') or {}).get(side[0])
        side+=('   true azimuth unknown' if az is None else f"   true {az:.3f} deg"+(' ?' if angles.get('tentative') else ''))
    label(size[0]/2,14,f"{side}   {'XY'[axis]} / Z (m)")
    return im

import paper

def grid(pic,box,scale):
    """米格。数字写在四边的白带上，底图是什么颜色都看得清；越密读得越准，放得下就每米都标。"""
    x,y,X,Y=box
    font=ImageFont.load_default(size=17)
    draw=ImageDraw.Draw(pic,'RGBA')
    w,h=pic.size
    for band in ((0,0,w,44),(0,h-44,w,h),(0,0,44,h),(w-44,0,w,h)):draw.rectangle(band,fill='white')
    step=max(1,math.ceil(12/scale))
    every=next((k for k in (1,2,5,10,20,50,100) if k%step==0 and k*scale>=24),step*5)
    for dim,(lo,hi) in enumerate(((x,X),(y,Y))):
        for v in range(math.ceil(lo/step)*step,math.floor(hi)+1,step):
            p=45+((v-x) if not dim else (Y-v))*scale
            draw.line((p,45,p,h-45) if not dim else (45,p,w-45,p),fill=(0,130,190,190 if v%5==0 else 110),width=2 if v%5==0 and scale>=25 else 1)
            if v%every==0:
                for pt in ([(p,24),(p,h-24)] if not dim else [(22,p),(w-22,p)]):
                    draw.text(pt,str(v),font=font,anchor='mm',fill='#003a55',stroke_width=.6,stroke_fill='#003a55')

def plot(im,c,box,limit=1460):
    x,y,X,Y=box
    scale=(limit-90)/max(X-x,Y-y)
    size=(round((X-x)*scale)+90,round((Y-y)*scale)+90)
    screen=np.array([[scale,0,45-x*scale],[0,-scale,45+Y*scale],[0,0,1]])
    inv=np.linalg.inv(screen@np.vstack([c['affine'],[0,0,1]]))
    rgb=im if im.mode=='RGB' else im.convert('RGB')
    pic=rgb.transform(size,Image.Transform.AFFINE,inv[:2].flatten(),Image.Resampling.BICUBIC,fillcolor='white')
    grid(pic,box,scale)
    return pic


def templates(rows):
    # Normalise once, reuse for every block. Keep even short sections and small parts.
    parts=[]
    for row in rows:
        for j,poly in enumerate(row['polygons']):
            shape=sh.Polygon(poly['outer'],poly['holes'])
            if shape.area<=0: continue
            a,b,A,B=shape.bounds
            ring=shape.exterior
            pts=sh.get_coordinates(sh.line_interpolate_point(ring,np.linspace(0,1,320,endpoint=False),normalized=True))
            parts.append((row['id'],j,shape.bounds,shape.area,np.ptp(row['z']),(pts-[a,b])/[A-a,B-b]-.5))
    return parts

def orient(angle):
    c,s=round(math.cos(math.radians(angle))),round(math.sin(math.radians(angle)))
    return np.array([[c,-s],[s,c]])@np.diag([1,-1])

def mapping(rect,bounds,rot):
    size=np.subtract(rect[2:],rect[:2])
    dims=np.subtract(bounds[2:],bounds[:2])
    mat=np.diag(dims/(abs(rot)@size))@rot
    offset=(np.add(bounds[:2],bounds[2:])-mat@np.add(rect[:2],rect[2:]))/2
    return np.column_stack([mat,offset]).round(9).tolist()

def register(gray,box,parts,hint=None,unit=.05):
    x,y,X,Y=box
    size=np.array([X-x,Y-y])
    angles=range(0,360,90)
    if not parts:
        choices=[]
        for angle in angles:
            rot=orient(angle)
            bounds=[0.,0.,*(abs(rot)@size*unit)]
            choices.append(dict(rotation=angle,fit=0,box=bounds,affine=mapping(box,bounds,rot)))
        choices.sort(key=lambda c:c['rotation']!=(hint or 0))
        return choices,[]
    ink=gray[y:Y+1,x:X+1]<200
    if not ink.any(): raise ValueError('框内没有可配准墨线')
    dist=nd.distance_transform_edt(~ink)
    pts=np.stack([p[-1] for p in parts])
    dims=np.array([np.subtract(p[2][2:],p[2][:2]) for p in parts])
    areas,heights=np.array([p[3:5] for p in parts]).T
    prior=np.minimum(1,areas/(.1*areas.max()))**.65*np.minimum(1,heights/.4)**.5
    trials=[]
    choices=[]
    for angle in angles:
        rot=orient(angle)
        scale=dims/(abs(rot)@size)
        pixels=(pts@rot+.5)*size
        gap=nd.map_coordinates(dist,pixels.transpose(2,0,1)[::-1],order=1,mode='nearest')
        mean_scale=scale.mean(1)
        support=(gap<np.maximum(2,.22/mean_scale)[:,None]).mean(1)
        fit=support*(scale.min(1)/scale.max(1))**2
        residual=np.percentile(gap,[50,90],axis=1)*mean_scale
        # A tiny roof vent can fit nearly any drawing after rescaling.
        rank=prior*(fit+.012*np.log1p(heights)-.04*np.minimum(3,residual[1]))
        i=int(rank.argmax())
        ref,j,bounds,*_=parts[i]
        trials.append(np.column_stack([fit,residual.T]).round(3).tolist())
        choices.append(dict(rotation=angle,fit=round(float(fit[i]),3),
            score=round(float(rank[i]),4),outline=ref,part=j,piece=list(bounds),box=list(bounds),
            residual_m=residual[:,i].round(3).tolist(),affine=mapping(box,bounds,rot)))
    choices.sort(key=lambda c:(hint is not None and c['rotation']!=hint,-c['score']))
    # 正反难分时先给未倒置的版本，仍要求核对朝向。
    top=choices[0]
    peers=[c for c in choices if top['score']-c['score']<=.015
           and (hint is None or c['rotation']==hint)]
    preferred=min(peers,key=lambda c:(c['rotation']!=0,-c['score']))
    choices.remove(preferred)
    choices.insert(0,preferred)
    for c in choices:
        c['ambiguous']=any((k['rotation']==(c['rotation']+180)%360)
                           and abs(k['score']-c['score'])<.04 for k in choices)
    return choices,trials

def runs(gray,box,threshold):
    x,y,X,Y=box
    dark=gray[y:Y+1,x:X+1]<threshold
    strokes=[]
    for d,ink in enumerate((dark.T,dark)):
        line=nd.minimum_filter1d(ink,7,axis=1,mode='constant')
        for u,v in nd.find_objects(nd.label(line)[0]):
            mid=(u.start+u.stop-1)/2
            strokes.append((d,u.stop-u.start,mid,v.start-3,v.stop+2))
    return strokes

def walls(strokes,box,aff):
    a=np.array(aff)
    result=[]
    for d,w,mid,lo,hi in strokes:
        axis=int(a[0,d]==0)
        if w*abs(a[axis,d])>.5 or (hi-lo)*abs(a[1-axis,1-d])<1.5: continue
        pts=np.array([[mid,t][::1-2*d] for t in (lo,hi)])
        xy=(pts+box[:2])@a[:,:2].T+a[:,2]
        result.append([axis,round(xy[0,axis],3),*sorted(xy[:,1-axis].round(3))])
    return result

def emit(out,pack,name,short,im,source,tilt,parts,hint=None,manual=False,unit=None,flat=None):
    pic=deskew(im,tilt)
    gray=np.asarray(pic.convert('L'))
    rect=flat.copy() if flat else turn(source,im.size,tilt)
    if not manual:
        # 略斜且断开的外墙可能刚好在连通框外。仅接回横跨大半图幅的长墙。
        for axis,g in enumerate((gray.T,gray)):
            lo,hi=rect[axis],rect[axis+2]
            pad=round(.025*(hi-lo))
            offset=max(0,lo-pad)
            line=(g[offset:hi+pad,rect[1-axis]:rect[3-axis]]<185).mean(1)
            hits=np.flatnonzero(line>.72)+offset
            # 均匀的灰色页边不作墙束。
            if len(hits):hits=hits[g[hits,rect[1-axis]:rect[3-axis]].std(1)>9]
            if len(hits)>2 and line.mean()<.31:
                rect[axis]=min(int(hits.min()),lo)
                rect[axis+2]=max(int(hits.max()),hi)
    box=rect if manual else trim(gray,rect)
    if flat and overlaps(box,box)<.76*overlaps(rect,rect):box=rect
    if not manual:
        # 去除均匀深色页边。灰底的整行墨色会使截面误贴在广告条上。
        for axis,img in enumerate((gray.T,gray)):
            lo,hi=box[axis],box[axis+2]
            patch=img[lo:hi,box[1-axis]:box[3-axis]]
            if len(patch)<10:continue
            mask=(patch.std(1)<5)&(patch.mean(1)<185)
            indices=np.flatnonzero(~mask)
            if not len(indices) or np.ptp(indices)<.8*len(patch):continue
            if indices[0]>2:box[axis]+=int(indices[0])
            if len(patch)-indices[-1]>3:box[axis+2]=lo+int(indices[-1])+1
    if min(box[2]-box[0],box[3]-box[1])<2: raise ValueError('框太窄，请扩大')
    if parts and not np.any(gray[box[1]:box[3]+1,box[0]:box[2]+1]<200) and not manual:
        # 浅线经过转正插值后可能失去对比度。
        return None
    choices,trials=register(gray,box,parts,hint,unit or .05)
    if parts and not manual:
        # 尺寸链外侧的文字、轴号会加大连通框。只有更贴截面才改框。
        crop=pic.crop(box)
        crop.thumbnail((720,720))
        chroma=np.ptp(np.asarray(crop),axis=2)
        candidate=box
        if (chroma>30).mean()<.05:
            candidate=paper.wall_bounds(gray,box)
        elif (chroma>70).mean()>.18 and choices[0]['fit']<.58:
            colors=chroma>35
            limits=[]
            for a in (colors.T,colors):
                hits=np.flatnonzero(a.mean(1)>.16)
                if not len(hits) or np.ptp(hits)<.65*len(a):break
                limits.append((max(0,hits[0]-3)/len(a),min(len(a),hits[-1]+4)/len(a)))
            if len(limits)==2:
                candidate=np.rint(np.tile(box[:2],2)+np.array(limits).T.ravel()*np.tile(np.subtract(box[2:],box[:2]),2)).astype(int).tolist()
        if candidate!=box and np.any(gray[candidate[1]:candidate[3],candidate[0]:candidate[2]]<200):
            alt,stats=register(gray,candidate,parts)
            if alt[0]['score']>choices[0]['score'] and alt[0]['fit']>=choices[0]['fit']-.025:
                box,choices,trials=candidate,alt,stats
        adjusted=refine(gray,box,parts,choices)
        if adjusted!=box:
            other,stats=register(gray,adjusted,parts)
            if other[0]['score']>=choices[0]['score']-.01 and other[0]['residual_m'][1]<=choices[0]['residual_m'][1]:
                box,choices,trials=adjusted,other,stats
    frame_review=None
    if parts and not manual:
        box,choices,trials,frame_review=verify_frame(gray,box,parts,choices,trials,hint)
    d=dict(id=short,image=name,file=short+'.webp',source_px=source,tilt=tilt,bbox_px=box,
           candidates=choices,manual=manual)
    if trials:
        d['trials']=trials
        best=choices[0]
        sx,sy=np.linalg.norm(paper.matrix(best)[:2,:2],axis=0)
        if min(sx,sy)<.88*max(sx,sy):d['frame_review']='横纵比例不合'
        elif best['fit']<.54 or best['residual_m'][1]>.75:d['frame_review']='外墙不贴截面'
    else:
        d.update(m_per_px=unit or .05,provisional=unit is None)
        if unit is None:d['frame_review']='缺尺度'
    if frame_review:d['frame_review']='；'.join(filter(None,[d.get('frame_review'),frame_review]))
    import blocks
    with ThreadPoolExecutor(1) as worker:
        ocr=worker.submit(blocks.room_text,pic,box,out)
        pic.save(out/d['file'],quality=92,method=3)
        try:
            blocks.survey(pic,pack,d,ocr)
        except (ValueError,IndexError,sh.errors.GEOSException) as e:
            d['block_warning']=str(e)
    if trials:
        c=choices[0]
        c['shell_m']=pack['outlines'][c['outline']]['polygons'][c['part']]['outer']
    d['paper']=paper.frame(d)
    import public
    public.preview(pic,d)
    d['focus']=paper.focus(pic,d)
    d['zooms']=paper.zooms(pic,d)
    view=plot(pic,d['paper'],d['paper']['box'],limit=1590)
    paper.paint(view,d['paper'],d)
    view.save(out/f'{short}-1.jpg',quality=90,subsampling=0)
    dark=runs(gray,box,128)
    faint=None
    evidence=dict(shell_px=[],shell_m=[])
    if trials:
        # 外缘墨迹供街面和缺角复核。
        x,y,X,Y=box
        ink=gray[y:Y+1,x:X+1]<200
        edge=[]
        for axis,a in enumerate((ink.T,ink)):
            for i in np.linspace(0,len(a)-1,96,dtype=int):
                hits=np.flatnonzero(a[i])
                if hits.size:
                    edge.extend([[i,int(t)][::1-2*axis] for t in (hits[0],hits[-1])])
        best=max(choices,key=lambda c:c['score'])
        ring=pack['outlines'][best['outline']]['polygons'][best['part']]['outer']
        evidence=dict(shell_px=(np.array(edge)+[x,y]).tolist() if edge else [],shell_m=ring)
    for i,c in enumerate(choices,1):
        c.update(evidence)
        c['walls']=walls(dark,box,c['affine'])
        if len(c['walls'])<10:
            if faint is None: faint=runs(gray,box,190)
            c['strokes']=walls(faint,box,c['affine'])
        c['up']=paper.up(c)
    pack['drawings'].append(d)
    return d


def frame_search(gray,box,parts,base=None):
    # Bounded beam; acceptance below uses all sections at original resolution.
    if base is not None:
        old=np.sort(np.subtract(base[2:],base[:2])); parts=[p for p in parts if (np.sort(np.subtract(p[2][2:],p[2][:2]))>=.80*old).all()]
    areas=np.array([p[3]*min(1,p[4]) for p in parts]); ids=np.argsort(areas)[-12:]; parts=[parts[i] for i in ids]
    size=np.subtract(box[2:],box[:2]); low=np.maximum(0,np.array(box[:2])-.36*size).astype(int); high=np.minimum(np.array(gray.shape[::-1])-1,np.array(box[2:])+.36*size).astype(int)
    scale=min(1,850/max(high-low)); a=Image.fromarray(gray[low[1]:high[1]+1,low[0]:high[0]+1]); a=a.resize(tuple(np.maximum(2,np.rint(np.array(a.size)*scale).astype(int))),Image.Resampling.BOX)
    dist=nd.distance_transform_edt(np.asarray(a)>=200)/scale
    dims=np.array([np.subtract(p[2][2:],p[2][:2]) for p in parts]); areas,heights=np.array([p[3:5] for p in parts]).T
    prior=np.minimum(1,areas/(.1*areas.max()))**.65*np.minimum(1,heights/.4)**.5
    uv=np.concatenate([np.stack([p[-1][::4] for p in parts])@orient(angle)+.5 for angle in range(0,360,90)])
    dims=np.concatenate([dims[:,::(-1 if angle%180 else 1)] for angle in range(0,360,90)])
    prior=np.tile(prior,4); heights=np.tile(heights,4)
    def scores(boxes):
        spans=boxes[:,2:]-boxes[:,:2]
        scales=dims[None,:,:]/spans[:,None,:]
        pts=(boxes[:,None,None,:2]-low+uv[None,:,:,:]*spans[:,None,None,:])*scale
        gap=nd.map_coordinates(dist,pts.reshape(-1,2).T[::-1],order=1,mode='nearest').reshape(len(boxes),len(uv),-1)
        ms=scales.mean(2); support=(gap<np.maximum(2,.22/ms)[:,:,None]).mean(2)
        fit=support*(scales.min(2)/scales.max(2))**2
        res=np.percentile(gap,90,axis=2)*ms
        rank=prior*(fit+.012*np.log1p(heights)-.04*np.minimum(3,res))
        return rank.max(1)
    ink=gray[box[1]:box[3]+1,box[0]:box[2]+1]<125
    protected=[]
    for y,x in nd.find_objects(nd.label(nd.maximum_filter(nd.minimum_filter(ink,3),5))[0]):
        w,h=x.stop-x.start,y.stop-y.start
        if w>.08*size[0] and h>.04*size[1] or w>.04*size[0] and h>.08*size[1]:protected.append([x.start+box[0],y.start+box[1],x.stop+box[0]-1,y.stop+box[1]-1])
    fixed=[]
    for axis,img in enumerate((gray.T,gray)):
        for side in (axis,axis+2):
            pos=box[side]; pad=max(3,round(.015*size[axis])); patch=img[max(0,pos-pad):pos+pad+1,box[1-axis]:box[3-axis]]
            if any(s.stop-s.start>=2 for s, in nd.find_objects(nd.label((patch<185).mean(1)>.4)[0])):fixed.append(side)
    beam=np.array([box],float)
    for step in (.012,):
        for _ in range(2):
            for edge in range(4):
                positions=np.arange(max(low[edge%2],box[edge]-.35*size[edge%2]),min(high[edge%2],box[edge]+.35*size[edge%2])+1,max(1,step*size[edge%2]))
                boxes=np.repeat(beam,len(positions)+1,axis=0); boxes[:,edge]=np.tile(np.r_[beam[0,edge],positions],len(beam))
                spans=boxes[:,2:]-boxes[:,:2]; boxes=boxes[((spans>.65*size)&(spans<1.4*size)).all(1)]
                for p in protected:
                    boxes=boxes[(boxes[:,:2]<=np.array(p[:2])+.015*size).all(1)&(boxes[:,2:]>=np.array(p[2:])-.015*size).all(1)]
                for side in fixed:
                    boxes=boxes[boxes[:,side]<=box[side]+.015*size[side%2]] if side<2 else boxes[boxes[:,side]>=box[side]-.015*size[side%2]]
                if not len(boxes):continue
                s=scores(boxes); order=np.argsort(s)[::-1]; keep=[]
                for i in order:
                    if all(np.max(abs((boxes[i]-boxes[j])/np.tile(size,2)))>.018 for j in keep):keep.append(i)
                    if len(keep)>=3:break
                beam=np.vstack([boxes[keep],box])
    return [np.rint(b).astype(int).tolist() for b in beam[:-1]]

def verify_frame(gray,box,parts,choices,trials,hint=None):
    result=verify_local_frame(gray,box,parts,choices,trials,hint)
    if result[0]!=box or not parts or choices[0]['fit']>=.86:return result
    c=choices[0]
    scales=np.linalg.norm(paper.matrix(c)[:2,:2],axis=0)
    if c['fit']>.75 and c['residual_m'][1]<.25 and max(scales)<1.07*min(scales):return result
    size=np.subtract(box[2:],box[:2])
    candidates=frame_search(gray,box,parts,choices[0]['piece'])
    candidates.extend([paper.wall_bounds(gray,box),trim(gray,box)])
    structural=[]
    ink=gray[box[1]:box[3]+1,box[0]:box[2]+1]<100
    for y,x in nd.find_objects(nd.label(nd.maximum_filter(nd.minimum_filter(ink,2),3))[0]):
        if x.stop-x.start>.05*size[0] and y.stop-y.start>.05*size[1]:
            structural.append([x.start+box[0],y.start+box[1],x.stop+box[0]-1,y.stop+box[1]-1])
    best=None
    for candidate_index,candidate in enumerate(candidates):
        # Leave small differences, including unrelated sides, alone.
        candidate=[int(a if abs(b-a)<.03*size[i%2] else b) for i,(a,b) in enumerate(zip(box,candidate))]
        if candidate==box:continue
        # Two new exterior sides can be a page border surrounding the plan.
        # Their shared corner alone is insufficient architectural evidence.
        if sum((b-a)*(1 if i<2 else -1)<0 for i,(a,b) in enumerate(zip(box,candidate)))>1:continue
        supported=True
        for edge,(a,b) in enumerate(zip(box,candidate)):
            if (b-a)*(1 if edge<2 else -1)>=0:continue
            patch=(gray.T if edge%2==0 else gray)[min(a,b):max(a,b),candidate[1-edge%2]:candidate[3-edge%2]]
            spans=[(x.stop-x.start,y.stop-y.start) for y,x in nd.find_objects(nd.label(patch<140,np.ones((3,3)))[0])
                   if (y.stop>=len(patch)-3 if edge<2 else y.start<=3)]
            if not any(w>.08*size[1-edge%2] and h>.04*size[edge%2] or w>.04*size[1-edge%2] and h>.08*size[edge%2] for w,h in spans):supported=False
        if not supported:continue
        alt,stats=register(gray,candidate,parts,hint)
        adjusted=refine(gray,candidate,parts,alt)
        adjusted=[int(np.clip(v,box[i]-.02*size[i%2],box[i]+.02*size[i%2]))
                  if candidate[i]==box[i] else v for i,v in enumerate(adjusted)]
        for proposed in (candidate,adjusted):
            dense=[]
            for i in range(4):
                if (proposed[i]-box[i])*(1 if i<2 else -1)<=.02*size[i%2]:continue
                patch=(gray.T if i%2==0 else gray)[min(proposed[i],box[i]):max(proposed[i],box[i]),box[1-i%2]:box[3-i%2]]
                if (patch<100).mean()>.08:dense.append(i)
            if any(any((proposed[i]>p[i]+3 and proposed[i]<p[i+2]-3) if i<2 else
                       (proposed[i]<p[i]-3 and proposed[i]>p[i-2]+3)
                       for i in dense)
                   for p in structural):continue
            new,trial=register(gray,proposed,parts,hint)
            c=new[0]; old=choices[0]
            area=next(p[3] for p in parts if p[:2]==(c['outline'],c['part']))
            if area<.4*max(p[3] for p in parts):continue
            if (c['score']>old['score']+.055 and c['fit']>old['fit']+.04
                    and c['fit']>=(.68 if candidate_index>=len(candidates)-2 else .80)
                    and c['residual_m'][1]<min(.9,old['residual_m'][1]+.15)):
                if best is None or c['score']>best[1][0]['score']:best=(proposed,new,trial,None)
    if best:return best
    reason='多边候选未获截面充分支持，保留原框；请核凸出部分、标题及尺寸带'
    return box,choices,trials,'；'.join(filter(None,[result[3],reason]))


def verify_local_frame(gray,box,parts,choices,trials,hint=None):
    """新证据不充分时完整保留原框、配准与候选顺序。手工框和无网格不调用。"""
    proposal=paper.margin_frame(gray,box)
    kind='页边'
    if proposal is None:
        proposal=paper.column_frame(gray,box)
        kind='柱列'
    if proposal is None:return box,choices,trials,None
    candidate,reason=proposal
    where='、'.join(f'{"左上右下"[i]}边 {box[i]}→{candidate[i]}px'
                   for i in range(4) if candidate[i]!=box[i])
    if reason:return box,choices,trials,reason+'（'+where+'）'
    alt,stats=register(gray,candidate,parts,hint)
    old,new=choices[0],alt[0]
    scales=np.linalg.norm(paper.matrix(new)[:2,:2],axis=0)
    # 墨线支持、尺度一致性须同时成立；灰页边本来就能提供假墨线支持，
    # 容许移除它后微小的分数波动。柱列补回则必须显著改善。
    gain=.02 if kind=='柱列' else -.01
    fit_gain=.025 if kind=='柱列' else -.015
    if (new['score']>=old['score']+gain and new['fit']>=old['fit']+fit_gain
            and min(scales)>.88*max(scales) and new['residual_m'][1]<=max(.75,old['residual_m'][1])):
        return candidate,alt,stats,None
    return box,choices,trials,kind+'证据与截面配准不一致，保留原框（'+where+'）'


def refine(gray,rect,parts,choices):
    # Recheck the four sides independently near the detected wall bundles.
    c=choices[0]
    pts=next(p[-1] for p in parts if p[:2]==(c['outline'],c['part']))
    uv=pts@orient(c['rotation'])+.5
    size=np.subtract(rect[2:],rect[:2])
    pad=np.maximum(3,np.rint(.04*size).astype(int))
    low=np.maximum(0,rect[:2]-pad)
    high=np.minimum(np.array(gray.shape[::-1])-1,rect[2:]+pad)
    dist=nd.distance_transform_edt(gray[low[1]:high[1]+1,low[0]:high[0]+1]>=200)
    trial=np.array(rect)
    for step in (max(2,int(min(size)*.003)),1):
        for d in range(4):
            radius=pad[d%2] if step>1 else max(2,int(min(size)*.003))
            offset=np.arange(-radius,radius+1,step)
            boxes=np.tile(trial,(len(offset)+1,1))
            boxes[1:,d]=np.clip(boxes[1:,d]+offset,low[d%2],high[d%2])
            xy=boxes[:,None,:2]-low+uv*(boxes[:,None,2:]-boxes[:,None,:2])
            gaps=nd.map_coordinates(dist,xy.transpose(2,0,1)[::-1],order=1,mode='nearest')
            cost=np.mean(np.log1p(gaps),1)+.35*np.log1p(np.percentile(gaps,90,axis=1))
            cost+=.06*np.abs((boxes-rect)/np.tile(pad,2)).sum(1)
            trial=boxes[cost.argmin()]
    return trial.tolist()

def zoom(im,boxes,path):
    # Stack strips at native resolution. Enlarge small print without losing the edges.
    crops=[]
    for box in boxes:
        x,y,X,Y=box
        if X<=x or Y<=y: continue
        crop=im.crop(box)
        if crop.convert('L').getextrema()[0]>235: continue
        k=min(3,max(1,2000/max(crop.size)))
        if k>1: crop=crop.resize(tuple(round(v*k) for v in crop.size),Image.Resampling.LANCZOS)
        crops.append(crop)
    if not crops: crops=[im]
    canvas=Image.new('RGB',(max(p.width for p in crops),sum(p.height+12 for p in crops)),'white')
    y=0
    for p in crops:
        canvas.paste(p,(0,y))
        y+=p.height+12
    canvas.thumbnail((1600,1600))
    canvas.save(path,quality=82)

def reading(im,out,stem,plans,tables,nonplan=False):
    w,h=im.size
    margin=round(.018*min(w,h))
    def pad(b):
        x,y,X,Y=b
        return max(0,x-margin),max(0,y-margin),min(w,X+margin),min(h,Y+margin)
    # Include text above, between and below the drawings. Keep side title blocks.
    strips=[]
    cursor=0
    for (x,y,X,Y),_ in sorted(plans,key=lambda p:p[0][1]):
        if y>cursor: strips.append(pad((0,cursor,w,y)))
        cursor=max(cursor,Y)
        for l,r in ((0,x),(X,w)):
            if r-l>.12*w: strips.append(pad((l,y,r,Y)))
    if cursor<h: strips.append(pad((0,cursor,w,h)))
    title=stem+'-title.jpg'
    table=stem+'-table.jpg'
    if not plans and not tables and not nonplan:
        # Unruled specification columns can sit below a photograph.
        small=im.convert('L')
        small.thumbnail((900,900))
        density=(np.asarray(small)<222).mean(1)
        text=np.flatnonzero((density>.035)&(density<.4))
        if len(text)>small.height*.05:
            start,end=int(text.min()*h/small.height),int(text.max()*h/small.height)+1
            tables=[pad((0,start,w,end))]
            strips=[pad((0,start,w,start+(end-start)//4))]
    zoom(im,strips,out/title)
    if not strips: title=None
    if tables: zoom(im,[pad(b) for b in tables],out/table)
    else: table=None
    result=dict(title=title,table=table,table_px=tables,title_px=strips)
    if plans and not nonplan:
        # 小剖面有时被当成表格或次要平面，须在后续外框配准过滤之前留一张。
        primary=max((b for b,_ in plans),key=lambda b:overlaps(b,b))
        candidates=[b for b,_ in plans]+list(tables)
        small=im.convert('L')
        small.thumbnail((1560,1560))
        scale=np.tile(np.divide(im.size,small.size),2)
        candidates.extend(np.rint(np.multiply(box,scale)).astype(int).tolist() for box in components(np.asarray(small)))
        insets=[]
        for b in candidates:
            x,y,X,Y=b
            if overlaps(b,b)>.33*overlaps(primary,primary) or min(X-x,Y-y)<.2*max(X-x,Y-y):continue
            if any(overlaps(b,v)>.6*overlaps(b,b) for v in [primary,*insets]):continue
            patch=im.crop(b).convert('L')
            patch.thumbnail((500,500))
            ink=nd.maximum_filter(np.asarray(patch)<202,3)
            voids=np.bincount(nd.label(~ink)[0].ravel())[1:]
            if np.count_nonzero((voids>.004*ink.size)&(voids<.75*ink.size))<2:continue
            if min(ink.mean(0).max(),ink.mean(1).max())<.28:continue
            insets.append(pad(b))
        if insets:
            panels=[]
            for b in insets:
                crop=im.crop(b)
                factor=1100/max(crop.size)
                panels.append(crop.resize(tuple(max(1,round(t*factor)) for t in crop.size),Image.Resampling.LANCZOS))
            result.update(inset=stem+'-inset.jpg',inset_px=insets)
            sheet(panels).save(out/result['inset'],quality=90)
    return result

def describe(d):
    key=d['id']
    msg=f"**{key}** 原图框 {d['source_px']}。逆时针转正 {d['tilt']:g}°。转正框 {d['bbox_px']}。"
    msg+=f" {key}-1.jpg 看图纸米格和块号。image 写 {key}，up 填图上边朝向。"
    if 'trials' in d:msg+=paper.caption(d)
    elif d['provisional']:
        msg+=' 缺可靠尺度。示意格每米 20 像素。按尺寸链或比例尺量取，frame.scale 填实际米数 / 示意米数。'
    else:
        msg+=f" 尺度 {d['m_per_px']:.6g} 米/像素。请核对。"
    return msg

def picture(path):
    with Image.open(path) as im:
        from PIL import ImageOps
        im=ImageOps.exif_transpose(im)
        if 'A' in im.getbands() or 'transparency' in im.info:
            rgba=im.convert('RGBA')
            bg=Image.new('RGB',im.size,'white')
            bg.paste(rgba,mask=rgba.getchannel('A'))
            bg.info.update(im.info)
            return bg
        return im.convert('RGB')

def export_mesh(mesh,frame,out):
    import copy,dataclasses
    preview=copy.copy(mesh)
    def reduced(p):
        t=p.texture.copy()
        t.thumbnail((min(1024,int(1450/math.sqrt(len(mesh._parts)))),)*2,Image.Resampling.BILINEAR)
        return dataclasses.replace(p,texture=t)
    preview._parts=tuple(map(reduced,mesh._parts))
    import gzip
    with gzip.open(out/'texture.json.gz','wt',encoding='utf8',compresslevel=3) as stream:
        json.dump(preview.viewer_payload(frame),stream,separators=(',',':'))

def scale_for(im,manifest,name,tables=()):
    """支持 inputs.json 的 images[图名] 尺度证据。其余只认带刻线的长度。"""
    meta=manifest.get('images',{})
    meta=meta.get(name,{}) if isinstance(meta,dict) else {}
    if not isinstance(meta,dict): meta={}
    measures=[]
    for seg in meta.get('dimension_chain',[]):
        span=math.dist(seg['start_px'],seg['end_px'])
        if span>0 and seg['length_m']>0: measures.append(seg['length_m']/span)
    bar=meta.get('scale_bar',{})
    if bar.get('pixels',0)>0 and bar.get('metres',0)>0:
        measures.append(bar['metres']/bar['pixels'])
    ratio=meta.get('scale_denominator')
    dpi=meta.get('dpi') or im.info.get('dpi')
    if ratio and dpi:
        if isinstance(dpi,(tuple,list)): dpi=dpi[0]
        if dpi>0 and ratio>0: measures.append(.0254*ratio/dpi)
    if measures:
        m=float(np.median(measures))
        if np.allclose(measures,m,rtol=.04): return m
    return None

def page(out,manifest,captions,parts,pack,item):
    i,f=item
    im=picture(f)
    quarter=pack.get('turns',{}).get(f.name,0)
    if quarter:im=im.rotate(quarter*90,expand=True)
    stem=f'page{i}'
    caption=str(captions.get(f.name,'')).lower()
    nonplan=(f.name in manifest.get('photos',[]) or manifest.get('image_kind') in ('photos','photo') or
             (any(w in caption for w in ('剖面','立面','section','elevation','照片','photo','perspective','透视图','效果图')) and
              not any(w in caption for w in ('平面','plan'))))
    # 照片页中栏杆、幕墙和条纹会产生大量伪块，保留原图供读图。
    if not nonplan:
        thumb=im.convert('L').resize((400,400))
        grey=np.asarray(thumb)
        nonplan=(float((grey<185).mean())>.33 and float((abs(np.diff(grey.astype(float),axis=1))>5).mean())>.19)
    # 有些营销页两头都是灰色广告条，不能把中间的平面当成整页照片。
    if nonplan and not manifest.get('image_kind') and not re.search('立面|剖面|elevation|section',caption):
        tiny=np.asarray(im.convert('L').resize((400,400)))
        if ((tiny.std(axis=1)<5)&(tiny.mean(axis=1)<185)).mean()>.14 and (tiny>225).mean()>.04:nonplan=False
    if re.search(r'(?i)(?:^|[-_. ])(?:site|context|specifications|facade|street|perspective)(?:[-_. ]|$)',caption) and not re.search('floor|平面',caption):
        nonplan=True
    import reading_photos
    nonplan = nonplan or reading_photos.is_photo(im)
    extras={}
    if nonplan:
        plans,tables=[],[]
    else:
        plans,tables=locate(im)
        fresh,ruled_boxes=paper.find_plans(im,skew)
        if fresh:
            old=overlaps(plans[0][0],plans[0][0])/(im.width*im.height) if plans else 0
            new=overlaps(fresh[0][0],fresh[0][0])/(im.width*im.height)
            # 旧连通域只框到图签或包了整张纸时，改用墙线紧框。
            keep=False
            if parts and old>.65 and new<.91*old:
                # 整页接近无边白底的 CAD 图，内图通常只是核心筒。
                probe=im.convert('L')
                probe.thumbnail((950,950))
                b,t=plans[0]
                g=np.asarray(deskew(probe,t))
                box=trim(g,turn(np.rint(np.multiply(b,np.tile(np.divide(probe.size,im.size),2))).astype(int),probe.size,t))
                if np.any(g[box[1]:box[3]+1,box[0]:box[2]+1]<200):
                    top=register(g,box,parts)[0][0]
                    keep=top['fit']>.87 and top['residual_m'][1]<.45 and old<.94
            if old<.12 or not keep and old>.65 and new<.91*old or new>1.48*old and new<.87 or (
                    len(fresh)>len(plans) and new>.6*old and all(overlaps(b,b)>.52*new*im.width*im.height for b,_,_ in fresh)):
                plans=[(b,t) for b,t,_ in fresh]
                extras={tuple(b):flat for b,t,flat in fresh}
                tables=ruled_boxes
        if len(plans)==2 and parts:
            # 扫描接缝两边贴得很近且同宽，合起来更贴截面时才按整张图取。
            (a,t),(b,r)=sorted(plans,key=lambda p:p[0][1])
            if (max(a[2],b[2])-min(a[0],b[0])>.85*im.width and max(abs(a[0]-b[0]),abs(a[2]-b[2]))<.07*im.width
                    and abs(a[3]-b[1])<.012*im.height and abs(t-r)>.4):
                union=[min(a[0],b[0]),a[1],max(a[2],b[2]),b[3]]
                gray=np.asarray(im.convert('L'))
                def distortion(box):
                    mat=paper.matrix(register(gray,box,parts)[0][0])
                    scales=np.linalg.norm(mat[:2,:2],axis=0)
                    return min(scales)/max(scales)
                if distortion(union)>.78 and max(register(gray,p,parts)[0][0]['fit'] for p in (a,b))<.43:
                    plans=[(union,skew(gray))]
        if plans:
            plans=[(b,t) for b,t in plans if abs(t)<5 and min((b[2]-b[0])/(b[3]-b[1]),(b[3]-b[1])/(b[2]-b[0]))>.16]
            if plans:
                major=max(overlaps(b,b) for b,t in plans)
                plans=[(b,t) for b,t in plans if overlaps(b,b)>.26*major]
                # 画中照片常有一半以上的像素处于连续明暗变化中。
                keep=[]
                for b,t in plans:
                    region=im.crop(b).convert('L')
                    region.thumbnail((620,620))
                    a=np.asarray(region,dtype=float)
                    if (a<185).mean()>.80 and (np.abs(np.diff(a,axis=1))>6).mean()<.04:continue
                    if (a<185).mean()>.42 and (np.abs(np.diff(a,axis=1))>5).mean()>.21 and (a>235).mean()<.35:
                        color=im.crop(b).resize((200,200))
                        if (np.ptp(np.asarray(color),axis=2)>55).mean()>.43:continue
                    if (a<185).mean()>.35 and (np.abs(np.diff(a,axis=1))>7).mean()>.29 and (a>235).mean()<.36:continue
                    keep.append((b,t))
                plans=keep
    info=reading(im,out,stem,plans,tables,nonplan)
    info.update(ruled_px=tables,size=im.size,nonplan=nonplan)
    unit=None if parts or not plans else scale_for(im,manifest,f.name,tables)
    local=dict(drawings=[],outlines=pack['outlines'])
    for j,(b,t) in enumerate(plans,1):
        d=emit(out,local,f.name,f'{stem}+{j}',im,b,t,parts,unit=unit,flat=extras.get(tuple(b)))
        if d and parts and j>1 and d['candidates'][0]['fit']<.4 and (overlaps(b,b)<.25*overlaps(plans[0][0],plans[0][0]) or d['candidates'][0]['fit']<.18):
            local['drawings'].remove(d)
            for suffix in ('.webp','-1.jpg'):(out/(d['id']+suffix)).unlink(missing_ok=True)
    for d in local['drawings']:d['quarter']=quarter
    return f.name,info,local['drawings']


def bearing_label(angles):
    true=angles.get('true_deg') or angles.get('candidate_deg')
    if not true and angles.get('grid'):
        g=angles['grid']
        a=angles['mesh_deg']
        return (f"节点投影坐标约 E {g['east_m']:.2f}、N {g['north_m']:.2f} 米。楼轴相对格网北顺时针 +X {a['E']:.3f}°、+Y {a['N']:.3f}°。"
                "仅在用户原话说明坐标系时采用并核网格；未说明就留空，北向暂定并列入假定。")
    if not true: return angles.get('source','无地理参照')+'，无真方位，只是楼的轴向。东 +X，北 +Y。'
    status='候选，坐标系待核' if angles.get('tentative') else '已知'
    gamma=angles.get('convergence_deg')
    ref=angles.get('source','')+(f'，收敛角 {gamma:+.5f}°' if gamma is not None else '')
    return (f"楼轴 N 偏真北 {angles.get('axis_deg',true['N']):+.3f}°（顺时针为正，{ref}）。面名按楼轴，真方位角（{status}） "+
            '，'.join(f'{k} {v:.3f}°' for k,v in true.items())+'。东 +X，北 +Y。')


def guide(pack,compact=False):
    resolve_north(pack,{'warn':set()},Path('.'))
    lines=['# 备料 · 米','', '|原图|楼层或用途|图号|四向截面 · 中位/P90 米|表格自读|',
           '|---|---|---|---|---|']
    if compact:lines[2]='|原图|图名|图号|框·块号用途㎡/读字（依号列，×为重复数，单=单元，电=电梯，?待核）|表|'
    project=pack.get('project',{})
    lines[1:1]=[f"项目 {project.get('name','未提供')} · 地址 {project.get('address','未提供')}"]
    import edges
    lines.append(edges.summary(pack))
    for name,info in pack['reading'].items():
        title=str(pack['captions'].get(name) or '核标题').replace('|','/').replace('\n',' ')
        table=('有 ' if info['ruled_px'] else '疑有文字栏 ')+info['table'] if info['table'] else '未检出'
        drawings=[d for d in pack['drawings'] if d['image']==name]
        # 同一页几幅平面，按标题顺序及原图位置提示，保留原始合并标题供核。
        auto=sorted((d for d in drawings if not d['manual']),key=lambda d:(d['source_px'][1],d['source_px'][0]))
        labels=title.split('及')
        levels={d['id']:v+'（按图序推）' for d,v in zip(auto,labels)} if len(labels)==len(auto)>1 else {}
        for d in drawings or [None]:
            key,fit='—','—' if info.get('nonplan') else '未找到框，待核'
            level=title
            if d:
                key=d['id']
                level=levels.get(key,title)
                flag='框待核 '+d['frame_review'] if d.get('frame_review') else '框'
                fit=(flag+' '+' '.join(paper.up(c)+str(c.get('outline','')) for c in d['candidates'] if c.get('fit',0)>=.5)
                     if compact else flag+' '+paper.caption(d))+' · '+paper.summary(d,compact)
                if not compact and d.get('quarter'):fit+=f" · 纸面已逆时针转 {90*d['quarter']}° 正读"
                if len(drawings)>1:key+=f" (正读图 y{d['source_px'][1]})" 
            lines.append(f'|{name}|{level}|{key}|{fit}|{table}|')
    if not pack['reading']: lines.append('无图片。')
    if not pack['drawings']: lines.append('缺可用平面。室内布局待补。')
    else:
        lines.append('图号-1.jpg 先核框和方向，红虚线是候选虚边界，青色补走廊。绿线 d1… 自动开门，漏的写 doors，错的用 "drop":["d3"]。')
        if any(d.get('provisional') for d in pack['drawings']):
            lines.append('暂用米格缺可靠尺度。用尺寸链核对，frame.scale 填实际米数除以示意米数。')
    import orientation,bands,plan_landing
    lines.extend(plan_landing.bay_guide(pack))
    lines.extend(orientation.guide(pack))
    lines.extend(pack.get('core_angles',[]))
    if pack['mesh_frame']:
        lines.extend(bands.describe(pack))
        draft=bands.draft(pack)
        if compact and pack.get('level_hints') and '```' in draft:
            stop=draft.index('```')+1
            reasons={}
            for line in draft[stop:]:
                match=re.match(r'^(\S+) [-.0-9]+–[-.0-9]+ m，(.+)',line)
                if match:reasons.setdefault(match[2],[]).append(match[1])
                else:reasons.setdefault(line,[])
            from quantities import ranges
            draft=draft[:stop]+[(ranges(ids)+' ' if ids else '')+why for why,ids in reasons.items()]
        lines.extend(draft)
        striped={}
        for hint in pack.get('window_rows',{}).get('texture_hints',[]):
            near=next((k for k in striped if k[0]==hint['row'] and abs(k[1]-hint['z'][0])<1),(hint['row'],hint['z'][0]))
            striped.setdefault(near,[]).append(hint['order'])
        if striped:
            one=next(iter(striped))
            lines.append('像百叶或花格（暗底密横条，对着图定）：'+'；'.join(
                f"{row} 窗脚 {z:.1f} 米那层第 {'、'.join(map(str,sorted(set(n))))} 个" for (row,z),n in striped.items())+
                f'。序号在同一层里从坐标小端数。是就写 {{"use":"{one[0]}","as":"louver","levels":"那一层","only":{sorted(set(striped[one]))}}}，整排都是就不写 only。')
        for side,spans in pack.get('grey',{}).items():
            if spans:lines.append(side+' 灰面没有底稿 Z '+ '、'.join(f'{a:g}–{b:g}' for a,b in spans))
        lines+=['',bearing_label(pack['bearings']),
                '看 South/North/East/West.jpg。室外看，南北读 X，东西读 Y，北西向左增。黄框窗，蓝框玻璃，红框首层待定。核楼影、百叶和玻璃分界。']
        if pack.get('facet_images'):
            lines.append('逐墙展开图横向沿楼轴递增。x 号优先于四面底稿，按首字母分面 use/drop，可限层。')
            if pack.get('screened'):lines.append('棚网遮挡，窗排为推断，请核平面。')
        ground=pack.get('street',{})
        lines.append('街面候选 Z（各面墙脚加权中位，括号内 P10–P90，米） '+ '，'.join(
            f"{s} {g['z_m']} ({g['range_m'][0]}–{g['range_m'][1]})" if (g:=ground.get(s)) else s+' 未知' for s in 'NESW'))
        lines.append('0 只是网格最低点。先用 go.py look S 0,0,10,6 放大入口，核路面、底座和门槛，在 levels 写首层 z。')
    else: lines.append('无网格。缺立面、截面和网格真方位。')
    if compact:
        # 本条消息另附有序图册及截面范围，避免重复列图、原话、输入编号和高度段。
        said={q['text'] for q in pack.get('said',[])}
        lines.extend(n for n in pack['notes'] if n not in said and not re.match(r'^input-\d+ ',n))
        if pack['bounds']:lines.append('范围 XYZ '+str(np.round(pack['bounds'][1],2).tolist()))
        if pack['missing_z']:lines.append('未闭合高度 '+str(pack['missing_z']))
        return '\n'.join(dict.fromkeys(s for s in lines if not s.startswith(('补框用原图','图号-1.jpg'))))
    lines+=['','## 首次落地前看图']
    for info in pack['reading'].values():
        for key in ('title','table'):
            if info.get(key): lines.append(f"![{info[key]}](<{info[key]}>)")
    for d in pack['drawings']:
        for suffix in ('1',):
            file=d['id']+'-'+suffix+'.jpg'
            lines.append(f'![{file}](<{file}>)')
    if pack['mesh_frame']:
        for side in SIDES:
            b=pack['bearings']
            deg=(b.get('true_deg') or b.get('candidate_deg') or {}).get(side[0])
            caption='无真方位' if deg is None else ('候选 ' if b.get('tentative') else '')+f'{deg:.3f}°'
            lines.append(f'![{side} {caption}]({side}.jpg)')
    lines.extend(['',*pack['notes']])
    if pack['bounds']:
        lines+=['','## 截面 · #编号 高度段 面积/块数，角点见 sections.txt',
                '范围 XYZ '+str(np.round(pack['bounds'][1],2).tolist())]
        if pack['missing_z']: lines.append('未闭合高度 '+str(pack['missing_z']))
        lines.append('')
        items=[f"`#{r['id']} {r['z'][0]:g}–{r['z'][1]:g} {r['area']:.0f}㎡/{len(r['polygons'])}块`" for r in pack['outlines']]
        lines.extend('　'.join(items[i:i+3])+'  ' for i in range(0,len(items),3))
    return '\n'.join(lines)+'\n'


def build(run=Path('run'),out=Path('pack')):
    start=perf_counter()
    run,out=Path(run),Path(out)
    out.mkdir(exist_ok=True,parents=True)
    get=lambda f: read(run/f) if (run/f).exists() else {}
    manifest=get('inputs.json')
    dec=get('building_input.json')
    captions=get('captions.json')
    path=run/'assets/input.glb'
    notes=[manifest.get('scope',''),dec.get('task_brief','')]
    notes.extend(v['claim'] for v in dec.get('published_facts',[]) if 'claim' in v)
    notes.extend(f.read_text(encoding='utf-8-sig',errors='replace')
                 for f in sorted([*run.glob('*.txt'),*run.glob('*.md')]))
    facts={k:dec[k] for k in ('rooms','parking','room_count','parking_spaces','floors') if k in dec}
    pack=dict(mesh_frame=None,bounds=None,outlines=[],missing_z=[],drawings=[],facts=facts,
              captions=captions,reading={},notes=[v for v in notes if v])
    pack.update(project=site_info.identity(dec,get('project.json'),manifest),version=7)
    pack['said']=read(out/'intake.json').get('said',[]) if (out/'intake.json').is_file() else []
    if run.resolve()!=(out.parent/'run').resolve(): pack['input_dir']=str(run.resolve())
    timings={}
    def timed(key,func,*args):
        t=perf_counter()
        result=func(*args)
        timings[key]=round(perf_counter()-t,3)
        return result
    with ThreadPoolExecutor(max_workers=6) as pool:
        files=[(i,f) for i,f in enumerate(sorted((run/'images').glob('*')),1)
               if f.suffix.lower() in ('.png','.jpg','.jpeg','.webp','.tiff','.tif','.bmp')]
        import orientation,bands
        pack['turns']={}
        ocr=pool.submit(orientation.read_text,run,out,files,pack['turns'])
        if path.exists():
            mesh=timed('load',MeshObservation,path)
            doc=site_info.header(path)
            ref=site_info.reference(manifest,doc)
            import authoring
            crs=authoring.user_crs(pack['said'])
            grid=ref.get('grid')
            angle=site_info.convergence(grid['east_m'],grid['north_m'],crs) if grid and crs else None
            ref=dict(grid=grid,source='用户未说明可核实的坐标系')
            if angle is not None:ref.update(crs=crs,north_deg=angle,convergence_deg=angle,source='用户坐标系 '+crs)
            frame,pts=timed('frame',frame_for,mesh,ref.get('north_deg',0))
            bounds=[pts.min(0).tolist(),pts.max(0).tolist()]
            pack.update(mesh_frame=frame,bounds=bounds,bearings=bearings(manifest,frame['yaw_degrees'],ref),street=site_info.street(mesh,frame))
            def view(side):
                if __package__: from . import hints
                else: import hints
                im=render(mesh,frame,bounds,side,out,limit=2048)
                im.save(out/(side+'.webp'),quality=88,method=1)
                hints.cache_side(out,side,bounds,im)
                return im
            views={s:pool.submit(timed,s,view,s) for s in SIDES}
            texture=pool.submit(timed,'texture',export_mesh,mesh,frame,out)
            pack['outlines'],pack['missing_z']=timed('sections',outlines,mesh,frame,pts)
            import elevation
            import facets
            strips=pool.submit(timed,'wall textures',facets.render,mesh,pack)
            def windows(name):
                im=views[name].result()
                return timed(name+' holes',elevation.survey,out,pack,name,im,sys.modules[__name__],True)
            detection={name:pool.submit(windows,name) for name in SIDES}
        parts=templates(pack['outlines'])
        if parts: pack['trial_parts']=[list(p[:2]) for p in parts]
        pack['labels']=ocr.result()
        t=perf_counter()
        with ThreadPoolExecutor(max_workers=4) as pages:
            for name,info,drawings in pages.map(lambda item:page(out,manifest,captions,parts,pack,item),files):
                pack['reading'][name]=info
                pack['drawings'].extend(drawings)
        timings['pages']=round(perf_counter()-t,3)
        import core_match
        pack['core_angles']=timed('core_angles',core_match.relative,pack,out)
        if path.exists():
            texture.result()
            records,weak,old=[],[],[]
            pack['grey']={}
            def bay_texture(side):
                bounds=np.array(pack['bounds'],float)
                base=(pack.get('street',{}).get(side) or {}).get('z_m',0) or 0
                bounds[1,2]=min(bounds[1,2],base+8)
                name=next(n for n in SIDES if n[0]==side)
                pic=render(mesh,frame,bounds,name,out,limit=88+round(max(np.ptp(bounds,axis=0))*25))
                return pic,bounds
            ready=timed('regular',elevation.finish,out,pack,[job.result() for job in detection.values()],
                        {s:views[s].result() for s in detection},sys.modules[__name__],bay_texture)
            for name,(groups,pending,grey,legacy) in zip(detection,ready):
                records.extend(groups)
                weak.extend(pending)
                old.extend(legacy)
                pack['grey'][name[0]]=grey
            write(out/'pending.json',weak)
            pack['storeys']=bands.summarize(pack,out,old)
            import regular
            pack["level_hints"]=regular.level_hints(pack,records)
            import heights
            # Optional already-read diagram facts use the same generic height
            # solver as later readers. Their datum is never the mesh zero.
            pack['level_facts']=dec.get('level_facts') or manifest.get('level_facts') or {}
            heights.prepare_levels(pack,records,out)
            import transom
            pack['window_rows']=timed('window rows',transom.window_rows,out,pack,records,None,
                                     {s:views[s].result() for s in detection})
            weak.extend(pack['window_rows']['pending'])
            write(out/'pending.json',weak)
            for name in detection:
                elevation.paint(elevation.reduced(views[name].result()),bounds,name,
                                [r for r in records if r['side']==name[0]],sys.modules[__name__],
                                pack.get('bearings')).save(out/(name+'.jpg'),quality=91)
            orientation.ground(pack,mesh,out,records)
            segments=timed('wall drafts',facets.draft,out,pack,strips.result(),records)
            write(out/'rows.json',records+segments)
        else:
            write(out/'rows.json',[])
            write(out/'pending.json',[])
    import plan_landing
    pack['covered_bays']=plan_landing.covered_bays(pack)
    import edges
    timed('roof edges',edges.measure,pack)
    sections=[]
    for r in pack['outlines']:
        def summary(p):
            return ' '.join(f'{x:g},{y:g}' for x,y in p['outer'])+(' 孔'+str(len(p['holes'])) if p['holes'] else '')
        sections.append(f"#{r['id']} {r['z']} "+' / '.join(map(summary,r['polygons'])))
    (out/'sections.txt').write_text('\n'.join(sections),encoding='utf-8-sig')
    write(out/'pack.json',pack)
    (out/'pack.md').write_text(guide(pack),encoding='utf-8-sig')
    timings['total']=round(perf_counter()-start,3)
    write(out/'timings.json',timings)
    return pack

def fit(name,box,angle=None,*,run=Path('run'),out=Path('pack')):
    """go.py 可调用 prepare.fit(*argv[2:],run=ws/'run',out=ws/'pack')。
    name 是原图文件名。box 为逗号分隔的原图像素或四个整数。
    angle 是逆时针角度。小角用于扶正，直角分量转正印刷方向。
    返回新增 drawing 字典。旧图和编号不变。
    """
    run,out=Path(run),Path(out)
    pack=read(out/'pack.json')
    if run==Path('run') and pack.get('input_dir'): run=Path(pack['input_dir'])
    if name not in pack['reading']:
        names=[k for k,v in pack.get('captions',{}).items() if v==name]
        if len(names)==1:name=names[0]
    if Path(name).name!=name or name not in pack['reading']: raise ValueError('请给 pack 中的原图文件名')
    im=picture(Path(pack.get('image_sources',{}).get(name,run/'images'/name)))
    source=list(map(int,box.split(',') if isinstance(box,str) else box))
    x,y,X,Y=source
    if not (0<=x<X<=im.width and 0<=y<Y<=im.height): raise ValueError('原图框越界或面积为零')
    source[2:]=[min(X,im.width-1),min(Y,im.height-1)]
    hint=None
    if angle is None and pack.get('turns',{}).get(name):
        angle=90*pack['turns'][name]+skew(np.asarray(im.crop(source).convert('L')))
    if angle is None:
        crop=im.crop(source).convert('L')
        crop.thumbnail((1560,1560))
        tilt=skew(np.asarray(crop))
    else:
        angle=float(angle)
        if not math.isfinite(angle): raise ValueError('转角请填有限数值')
        quarter=90*round(angle/90)
        tilt=angle-quarter
        # 手工补框的直角分量也用于把纸面字样转正。
        if quarter:
            w,h=im.size
            for _ in range((quarter//90)%4):
                a,b,A,B=source
                source=[b,w-A,B,w-a]
                w,h=h,w
            im=im.rotate(quarter,expand=True)
    parts=templates(pack['outlines'])
    unit=None
    if not parts:
        manifest=read(run/'inputs.json') if (run/'inputs.json').exists() else {}
        unit=scale_for(im,manifest,name,pack['reading'][name].get('ruled_px',[]))
    short='fit'+str(1+sum(d.get('manual',False) for d in pack['drawings']))
    d=emit(out,pack,name,short,im,source,tilt,parts,hint,True,unit)
    import core_match
    pack['core_angles']=core_match.relative(pack,out)
    write(out/'pack.json',pack)
    if 'notes' in pack:
        (out/'pack.md').write_text(guide(pack),encoding='utf-8-sig')
    else:
        with (out/'pack.md').open('a',encoding='utf8') as md:
            md.write('\n\n## 补框 '+name+'\n\n'+describe(d))
    return d

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    if sys.argv[1:2]==['fit']:
        parser.add_argument('name')
        parser.add_argument('box')
        parser.add_argument('angle',nargs='?')
        parser.add_argument('--run',type=Path,default=Path('run'))
        parser.add_argument('--out',type=Path,default=Path('pack'))
        print(describe(fit(**vars(parser.parse_args(sys.argv[2:])))))
    else:
        parser.add_argument('run',type=Path,nargs='?',default=Path('run'))
        parser.add_argument('out',type=Path,nargs='?',default=Path('pack'))
        build(**vars(parser.parse_args()))



def oblique(pack,root):
    frame=pack.get('mesh_frame')
    if not frame:return
    path=Path(pack.get('mesh_path') or Path(pack.get('input_dir',root.parent/'run'))/'assets/input.glb')
    if not path.exists():return
    target=root/'oblique.jpg'
    if target.exists() and target.stat().st_mtime>=(root/'pack.json').stat().st_mtime:return target
    mesh=MeshObservation(path)
    if mesh.mesh_sha256!=frame['mesh_sha256']:return
    bounds=np.asarray(pack['bounds'])
    center=bounds.mean(axis=0)-frame['translation_m']
    span=float(np.linalg.norm(np.ptp(bounds,axis=0)))*1.04
    with TemporaryDirectory(dir=root) as td:
        im,_=mesh.render(Path(td)/'view',eye=(center+np.array([1,-1.4,.9])*span).tolist(),
                         target=center.tolist(),width_m=span,height_m=span,width_px=1600,height_px=1600,
                         yaw_degrees=frame['yaw_degrees'])
        im.convert('RGB').save(target,quality=94)
    return target

def sheet(images,limit=1600):
    """选使最小缩放比例最大的网格，按阅读顺序排列。"""
    def grid_size(nx):
        ny=math.ceil(len(images)/nx)
        w,h=limit//nx,limit//ny
        return min(min(w/x.width,h/x.height) for x in images),w,h
    nx=max(range(1,len(images)+1),key=lambda n:grid_size(n)[0])
    _,w,h=grid_size(nx)
    for im in images:im.thumbnail((max(w,1),max(h,1)),Image.Resampling.LANCZOS)
    if len(images)==1:return images[0]
    w=max(im.width for im in images)
    h=max(im.height for im in images)
    canvas=Image.new('RGB',(nx*w,math.ceil(len(images)/nx)*h),'white')
    for i,im in enumerate(images):canvas.paste(im,(i%nx*w,i//nx*h))
    return canvas

def attachment_image(path):
    im=picture(path)
    if path.name.endswith('-title.jpg'):
        # 标题带常为窄长拼图。去空白边，优先在空白行换列。
        grey=np.asarray(im.convert('L'))
        ink=grey<205
        if ink.any():
            rows=np.where(ink.any(1))[0]
            cols=np.where(ink.any(0))[0]
            im=im.crop((cols[0],rows[0],cols[-1]+1,rows[-1]+1))
            if im.height>1.65*im.width:
                count=round(math.sqrt(im.height/im.width))
                density=ink[rows[0]:rows[-1]+1].sum(1)
                cuts=[0]
                for j in range(1,count):
                    a,b=[round((j+k)*im.height/count) for k in (-.18,.18)]
                    cuts.append(a+int(density[a:b].argmin()))
                cuts.append(im.height)
                tiles=[]
                for a,b in zip(cuts,cuts[1:]):
                    tile=im.crop((0,max(0,a-12),im.width,min(im.height,b+12)))
                    box=tile.convert('L').point(lambda v:255 if v<205 else 0).getbbox()
                    if box:tiles.append(tile.crop(box))
                if tiles:return sheet(tiles)
    im.thumbnail((1600,1600),Image.Resampling.LANCZOS)
    return im

def strips(rows,limit=1600,area=1.7e6):
    """细长的小图按原尺寸竖着接成一张，不缩；接完太大就另起一张。"""
    out=[]
    for item in rows:
        with Image.open(item[0]) as im:w,h=im.size
        fit=next((b for b in out if b[1]+h<=limit and max(b[0],w)<=1.25*min(b[0],w) and max(b[0],w)*(b[1]+h)<=area),None)
        if fit:fit[:]=[max(fit[0],w),fit[1]+h,fit[2]+[item]]
        else:out.append([w,h,[item]])
    return [b[2] for b in out]

def attachments(pack,root,most=20):
    groups={}
    def add(group,path,label):
        if path and path.is_file():groups.setdefault(group,[]).append((path,label))
    run=Path(pack.get('input_dir',root.parent/'run'))
    drawings=pack.get('drawings',[])
    pages={d['image'] for d in drawings}
    names={d['name']:Path(d['path']).name for d in pack.get('inputs',[])}
    reading=dict(pack.get('reading',{}))
    for path in sorted((run/'images').glob('*')):
        if path.is_file() and path.suffix.lower() in Image.registered_extensions():reading.setdefault(path.name,{})
    for name,info in reading.items():
        src=next((v+' '+name for k,v in names.items() if name.startswith(k+'-')),name)
        if info.get('inset'):add('附图',root/info['inset'],src+' 小剖面或索引图放大，核地下层、夹层与跳号')
        if name in pages:
            if info.get('title'):add('标题',root/info['title'],src+' 标题')
            if info.get('table'):add('标题',root/info['table'],src+' 表格')
        else:
            original=Path(pack.get('image_sources',{}).get(name,run/'images'/name))
            add('原图',original if original.exists() else root/(info.get('title') or name),src+' 用户原图（照片、文字或剖面请辨认）')
    for d in drawings:
        key=d['id']
        add('米格',root/(key+'-1.jpg'),key+' 图纸米格和块号')
    # 每张主图先给最密的一片，剩下的名额给别处最密的。
    zoomed=[(n,k,d,z) for n,d in enumerate(paper.primary(pack)) for k,z in enumerate(d.get('zooms') or [dict(box=d['focus'],ink=1)] if 'focus' in d else [])]
    keep=sorted(zoomed,key=lambda t:(t[1]>0,-t[3]['ink']/(1+.5*t[0])))[:6]
    for n,k,d,z in sorted(keep,key=lambda t:t[:2]):
        path=root/(d['id']+'-detail'+(f'-{k+1}' if k else '')+'.jpg')
        with Image.open(root/d['file']) as im:
            pic=plot(im,paper.frame(d),z['box'],limit=1590)
            pic.save(path,quality=91)
        a,b,A,B=map(round,z['box'])
        add('核心筒',path,d['id']+f' 小房间密集处放大，x {a}–{A}、y {b}–{B}，1 米格')
    if pack.get('mesh_frame'):
        for side in SIDES:add('立面',root/(side+'.jpg'),side+' 室外正视，米格与底稿编号')
        for file in pack.get('facet_images',[]):add('展开',root/file,file+' 逐墙正视')
        for file in pack.get('ground',[]):add('首层',root/file,file+' 首层放大，米格和底稿编号')
        add('斜视',oblique(pack,root),'网格斜视，视点在楼轴东南侧上方')
    weights={'附图':1.5,'标题':.7,'米格':1.8,'核心筒':2,'首层':1,'立面':1.3,'展开':1.3,'原图':1.4,'斜视':1}
    cores=strips(groups.get('核心筒',[]))
    slots={k:(len(cores) if k=='核心筒' else len(groups[k]) if k in ('附图','立面') else 1) for k in groups}
    if '首层' in slots:
        slots['首层']=1
        height=0
        for path,_ in groups['首层']:
            with Image.open(path) as im:h=im.height
            if height+h>1600:
                height=0
                slots['首层']+=1
            height+=h
    # 个别超长立面需要许多首层条图，合页仍须遵守消息的图数及边长。
    stack_ground=sum(slots.values())<=most
    if not stack_ground:slots['首层']=max(1,slots['首层']+most-sum(slots.values()))
    while sum(slots.values())<most:
        available=[k for k,v in groups.items() if k not in ('首层','核心筒') and slots[k]<len(v)]
        if not available:break
        k=max(available,key=lambda k:weights[k]*len(groups[k])/(slots[k]+1))
        slots[k]+=1
    batches=[]
    for k in weights:
        if k not in groups:continue
        rows=groups[k]
        if k=='核心筒':
            batches+=cores
            continue
        if k=='首层' and stack_ground:
            batch=[]
            height=0
            for item in rows:
                with Image.open(item[0]) as pic:h=pic.height
                if height+h>1600 and batch:
                    batches.append(batch)
                    batch=[]
                    height=0
                batch.append(item)
                height+=h
            if batch:batches.append(batch)
            continue
        for i in range(slots[k]):
            batches.append(rows[i*len(rows)//slots[k]:(i+1)*len(rows)//slots[k]])
    folder=root/'attach'
    folder.mkdir(exist_ok=True)
    def save_batch(pair):
        n,items=pair
        images=[attachment_image(p) for p,_ in items]
        if stack_ground and items[0][0].name.startswith('ground-') or '-detail' in items[0][0].name:
            image=Image.new('RGB',(max(p.width for p in images),sum(p.height for p in images)),'white')
            y=0
            for p in images:
                image.paste(p,(0,y))
                y+=p.height
        else:image=sheet(images)
        path=folder/f'{n:02d}.jpg'
        image.save(path,quality=84)
        return dict(path=path.as_posix(),caption=('从左到右、从上到下，' if len(items)>1 and '-detail' not in items[0][0].name else '从上到下，' if len(items)>1 else '')+'；'.join(t for _,t in items))
    with ThreadPoolExecutor() as pool:result=list(pool.map(save_batch,enumerate(batches,1)))
    for file in folder.glob('[0-9][0-9].jpg'):
        if int(file.stem)>len(result):file.unlink()
    (root/'attach.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    return result

def plain_text(text,limit=6000):
    text='\n'.join(x for x in (' '.join(row.split()) for row in text.splitlines()) if x)
    return text if len(text)<=limit else text[:limit]+f'\n（后面还有 {len(text)-limit} 字，见原文件）'

def prompt(root):
    pack=read(root/'pack.json')
    for k,v in dict(reading={},captions={},drawings=[],mesh_frame=None,notes=[],bounds=None,missing_z=[],outlines=[]).items():
        pack.setdefault(k,v)
    if (root/'intake.json').exists():
        pack['said']=read(root/'intake.json').get('said',pack.get('said',[]))
    resolve_north(pack,{'warn':set()},root.parent)
    brief=(Path(__file__).resolve().parents[1]/'agent_brief.md').read_text(encoding='utf-8-sig')
    lines=['# 用户原话',*[q['id']+' '+q['text'] for q in pack.get('said',[])],brief,guide(pack,compact=True)]
    for d in pack.get('inputs',[]):
        for name in d.get('files',[]):
            if not name.endswith('.txt') or not (root/name).is_file():continue
            if d['type']=='pdf' and name.endswith('/text.txt') and any(Path(v).stem.isdecimal() and v.endswith('.txt') for v in d['files']):continue
            contents=(root/name).read_text(encoding='utf-8-sig')
            if contents.strip():
                snippet=plain_text(contents)
                if snippet.endswith('字，见原文件）'):snippet+=f" 原文件 {d['path']}，全文 {root/name}"
                lines.extend([Path(d['path']).name+' '+name,snippet])
    if pack.get('outlines'):
        lines.append('## 截面 高度段 面积㎡ 各块左下右上（同上省略，角点见 sections.txt）')
        last=None
        for r in pack['outlines']:
            bounds=' '.join(','.join(f'{v:g}' for v in np.round(sh.Polygon(p['outer']).bounds,2)) for p in r['polygons'])
            lines.append(f"{r['z'][0]:g}–{r['z'][1]:g} {r['area']:.0f}"+(' '+bounds if last!=bounds else ''))
            last=bounds
    if pack.get('mesh_frame') and (root/'rows.json').exists():
        lines.append('## 立面 编号 种类 高度 横向 洞数 暂定 把握')
        reasons={}
        for r in read(root/'rows.json'):
            if r.get('mesh_rejected'):continue
            def span(v):return '–'.join(f'{x:g}' for x in v) if v else '-'
            if r.get('measured'):
                import bays
                lines.append(bays.describe(r))
                continue
            if 'wall' in r:
                if any('parent' not in b or b.get('inferred') for b in r['boxes']):
                    note=' 看不清，按层距补的（默认收，低把握）' if any(b.get('inferred') for b in r['boxes']) else ''
                    lines.append(f"{r['id']} {r['wall']} Z{span(r['z'])} {len(r['boxes'])}洞"+note)
                continue
            count=len(r.get('boxes',[])) or r['repeat']*r['count']
            text=f"{r['id']} {r['kind']} {span(r.get('z'))} {span(r.get('extent') or [r['start'],r['stop']])} {count}"
            if r.get('default'):text+=' '+r['default']
            if 'confidence' in r:text+=f" {r['confidence']:.2f}"
            if r.get('why'):reasons.setdefault(r['why'],[]).append(r['id'])
            added=sum(bool(b.get('row_added')) for b in r.get('boxes',[]))
            if added:text+=f' 补排{added}扇（推断，框边有贴图证据）'
            lines.append(text)
        lines.extend('、'.join(ids)+' '+reason for reason,ids in reasons.items())
        import transom
        lines.extend(transom.draft(root,pack,read(root/'rows.json')))
    lines.append('## 附件')
    lines.append('同张按从左到右、从上到下读。首层放大图含米格和底稿编号。')
    for n,a in enumerate(attachments(pack,root),1):
        caption=a['caption'].removeprefix('从左到右、从上到下，')
        for phrase in (' 首层放大，米格和底稿编号',' 室外正视，米格与底稿编号',' 用户原图（照片、文字或剖面请辨认）'):
            caption=caption.replace(phrase,'')
        lines.append(f'{n}. '+caption)
    return '\n'.join(lines)
