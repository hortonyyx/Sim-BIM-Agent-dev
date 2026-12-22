"""Read-only source BIM audit. All coordinates in reports are model metres."""
import overlay
import argparse
import json
import math
import re
from collections import defaultdict
from pathlib import Path

import numpy as np
import shapely as sh
from shapely import affinity
from PIL import Image, ImageDraw, ImageFont

import prepare as prep
from src.agent.geometry.mesh_bim_frame import validate_mesh_frame
from src.agent.geometry.source_model import _digest
from src.agent.geometry.plan_drawing_differences import drawing_differences

# 阈值集中在这里。长度单位 m，面积单位 m²。
EPS = 1e-5                 # 浮点和层标高容差
AREA_EPS = .01             # 忽略接缝碎片
HEIGHT_M, HEIGHT_REL = 3., .06  # 总高差同时超过两项才报
IOU_BAD = .55              # 多数楼层与网格几乎错开时才判整体偏离
SHIFT_M = 3.               # 且主体中心偏移超过此值
DEPTH = .58                # 外轮廓最小有效进深
DIFF_AREA = .35            # 最小轮廓差异面积
WALL_M = 2.5               # 图模差异最小长度
WALL_NEAR = .55            # 小于此距离的图线按墙厚及配准容差处理
SUPPORT = .60              # 已有墙或墨迹支持的最小比例
LOW_INK = .22              # 沿模型墙有墨迹的比例上限
ZERO = 1e-6                # 窗面积数值零
RATIO_GROUP = 3.           # 相邻楼层窗墙比相差不超过三个百分点合并显示范围
SHORT_HEAD = 1.5           # 低矮屋面凸起未必是可进入的房间
MATCH_AREA = .75           # 跨层同一处差异重合比例
TRACE_M = 6.               # 长虚线仅作为核图线索
TRACE_GAP = .38            # 闭合虚线的最大间隔
TRACE_DASH = .27           # 去掉文字等短笔画
Z_SHIFT = 3.              # 网格与模型底部标高允许偏差
MAX_WALL, MAX_LINES = 10,40
SIDE = {'South':'南','North':'北','East':'东','West':'西'}
ROOF = re.compile(r'^(?:R|RF|RT|RPlant|Roof.*|Terrace.*|Raised.*|屋顶.*|屋面.*|天台.*)$',re.I)
SHAFT = {'shaft','duct','riser','pipe shaft','elevator shaft','lift shaft','管井','井道'}
CORE = SHAFT | {'stairwell','stair','stairs','lift','elevator','楼梯','电梯'}


def ranges(ids):
    runs=[]
    for fid in dict.fromkeys(ids):
        m=re.fullmatch(r'(\D*)(\d+)(\D*)',fid)
        if m and runs and runs[-1][2]==(m[1],int(m[2])-1,m[3]):
            runs[-1][1]=fid
        else:
            runs.append([fid,fid,None])
        if m:
            runs[-1][2]=(m[1],int(m[2]),m[3])
    return '、'.join(a if a==b else a+'–'+b for a,b,_ in runs)


def floor_range(text):
    m=re.search(r'(\d+)(?:st|nd|rd|th)?\s*[-–—至~]\s*(\d+)(?:st|nd|rd|th)?\s*(?:f|楼|层)',text,re.I)
    if m:
        return int(m[1]),int(m[2])
    m=re.fullmatch(r'(?:F|L)?(\d+)(?:F|楼|层)?',Path(text).stem,re.I)
    if m:
        return int(m[1]),int(m[1])


def declared_count(data):
    claims=set()
    def scan(d):
        if isinstance(d,list):
            for v in d:
                scan(v)
        if isinstance(d,dict):
            for k,v in d.items():
                if k in ('floor_count','floors','storeys','stories','number_of_floors','层数','above_ground_floors') and str(v).isdigit():
                    claims.add(int(v))
                elif isinstance(v,str):
                    for m in re.finditer(r'(?:共|为|地上|总层数[：:为]?|楼高)\s*(\d{1,3})\s*层|(\d+)[ -]stor(?:e?y|ies)\b',v,re.I):
                        claims.add(int(m[1] or m[2]))
                else:
                    scan(v)
    scan(data)
    return claims.pop() if len(claims)==1 else None


def direction(dx,dy):
    return ('East' if dx>0 else 'West') if abs(dx)>abs(dy) else ('North' if dy>0 else 'South')


def wall_side(a,b,poly):
    dx,dy=b[0]-a[0],b[1]-a[1]
    length=math.hypot(dx,dy)
    if not length:
        return None
    probe=sh.Point((a[0]+b[0])/2+dy/length*.001,(a[1]+b[1])/2-dx/length*.001)
    return direction(-dy,dx) if poly.contains(probe) else direction(dy,-dx)


def segments(p):
    for q in sh.get_parts(p):
        if q.geom_type=='Polygon':
            for r in (q.exterior,*q.interiors):
                yield from zip(r.coords,r.coords[1:])


def numbered(fid):
    return bool(re.fullmatch(r'G|F\d+',fid.split('~')[0]))

def level_data(m,must,review,single=(),starts=(),extensions=()):
    spaces=m['spaces']
    polys={s['id']:sh.Polygon(s['polygon'],s.get('holes',[])) for s in spaces}
    if len(polys)!=len(spaces):
        must.append('存在重复空间 ID')
    spanning={k for f in m['floors'] for k in f.get('spanning_space_ids',[])}
    real={s['floor_id'] for s in spaces if s['id'] not in spanning}
    levels=[]
    floors=sorted(m['floors'],key=lambda f:f['z_floor'])
    for f in floors:
        if f['id'] not in real and any(s['floor_id']==f['id'] for s in spaces):
            continue
        z=f['z_floor']
        if not levels or z-levels[-1]['z']>EPS:
            levels.append(dict(z=z,records=[]))
        levels[-1]['records'].append(f)
    if not levels:
        raise ValueError('没有可识别的楼层')
    accessible={sid for o in m['openings'] if o['kind'] not in ('window','glazing','louver')
                for sid in o['space_ids']}
    for b in m.get('boundaries',[]):
        if (b.get('enclosure')=='open' or b.get('kind') in ('virtual','open') or
                any(r.get('condition')=='open' for r in b.get('enclosure_regions',[]))):
            accessible.add(b['space_id'])
    by_boundary={b['id']:b['space_id'] for b in m.get('boundaries',[])}
    for r in m.get('source_enclosure',{}).get('applications',[]):
        if r.get('condition')=='open' or r.get('enclosure') in ('open','semi_open'):
            accessible.add(by_boundary.get(r['target_id'],r['target_id']))
    isolated=defaultdict(list)
    for s in sorted(spaces,key=lambda s:s['z_floor']):
        p=polys[s['id']]
        if not p.is_valid or p.area<=EPS or s['height']<=0:
            raise ValueError('无效空间 '+s['id'])
        role=s['role'].lower()
        if role not in SHAFT and s['id'] not in accessible and s['id'] not in extensions:
            if s['id'] in single:
                review.append(s['id']+' 整层单空间无门，未找到可通行核心筒，请核入口')
            elif s['height']<SHORT_HEAD and ROOF.match(s['floor_id']):
                review.append(s['id']+' 低矮屋面体无开口，核对是否属于房间')
            else:
                isolated[s['id'].split(':',1)[-1]].append(s['floor_id'])
        if role in CORE and s['z_floor']>levels[0]['z']+EPS and (s['id'].split(':',1)[-1],s['z_floor']) not in starts:
            below=[q for q in spaces if q['role'].lower() in CORE and
                   (q['role'].lower() in SHAFT)==(role in SHAFT) and
                   abs(q['z_floor']+q['height']-s['z_floor'])<EPS]
            if not any(overlay.intersection(p,polys[q['id']]).area>AREA_EPS for q in below):
                must.append(f"{s['id']} 在 z={s['z_floor']:.2f} 以下无衔接")
    if isolated:
        must.append('没有门、洞口或开敞边  '+'，'.join(ranges(v)+':'+k for k,v in isolated.items()))
    for lev in levels:
        fs=lev['records']
        f=max(fs,key=lambda r:sh.Polygon(r['footprint']).area)
        z=lev['z']
        end=z+f['height']
        selected=[s for s in spaces if s['z_floor']<=z+EPS<s['z_floor']+s['height']]
        members=[polys[s['id']] for s in selected]
        union=overlay.union_all(members)
        footprint=overlay.union_all([sh.Polygon(r['footprint'],r.get('footprint_holes',[])) for r in fs])
        gap=overlay.difference(footprint,union)
        if gap.area>AREA_EPS:
            must.append(f"{f['id']} 层内空缺 {gap.area:.2f}㎡，中心 {point(gap)}")
        if sum(p.area for p in members)-union.area>AREA_EPS:
            tree=sh.STRtree(members)
            for i,j in tree.query(members,predicate='intersects').T:
                if i<j and overlay.intersection(members[i],members[j]).area>AREA_EPS:
                    must.append(f"重叠 {selected[i]['id']} 与 {selected[j]['id']}")
        mid=[p for p,s in zip(members,selected) if s['z_floor']+s['height']>(z+end)/2]
        name=f['id'].split('~')[0]
        lev.update(id=name,end=end,shape=overlay.union_all(mid) if mid else union,spaces=selected,polys=members,
                   fp=sh.Polygon(f['footprint']),roof=bool(ROOF.match(name)),
                   opens=[o for o in m['openings'] if z-EPS<=min(v[2] for v in o['vertices'])<end-EPS])
    for a,b in zip(levels,levels[1:]):
        if b['z']>max(r['height']+a['z'] for r in a['records'])+EPS:
            must.append(f"{a['id']} 与 {b['id']} 之间楼层断开")
    return levels


def point(p):
    return '(%g,%g)'%(round(p.centroid.x,2),round(p.centroid.y,2))


def registration(mesh,m,pack,levels,must):
    if pack and pack['mesh_frame']['mesh_sha256']==mesh.mesh_sha256:
        frame=pack['mesh_frame']
        rows=pack['outlines']
    else:
        frame,pts=prep.frame_for(mesh)
        rows,_=prep.outlines(mesh,frame,pts)
    try:
        model=validate_mesh_frame(m.get('mesh_frame'))
        if model['mesh_sha256']!=mesh.mesh_sha256:
            raise ValueError('GLB 摘要不符')
    except ValueError:
        must.append('缺少有效 mesh_frame 或网格摘要不符，轮廓和立面仅作估算')
        model=None
    if not rows:
        return model,[]
    if model is None:
        main=max(rows,key=lambda r:r['z'][1]-r['z'][0])
        sample=levels[len(levels)//2]['fp']
        angle=long_axis(sample)
        # Estimate placement only for visual review. Never write it into the source.
        candidates=[]
        for yaw in (angle,angle+180):
            p=affinity.rotate(prep.polygon(main),yaw,origin=(0,0))
            dx,dy=sample.centroid.x-p.centroid.x,sample.centroid.y-p.centroid.y
            trial=affinity.translate(affinity.rotate(prep.polygon(rows[0]),yaw,origin=(0,0)),dx,dy)
            candidates.append((overlay.intersection(trial,levels[0]['shape']).area,yaw,dx,dy))
        _,angle,dx,dy=max(candidates)
        dz=levels[0]['z']
    else:
        angle=model['yaw_degrees']-frame['yaw_degrees']
        tx,ty,tz=frame['translation_m']
        t=affinity.rotate(sh.Point(tx,ty),angle,origin=(0,0))
        dx,dy,dz=np.subtract(model['translation_m'],[t.x,t.y,tz])
    transformed=[(r['z'][0]+dz,r['z'][1]+dz,affinity.translate(
        affinity.rotate(prep.polygon(r),angle,origin=(0,0)),dx,dy)) for r in rows]
    if model is None:
        t=affinity.rotate(sh.Point(*frame['translation_m'][:2]),angle,origin=(0,0))
        model=dict(frame,yaw_degrees=(frame['yaw_degrees']+angle+180)%360-180,
                   translation_m=[t.x+dx,t.y+dy,frame['translation_m'][2]+dz])
    return model,transformed


def long_axis(p):
    pairs=list(segments(p.minimum_rotated_rectangle))
    a,b=max(pairs,key=lambda ab:math.dist(*ab))
    return (math.degrees(math.atan2(b[1]-a[1],b[0]-a[0]))+90)%180-90


def compare(levels,rows,must):
    hits=[]
    bad=[]
    for l in levels:
        if l['roof']:
            continue
        z=(l['z']+l['end'])/2
        ref=next((p for lo,hi,p in rows if lo<=z<hi),None)
        if ref is None:
            continue
        actual=l['shape']
        l['mesh']=ref
        bad.append(overlay.intersection(actual,ref).area/overlay.union(actual,ref).area<IOU_BAD and
                   actual.centroid.distance(ref.centroid)>SHIFT_M)
        for label,a,b in [('模多',actual,ref),('网多',ref,actual)]:
            diff=overlay.difference(a,b)
            for core in sh.get_parts(diff.buffer(-DEPTH/2,join_style=2)):
                part=overlay.intersection(core.buffer(DEPTH/2,join_style=2),diff)
                if part.geom_type!='Polygon':
                    continue
                if part.area<DIFF_AREA or overlay.difference(part,b.buffer(DEPTH)).area<AREA_EPS:
                    continue
                # Measure depth normal to the nearest side; width along it.
                c=part.centroid
                x,y,X,Y=part.bounds
                u,v,U,V=a.bounds
                offsets=dict(South=abs(y-v),North=abs(Y-V),East=abs(X-U),West=abs(x-u))
                side=min(offsets,key=offsets.get)
                width,depth=(X-x,Y-y) if side in ('North','South') else (Y-y,X-x)
                old=next((h for h in hits if h['label']==label and overlay.intersection(h['part'],part).area>
                          MATCH_AREA*max(h['part'].area,part.area)),None)
                if old:
                    old['ids'].append(l['id'])
                else:
                    hits.append(dict(label=label,side=side,part=part,width=width,depth=depth,
                                     ids=[l['id']],level=l))
    if bad and sum(bad)>len(bad)/2:
        must.append('配准后多数层的主体中心与外轮廓整体偏离网格')
    hits.sort(key=lambda h:-h['part'].area)
    return hits


def facade(levels):
    stats=[]
    entries=set()
    for l in levels:
        area=defaultdict(float)
        glass=defaultdict(float)
        for a,b in segments(l['shape']):
            area[wall_side(a,b,l['shape'])]+=math.dist(a,b)*(l['end']-l['z'])
        for o in l['opens']:
            if not o.get('exterior'):
                continue
            v=o['vertices']
            a,b=max(((a,b) for a in v for b in v),key=lambda ab:math.dist(ab[0][:2],ab[1][:2]))
            side=wall_side(a,b,l['shape'])
            o['_side']=side
            if o['kind']=='window':
                glass[side]+=math.dist(a[:2],b[:2])*(max(q[2] for q in v)-min(q[2] for q in v))
            elif l is levels[0] and side:
                entries.add(side)
        stats.append({s:round(100*glass[s]/area[s],1) if area[s] else None for s in SIDE})
    info=[]
    for s in SIDE:
        groups=[]
        for l,ratios in zip(levels,stats):
            val=ratios[s]
            if not groups or (val!=groups[-1][0][0] and
                    (not val or not groups[-1][0][0] or
                     max(groups[-1][0]+[val])-min(groups[-1][0]+[val])>RATIO_GROUP)):
                groups.append(([],[]))
            groups[-1][0].append(val)
            groups[-1][1].append(l['id'])
        def ratio(v):
            if v[0] is None:
                return ' 无外墙'
            if v[0]<ZERO:
                return ' 无窗'
            return f' {min(v):g}–{max(v):g}%' if max(v)>min(v) else f' {v[0]:g}%'
        info.append(SIDE[s]+'窗墙比 '+'，'.join(ranges(ids)+ratio(v) for v,ids in groups))
    info.append('首层出入口 '+'，'.join(SIDE[s]+('有' if s in entries else '无') for s in SIDE))
    return info,stats


def identical(levels,drawings):
    groups=defaultdict(list)
    for l in levels:
        sig=tuple(sorted(sh.normalize(p).wkb for p in l['polys']))
        groups[sig].append(l)
    info=[]
    for group in groups.values():
        if len(group)<2:
            continue
        unknown=[]
        for l in group:
            num=re.search(r'\d+',l['id'])
            refs=[r for s in l['spaces'] if s['floor_id']==l['id'] for r in s.get('source_refs',[])
                  if isinstance(r,str) and r.strip().lower().startswith('drawing:')]
            if drawings and num and all(floor_range(p.name) for p in drawings):
                covered=any(lo<=int(num[0])<=hi for lo,hi in map(floor_range,[p.name for p in drawings]))
            else:
                covered=bool(refs)
            if not covered:
                unknown.append(l['id'])
        if unknown:
            info.append(f"{ranges(unknown)} 无对应图纸依据，布局相同组 {ranges(l['id'] for l in group)}")
    return info


def badge(draw,xy,text):
    x,y=xy
    draw.rounded_rectangle((x-15,y-10,x+15,y+10),radius=5,fill='#882342')
    draw.text((x,y),text,anchor='mm',fill='white',font=ImageFont.load_default(size=13))


def drawing_review(path,levels):
    im=Image.open(path).convert('RGB')
    box=prep.drawing_box(im)
    scope=floor_range(path.name)
    candidates=[]
    for l in levels:
        num=re.search(r'\d+',l['id'])
        has_ref=any(any(str(r).startswith('drawing:') for r in s.get('source_refs',[])) for s in l['spaces'])
        if (scope and num and scope[0]<=int(num[0])<=scope[1]) or (not scope and has_ref):
            candidates.append(l)
    if not candidates or not box:
        return None
    l=max(candidates,key=lambda l:len(l['spaces']))
    x,y,X,Y=box
    angle=math.radians(long_axis(l['fp']))
    basis=np.array([[math.cos(angle),math.sin(angle)],[-math.sin(angle),math.cos(angle)]])
    if Y-y>X-x:
        basis=basis[::-1]
    pts=sh.get_coordinates(l['fp']) @ basis.T
    lo,hi=pts.min(0),pts.max(0)
    # Resolve rectangular symmetry by comparing model interior lines with image ink.
    walls=overlay.difference(overlay.union_all([p.boundary for p in l['polys']]),l['shape'].boundary)
    samples=sh.get_coordinates(sh.line_interpolate_point(walls,np.arange(0,walls.length,.15)))
    dist=prep.nd.distance_transform_edt(np.asarray(im.convert('L'))>190)
    best=None
    for sign in ([1,-1],[-1,-1],[1,1],[-1,1]):
        scales=np.array([X-x,Y-y])/(hi-lo)*sign
        matrix=np.diag(scales)@basis
        offset=np.array([x+X,y+Y])/2-(hi+lo)/2*scales
        pix=samples@matrix.T+offset
        score=np.mean(prep.nd.map_coordinates(dist,pix.T[::-1],order=1,cval=100)<4) if len(pix) else 0
        if not best or score>best[0]:
            best=(score,matrix,offset)
    _,matrix,offset=best
    def px(p):
        return (matrix@p[:2]+offset).round(3).tolist()
    def world(u,v):
        return np.linalg.solve(matrix,np.array([u,v])-offset).round(2).tolist()
    plan=dict(floor_id=l['id'],footprint_pixels=[px(q) for q in l['fp'].exterior.coords[:-1]],
              x_anchors=[[x,0],[X,float(hi[0]-lo[0])]],y_anchors=[[y,float(hi[1]-lo[1])],[Y,0]],
              partitions=[],openings=[])
    draw=ImageDraw.Draw(im,'RGBA')
    for i,line in enumerate(sh.get_parts(walls)):
        if line.geom_type!='LineString':
            continue
        points=[px(q) for q in line.coords]
        plan['partitions'].append(dict(id=str(i),points=points))
        draw.line([tuple(q) for q in points],fill=(0,146,216,175),width=3)
    for o in l['opens']:
        if not o['exterior']:
            a,b=max(((a,b) for a in o['vertices'] for b in o['vertices']),key=lambda t:math.dist(t[0][:2],t[1][:2]))
            plan['openings'].append(dict(id=o['id'],kind=o['kind'],p1=px(a),p2=px(b)))
    report=drawing_differences(Image.open(path),plan)
    supported=walls.buffer(WALL_NEAR)
    stairs=overlay.union_all([p for s,p in zip(l['spaces'],l['polys']) if s['role']=='stairwell'])
    hits=[]
    for r in report['items']:
        if r['type'] not in ('undeclared_wall_line','declared_divider_with_little_ink'):
            continue
        vertical=r['axis']=='vertical'
        u,v=r['x_px'],r['y_px']
        p,q=([(u,v[0]),(u,v[1])] if vertical else [(u[0],v),(u[1],v)])
        a,b=world(*p),world(*q)
        if math.dist(a,b)<WALL_M or r.get('ink_fraction',0)>LOW_INK:
            continue
        line=sh.LineString([a,b])
        if r['type']=='undeclared_wall_line':
            if overlay.intersection(line,overlay.union(supported,stairs)).length>=SUPPORT*line.length:
                continue
        else:
            trace=np.linspace(p,q,100)
            if np.mean(prep.nd.map_coordinates(dist,trace.T[::-1],order=1)<WALL_NEAR*min(abs(scales)))>=SUPPORT:
                continue
        typ='图有线' if r['type']=='undeclared_wall_line' else '模有墙、图迹弱'
        hits.append((math.dist(a,b),p,q,f"{path.name} 对 {l['id']} {typ} {a}–{b}"))
    # Brokers often draw long, interrupted demising lines. Do not call these walls.
    ink=np.asarray(Image.open(path).convert('L'))<205
    for vertical in (False,True):
        ppm=abs(scales[int(vertical)])
        mask=ink.T if vertical else ink
        mask=prep.nd.maximum_filter1d(mask,3,axis=0)
        mask=prep.nd.binary_opening(mask,structure=np.ones((1,max(2,round(TRACE_DASH*ppm)))))
        closed=prep.nd.binary_closing(mask,structure=np.ones((1,max(2,round(TRACE_GAP*ppm)))))
        run=max(3,round(TRACE_M*ppm))
        traces=prep.nd.binary_opening(closed,structure=np.ones((1,run)))
        for rows,cols in prep.nd.find_objects(prep.nd.label(traces)[0]):
            at=(rows.start+rows.stop)//2
            p,q=[(at,k) if vertical else (k,at) for k in (cols.start,cols.stop-1)]
            a,b=world(*p),world(*q)
            line=sh.LineString([a,b])
            if overlay.intersection(line,l['fp'].buffer(-WALL_NEAR)).length<TRACE_M-WALL_NEAR:
                continue
            if overlay.intersection(line,supported).length>=SUPPORT*line.length:
                continue
            free=overlay.difference(overlay.intersection(line,l['fp']),overlay.union(supported,stairs))
            if free.is_empty or max(t.length for t in sh.get_parts(free))<TRACE_M:
                continue
            if mask[at,cols].mean()<SUPPORT:
                continue
            if any(overlay.intersection(line,sh.LineString([world(*u),world(*v)]).buffer(WALL_NEAR)).length
                   >=SUPPORT*line.length for _,u,v,_ in hits):
                continue
            hits.append((line.length,p,q,f"{path.name} 对 {l['id']} 图有长线（可含虚线） {a}–{b}"))
    return im,hits


def outline_picture(levels,hits,out):
    selected=[]
    for h in hits:
        if h['level']['id'] not in [l['id'] for l in selected]:
            selected.append(h['level'])
    if not selected:
        selected=[l for l in levels if 'mesh' in l][:1]
    if not selected:
        return
    cols=min(2,len(selected))
    rows=math.ceil(len(selected)/cols)
    w,h=1200//cols,min(520,1200//rows)
    im=Image.new('RGB',(cols*w,rows*h),'white')
    draw=ImageDraw.Draw(im,'RGBA')
    for i,l in enumerate(selected):
        x,y,X,Y=l['shape'].union(l['mesh']).bounds
        scale=min((w-54)/(X-x),(h-65)/(Y-y))
        u,v=i%cols*w,i//cols*h
        def px(p):
            return u+27+(p[0]-x)*scale,v+h-26-(p[1]-y)*scale
        draw.text((u+12,v+5),l['id']+'    mesh = orange    model = blue',fill='black',font=ImageFont.load_default(size=16))
        for p,color in [(l['mesh'],'#ed831b'),(l['shape'],'#007fb0')]:
            for a,b in segments(p):
                draw.line([px(a),px(b)],fill=color,width=3)
        for j,item in enumerate(hits,1):
            if item['level'] is l:
                geom=item['part']
                draw.polygon([px(q) for q in geom.exterior.coords],fill=(200,15,50,65))
                badge(draw,px(geom.representative_point().coords[0]),'A'+str(j))
    im.save(out/'outline.png')
    return 'outline.png'


def elevations(mesh,frame,levels,out):
    if not frame:
        return []
    pts=np.vstack([v for _,v,_ in mesh._operation_parts(frame['yaw_degrees'],None)[0]])+frame['translation_m']
    bounds=[pts.min(0),pts.max(0)]
    files=[]
    for i,pair in enumerate([('South','North'),('East','West')],1):
        views=[]
        for side in pair:
            im=prep.render(mesh,frame,bounds,side,out,900)
            _,axis,_,_,pixel=prep.camera(bounds,side,900)
            draw=ImageDraw.Draw(im,'RGBA')
            for l in levels:
                y=pixel(0,l['z'])[1]
                draw.text((im.width-39,y),l['id'],fill='black',stroke_width=1,stroke_fill='white')
                for o in l['opens']:
                    if o.get('_side')==side:
                        draw.polygon([pixel(p[axis],p[2]) for p in o['vertices']],
                                     outline='#ff3838' if o['kind']=='window' else '#ffea00',width=2)
            views.append(im)
        joint=Image.new('RGB',(sum(im.width for im in views),max(im.height for im in views)),'white')
        joint.paste(views[0]);joint.paste(views[1],(views[0].width,0))
        joint.thumbnail((1200,1200))
        files.append(f'elevation{i}.jpg')
        joint.save(out/files[-1],quality=94)
    return files


def audit(a,report):
    must,review=report['必须改'],report['请核对']
    m=prep.read(a.model)
    if m.get('validation',{}).get('status')!='pass' or m.get('validation',{}).get('findings'):
        must.append('几何校验未通过或无通过记录 '+str(m.get('validation',{}).get('findings',[]))[:300])
    if m.get('source_model_sha256') and m['source_model_sha256']!=_digest(
            {k:v for k,v in m.items() if k!='source_model_sha256'}):
        must.append('模型内容与 SDK 保存摘要不一致，重新构建并校验')
    levels=level_data(m,must,review)
    count=declared_count(prep.read(a.declaration)) if a.declaration else None
    floors=[l for l in levels if numbered(l['id'])]
    if count and len(floors)!=count:
        must.append(f'声明 {count} 层，识别到地上 {len(floors)} 层（不计屋面和贯通体）')
    mesh=prep.MeshObservation(a.mesh)
    pack=prep.read(a.pack) if a.pack else None
    frame,rows=registration(mesh,m,pack,levels,must)
    heights=np.concatenate([v[:,2] for _,v,_ in mesh._operation_parts(0,None)[0]])
    height=np.ptp(heights)
    if frame and abs(heights.min()+frame['translation_m'][2]-levels[0]['z'])>Z_SHIFT:
        must.append('模型与网格底部标高整体偏离超过 '+str(Z_SHIFT)+' m')
    model_top=max(s['z_floor']+s['height'] for s in m['spaces'])-levels[0]['z']
    if abs(height-model_top)>max(HEIGHT_M,HEIGHT_REL*height):
        must.append(f'总高 {model_top:.2f} m，网格 {height:.2f} m')
    hits=compare(levels,rows,must)
    for i,h in enumerate(hits,1):
        p=h['part']
        review.append(f"A{i} {ranges(h['ids'])} {SIDE[h['side']]}{h['label']} 中心{point(p)} 深{h['depth']:.1f} 宽{h['width']:.1f}，{p.area:.1f}㎡")
    pics=report['图片']
    outline=outline_picture(levels,hits,a.out)
    if outline:
        pics.append(outline)
    sheets=[]
    walls=[]
    for path in a.drawing:
        result=drawing_review(path,levels)
        if result is None:
            review.append(path.name+' 未找到可比层或图框')
            continue
        im,items=result
        sheets.append(im)
        walls.extend([(item,im) for item in items])
    for j,((_,p,q,msg),im) in enumerate(sorted(walls,key=lambda v:-v[0][0])[:MAX_WALL],1):
        draw=ImageDraw.Draw(im)
        draw.line([p,q],fill='#db2843',width=3)
        badge(draw,np.mean([p,q],axis=0),f'B{j}')
        review.append(f'B{j} {msg}')
    if sheets:
        sheet=Image.new('RGB',(max(im.width for im in sheets),sum(im.height for im in sheets)),'white')
        y=0
        for im in sheets:
            sheet.paste(im,(0,y))
            y+=im.height
        sheet.thumbnail((1200,1200))
        sheet.save(a.out/'plan.png')
        pics.append('plan.png')
    info,stats=facade(levels)
    review.extend(info)
    review.extend(identical(levels,a.drawing))
    report['楼层']=[dict(id=l['id'],z=l['z'],窗墙比百分数=r) for l,r in zip(levels,stats)]
    pics.extend(elevations(mesh,frame,levels,a.out))


def main():
    ap=argparse.ArgumentParser()
    for field in ('model','mesh','out','declaration','pack'):
        ap.add_argument('--'+field,type=Path,required=field in ('model','mesh','out'))
    ap.add_argument('--drawing',type=Path,action='append',default=[])
    a=ap.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    report={'必须改':[],'请核对':[],'图片':[]}
    try:
        audit(a,report)
    except (KeyError,ValueError,TypeError,sh.errors.GEOSException) as exc:
        report['必须改'].append('校验未完成，请检查数据结构或几何')
    prep.write(a.out/'check.json',report)
    with (a.out/'history.jsonl').open('a',encoding='utf8') as f:
        f.write(json.dumps({k:report[k] for k in ('必须改','请核对')},ensure_ascii=False)+'\n')
    lines=[]
    for col in ('必须改','请核对'):
        items=report[col]
        lines.append(f'【{col}】{len(items)} 条')
        limit=MAX_LINES-len(lines)-(4 if col=='必须改' else 2)
        lines.extend(' '.join(item.splitlines()) for item in items[:limit])
        if len(items)>limit:
            lines.append(f'另 {len(items)-limit} 条见 check.json')
    lines.append('图中蓝线为模型墙，立面红窗黄门，方向按模型 XY。 '+' '.join(report['图片']))
    print('\n'.join(lines))
    return int(bool(report['必须改']))


if __name__=='__main__':
    raise SystemExit(main())
