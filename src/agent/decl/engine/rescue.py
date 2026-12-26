"""局部修复只改内存副本，不改原稿或备料。"""
import overlay
import reading_policy as policy
import math,re
from collections import defaultdict,Counter
import shapely as sh
from topology import mm,parts

GRID=.001
WIDTH=.02
AREA=.05
END=.05

def thin(p):
    return p.area<=AREA+1e-9 and p.buffer(-WIDTH/2).is_empty

def residual(p):
    return all(thin(g) for g in parts(p))

def grid(p):
    # 保留环起点和方向，避免无关楼层重新编号。
    q=sh.set_precision(p,GRID,mode='pointwise')
    if not q.is_valid:
        q=sh.set_precision(p if p.is_valid else sh.make_valid(p),GRID)
    return sh.set_precision(sh.remove_repeated_points(q).simplify(0),0)

def snap_edges(rooms,out):
    import check
    edges=[sh.LineString([a,c]) for a,c in check.segments(out) if a[0]!=c[0] and a[1]!=c[1]]
    if not edges:return rooms
    tree=sh.STRtree(edges)
    result=dict(rooms)
    for n,(role,p) in rooms.items():
        if p is None:continue
        pts=list(p.exterior.coords)[:-1]
        for i,a in enumerate(pts):
            c=pts[i-1]
            line=sh.LineString([a,c])
            for j in tree.query(line,predicate='dwithin',distance=WIDTH):
                wall=edges[j]
                if not wall.buffer(WIDTH+1e-8).covers(line):continue
                uv=[wall.interpolate(wall.project(sh.Point(pt))).coords[0] for pt in (a,c)]
                if math.dist(*uv)>.01:
                    pts[i],pts[i-1]=uv
                    break
        q=sh.Polygon(pts,p.interiors)
        if q.is_valid and q.area:result[n]=(role,q)
    return result

def split_holes(p):
    # GEOS 允许孔与外圈相切，SDK 不接受。穿过孔心分片。
    for h in p.interiors:
        if not p.exterior.intersects(h):continue
        x,y=sh.Polygon(h).representative_point().coords[0]
        a,b,c,d=p.bounds
        for mask in (sh.box(a-1,b-1,mm(x),d+1),sh.box(a-1,b-1,c+1,mm(y))):
            pieces=[*parts(overlay.intersection(p,mask)),*parts(overlay.difference(p,mask))]
            if pieces and all(len(t.interiors)<len(p.interiors) for t in pieces):
                for t in pieces:yield from split_holes(t)
                return
    yield p

def collapse(a,c,locked=None):
    a,c=sorted((a,c))
    if locked is not None and locked(c)>locked(a):return c,a
    return a,c


def partition(b,k,cells,out,locked=None):
    """在同一组节点消短边，复原外框，保留斜墙上的 T 形接点。"""
    import check
    from shapely.ops import transform
    mapping={}
    flat={n:grid(r['p']) for n,r in cells.items()}
    for p in flat.values():
        for a,c in check.segments(p):
            if a!=c and math.dist(a,c)<.01-1e-9:
                a,c=collapse(a,c,locked)
                mapping[c]=a
    def move(x,y):
        if isinstance(x,tuple):raise TypeError
        while (x,y) in mapping:x,y=mapping[x,y]
        return x,y
    new={}
    for n,r in cells.items():
        p=flat[n]
        if mapping:
            p=transform(move,p)
            if not p.is_valid:p=sh.make_valid(p)
        group=sorted((t for q in parts(p) for t in split_holes(q)),key=lambda q:-q.area)
        if not group:continue
        for i,q in enumerate(group):
            name=n if not i else n+'_'+str(i+1)
            while name in new or i and name in cells:name+='_'
            new[name]=dict(r,p=q if len(group)==1 else grid(q))
        if len(group)>1:b.review.append(f'{k}.{n} 内孔碰到外圈，沿孔分片保留')
    if not new:return out
    for name in list(new):
        if new[name]['p'].is_empty:new.pop(name)
    if not new:return out
    # 共线拼接处不能只移一侧端点。按毫米网格统一打断，面片归给原占用者。
    shapes=[r['p'] for r in new.values()]
    union=overlay.union_all(shapes)
    if mapping or sum(p.area for p in shapes)-union.area>1e-8 or not union.equals(out) and not sh.coverage_is_valid(shapes):
        new=network(new,out,locked)
    short_edges(new,locked)
    for name in list(new):
        if new[name]['p'].is_empty:
            new.pop(name)
    for name in sorted(cells.keys()-new.keys()):
        r=cells[name]
        if not any(other['base']==r['base'] for other in new.values()):
            drop(b,'核心筒' if r['core'] else '房间',k+'.'+name,'消除短边后无独立面积')
    if not new:return out
    cells.clear()
    cells.update(new)
    taken=overlay.union_all([r['p'] for r in cells.values()],grid_size=GRID)
    if taken.equals(out):return out
    blocks=list(parts(taken))
    if len(blocks)==1:return grid(blocks[0])
    ordered=list(sh.get_parts(out))
    blocks.sort(key=lambda g:next((i for i,t in enumerate(ordered) if t.covers(g.representative_point())),len(ordered)))
    return sh.MultiPolygon([grid(q) for q in blocks])


def prepare_layouts(b):
    """分区完成后收回斜外墙反折的薄刺，并合并井梯零头。"""
    seen=set()
    for l in b.levels:
        layout=l['layout']
        if id(layout) in seen:continue
        seen.add(id(layout))
        cells=layout['cells']
        before={n:r['p'].wkb for n,r in cells.items()}
        out=layout['plan']['out']
        for r in cells.values():
            excess=overlay.difference(r['p'],out)
            if excess.area<=1e-9 or not residual(excess):continue
            clipped=overlay.intersection(r['p'],out)
            if clipped.geom_type!='GeometryCollection':continue
            group=sorted(parts(clipped),key=lambda p:-p.area)
            if group and all(residual(t) for t in group[1:]):r['p']=group[0].simplify(0)
        merge_fragments(b,l['template'],cells)
        if before!={n:r['p'].wkb for n,r in cells.items()}:
            layout.update(b.layout_cells(l['template'],layout['plan'],cells,layout['removed']))
    for l in b.levels:
        l['owners']={s['id']:bid for bid,block in b.blocks(l) for s in block['spaces']}


def merge_fragments(b,k,cells):
    """井梯主体还在时，把裁出来的小零头交还给共边最长的邻房。"""
    for name in list(cells):
        r=cells[name]
        main=cells.get(r['base'])
        if not r['core'] or name==r['base'] or main is None:continue
        from declare import role_name
        if role_name(r.get('role',''))=='atrium':continue
        p=r['p']
        if p.area>1.:continue
        # 为避开相切内孔而分片的同一核心仍共墙，不能吞掉它们之间的门。
        if any(n!=name and c['base']==r['base'] and
               overlay.intersection(p.boundary,c['p'].boundary).length>.01 for n,c in cells.items()):continue
        candidates=[]
        for n,c in cells.items():
            if n==name or c['base']==r['base']:continue
            shared=overlay.intersection(p.boundary,c['p'].boundary).length
            if shared<.01:continue
            q=overlay.union(p,c['p'])
            if q.geom_type=='Polygon' and q.is_valid:
                candidates.append((not c['core'],shared,n,q))
        # 只有一个邻房时，共墙可能是这片唯一的门位；保留分片交给贯通兜底。
        if len(candidates)<2:continue
        _,_,neighbor,q=max(candidates)
        cells[neighbor]['p']=q.simplify(0)
        cells.pop(name)
        drop(b,'井梯零头',k+'.'+name,'主体保留，小片并入 '+neighbor)

def drop(b,kind,where,why,side='',area=0):
    if not re.search('[一-龥]',why) or re.search('Exception|Traceback|Error:|^\\{',why):why='边界、尺寸或字段格式无效，请核对该项'
    # 成品重试时相同的附加洞口只计一次。
    seen=b.__dict__.setdefault('_removed',set())
    key=(kind,where,why)
    if key in seen:return
    seen.add(key)
    b.stats.setdefault('rescue',{}).setdefault('removed',[]).append(
        dict(kind=kind,where=where,reason=why,side=side,area=round(area,6)))

def soft(b):
    keep=[]
    for msg in b.errors.audit:
        if re.match(r'levels\[\d+\]\.z：.*(?:有间隙|重叠)',msg):
            keep.append(msg)
            continue
        path=msg.split('：')[0]
        if '.core.' in path:kind='核心筒'
        elif '.rooms.' in path:kind='房间'
        elif '.doors[' in path:kind='门'
        elif re.search(r'facades\.[SNEW]\[\d+\]$',path):kind='立面项'
        else:
            b.review.append('已略过无效设置，'+msg)
            continue
        drop(b,kind,path,msg[len(path)+1:])
    b.errors[:]=keep
    # 核心完全在外框之外时不会进入 partition，也须记到损失里。
    for name,(_,_,origin) in b.cores.items():
        if any(name in l['layout']['cells'] and l['layout']['cells'][name]['core'] for l in b.levels):continue
        local=b.aliases[origin,name]
        if not any(l['template'] in b.core_plans[name] for l in b.levels):
            # 只供别的模板引用的公用核心筒。被引用却一层也没落下，不能悄悄丢。
            raws=[b.plans[l['template']]['raw'] for l in b.levels if l['template'] in b.plans]
            refs={v for p in raws for v in (p.get('core'),p.get('$ref'),*((p['core'].get('$ref'),) if isinstance(p.get('core'),dict) else ())) if isinstance(v,str)}
            if origin in refs:drop(b,'核心筒',f'plans.{origin}.core.{local}','没有一层落下')
            continue
        role,p,_=b.cores[name]
        over=defaultdict(float)
        for l in b.levels:
            if l['template'] not in b.core_plans[name]:continue
            for n,c in l['layout']['cells'].items():
                w=overlay.intersection(c['p'],p).area
                if w>.05*p.area:over[c['base'],c['core']]+=w
        cover=max(over,key=over.get,default=None)
        auto=local in b.plans[origin].get('draft_names',set())|set(b.plans[origin].get('block_names',{}).values())
        if cover and (cover[1] or auto):
            b.review.append(f'plans.{origin}.core.{local} 的位置已是 {cover[0]}，按后者')
            continue
        drop(b,'核心筒',f'plans.{origin}.core.{local}','指定楼层内无有效截面'+(f'，位置上是 {cover[0]}' if cover else ''))
    for l in b.levels:
        layout=l['layout']
        for name in sorted(layout['removed']):
            k=l['template']
            if name in b.plans[k]['rooms']:
                drop(b,'房间',f"{l['id']} plans.{k}.rooms.{name}",'外框与优先房间裁剪后无剩余面积')

def inherit(b,plans):
    import shells
    try:return shells.inherit(plans)
    except (ValueError,TypeError,KeyError,AttributeError):
        clean=dict(plans)
        for k,p in plans.items():
            if not isinstance(p,dict) or '$ref' not in p:continue
            seen=set()
            key=k
            while isinstance(key,str) and key in plans and key not in seen and isinstance(plans[key],dict):
                if '$ref' not in plans[key]:break
                seen.add(key)
                key=plans[key]['$ref']
            else:
                clean[k]={n:v for n,v in p.items() if n!='$ref'}
                b.review.append(f"plans.{k} 引用不存在或循环的模板 {p['$ref']}，已保留本层字段")
        return shells.inherit(clean)

def core_scope(b,k,n,spec):
    from declare import selected_levels,fid
    value=spec.get('levels','*')
    if spec.get('through') and isinstance(value,str) and value.count('-')==1:
        start,end=map(fid,value.split('-'))
        levels=[v['id'] for v in sorted(b.levels,key=lambda l:l['z']) if v['part']==spec.get('part')]
        if start in levels and end in levels:value=levels[levels.index(start):levels.index(end)+1]
    try:
        return selected_levels(value,b.levels,b.review,
                               f'plans.{k}.core.{n}.levels',spec.get('part'))
    except (ValueError,TypeError):
        own={l['id'] for l in b.levels if l['template']==k}
        b.review.append(f'plans.{k}.core.{n} 层号范围无效，'+('暂限于本模板' if own else '暂按全楼贯通'))
        return own or {l['id'] for l in b.levels}

def defaults(data,pack):
    import declare
    notes=[]
    rows=data.get('levels')
    if not isinstance(rows,list) or not rows:return notes
    plans=data.get('plans')
    if not isinstance(plans,dict):plans=data['plans']={}
    def valid_height(row):
        try:return declare.num(row.get('h',row.get('height'))) > 0
        except (TypeError,ValueError,OverflowError):return False
    heights=[(j,r.get('h',r.get('height'))) for j,r in enumerate(rows) if isinstance(r,dict) and valid_height(r)]
    for i,row in enumerate(rows):
        if not isinstance(row,dict):continue
        if not valid_height(row):
            row['h']=min(heights,key=lambda p:abs(p[0]-i),default=(i,3))[1]
            notes.append(f"levels[{i}] 层高缺失或无效，暂取 {row['h']}m")
        if not isinstance(row.get('plan'),str):
            nearby=[(j,r['plan']) for j,r in enumerate(rows) if isinstance(r,dict) and isinstance(r.get('plan'),str)]
            row['plan']=min(nearby,key=lambda p:abs(p[0]-i),default=(i,next(iter(plans),'plan')))[1]
            notes.append(f"levels[{i}] 缺 plan，暂取 {row['plan']}")
        if not row.get('id'):
            row['id']='Level_'+str(i+1)
            notes.append(f'levels[{i}] 缺层号，暂用 '+row['id'])
        name=row['plan']
        if not isinstance(plans.get(name),dict):
            plans[name]={}
            notes.append(f'levels[{i}].plan 找不到模板 {name}，暂按备料补外框，请补 plans.{name} 或改 plan')
    for name,p in plans.items():
        if not isinstance(p,dict):continue
        if 'image' in p and not isinstance(p['image'],str):
            p.pop('image')
            notes.append(name+'.image 不是图纸名，已跳过')
        if not isinstance(p.get('dashed',[]),(list,str)):
            p.pop('dashed')
            notes.append(name+'.dashed 格式不明，已跳过')
        if not isinstance(p.get('doors',[]),list):
            p['doors']=[p['doors']]
        if p.get('outline') or '$ref' in p or pack.get('outlines') or p.get('image'):continue
        bounds=[]
        for field in ('rooms','core'):
            group=p.get(field,{})
            if not isinstance(group,dict):continue
            for v in group.values():
                try:
                    raw=v['box'] if isinstance(v,dict) else v[1] if len(v)==2 else v[1:]
                    bounds.append(declare.poly(raw))
                except Exception:pass
        box=pack.get('bounds')
        p['outline']=list(overlay.union_all(bounds).bounds) if bounds else [*box[0][:2],*box[1][:2]] if box else [0,0,1,1]
        notes.append(f'{name} 缺外框，暂按 {p["outline"]} 示意，请补 outline')
    return notes

def oid(l,o):
    return l['owners'][o['space']]+':door:'+o['id']

def area(o):
    return math.dist(o['p1'],o['p2'])*(o['z'][1]-o['z'][0])

def remove_opening(b,l,o,reason):
    key=oid(l,o)
    origin=b.origins.pop(key,None)
    detail=b.aperture_details.pop(key,{})
    kind=origin[3] if origin else detail.get('kind',o['kind'])
    name={'window':'窗','curtain':'幕墙','door':'门','open':'开敞段','louver':'百叶'}.get(kind,kind)
    row=origin[1] if origin else o.get('other_space') or '外墙'
    drop(b,name,f"{l['id']} {o['space']} {row} {o['id']} {o['p1']}→{o['p2']}",reason,
         row[0] if origin and kind in ('window','curtain') else '',area(o))
    l['opens'].remove(o)

def fit(b,l):
    fit_diagonal(b,l)
    for o in list(l['opens']):
        clip_opening(b,l,o)


def opening_spans(l,o,b=None):
    """每段必须同时落在两侧各一条直边上，不把折线的弦当墙。"""
    import check
    from shapely.geometry.polygon import orient
    layout=l['layout']
    edges=layout.setdefault('_opening_edges',{})
    for name in (o['space'],o['other_space']):
        if name not in edges:
            p=layout['cells'][name]['p'] if name else layout['plan']['out']
            edges[name]=list(check.segments(orient(p.simplify(0),1) if p.geom_type=='Polygon' else p.simplify(0)))
    a,c=o['p1'],o['p2']
    length=math.dist(a,c)
    if length<GRID-1e-9:return []
    line=sh.LineString([a,c])
    internal=None
    if o['other_space'] is None:
        contacts=layout.setdefault('_opening_contacts',{})
        name=o['space']
        levels=[level for level in (b.levels if b else [l])
            if min(l['z']+o['z'][1],level['z']+level['height'])-max(l['z']+o['z'][0],level['z'])>1e-7]
        # 标准层的同一分区复用测量；相邻独立体量随标高进入键。
        key=name,tuple(id(level['layout']) for level in levels if level is not l)
        if key not in contacts:
            p=layout['cells'][name]['p']
            contacts[key]=[edge for level in levels
                for n,r in level['layout']['cells'].items()
                if (level is not l or n!=name) and p.intersects(r['p'])
                for edge in check.segments(orient(r['p'].simplify(0),1))]
        internal=contacts[key]
    spans=[]
    for p,q in edges[o['space']]:
        size=math.dist(p,q)
        if not size:continue
        dx,dy=((q[i]-p[i])/size for i in (0,1))
        # 毫米网格可能把长共墙折成几段，沿真实边投影，不沿折线的弦切。
        if abs((c[0]-a[0])*dy-(c[1]-a[1])*dx)>length*.001:continue
        lo,hi=sorted((v[0]-p[0])*dx+(v[1]-p[1])*dy for v in (a,c))
        lo,hi=max(0,lo),min(size,hi)
        if hi-lo<GRID-1e-9:continue
        if any(line.distance(sh.Point(p[0]+dx*t,p[1]+dy*t))>.002 for t in (lo,hi)):continue
        for u,v in edges[o['other_space']]:
            if o['other_space'] is not None and any(abs((w[0]-p[0])*dy-(w[1]-p[1])*dx)>1e-7 for w in (u,v)):continue
            left,right=sorted((w[0]-p[0])*dx+(w[1]-p[1])*dy for w in (u,v))
            left,right=max(lo,left),min(hi,right)
            if right-left<GRID-1e-9:continue
            pts=[(p[0]+dx*t,p[1]+dy*t) for t in (left,right)]
            if o['other_space'] is None and any(sh.LineString([u,v]).distance(sh.Point(pt))>.002 for pt in pts):continue
            if (c[0]-a[0])*dx+(c[1]-a[1])*dy<0:pts.reverse()
            if not internal:
                if pts not in spans:spans.append(pts)
            else:
                # 用投影区间扣掉对着别房的部分，避免浮点坐标使线差集漏扣。
                cuts=[]
                for u,v in internal:
                    if (v[0]-u[0])*dx+(v[1]-u[1])*dy>=0:continue
                    coords=[u,v]
                    if any(abs((w[0]-p[0])*dy-(w[1]-p[1])*dx)>1e-7 for w in coords):continue
                    cuts.append(sorted((w[0]-p[0])*dx+(w[1]-p[1])*dy for w in (coords[0],coords[-1])))
                free=[(left,right)]
                for lo,hi in cuts:
                    free=[(a,b) for start,end in free for a,b in
                          ((start,min(end,lo)),(max(start,hi),end)) if b-a>=GRID-1e-9]
                for start,end in free:
                    pair=[(p[0]+dx*t,p[1]+dy*t) for t in (start,end)]
                    if (c[0]-a[0])*dx+(c[1]-a[1])*dy<0:pair.reverse()
                    if pair not in spans:spans.append(pair)
    return sorted(spans,key=lambda pts:line.project(sh.Point(pts[0])))


def clip_opening(b,l,o):
    line=sh.LineString([o['p1'],o['p2']])
    spans=opening_spans(l,o,b)
    if any(math.dist(o['p1'],a)<1e-7 and math.dist(o['p2'],z)<1e-7 for a,z in spans):return False
    choices=[(a,z,o['space']) for a,z in spans]
    if o['other_space'] is None:
        # 分区时毫米级窄片可能抢到宿主。沿同一外墙重新找实际占有者。
        for name,r in l['layout']['cells'].items():
            if name==o['space'] or r['p'].distance(line)>.002:continue
            choices.extend((a,z,name) for a,z in opening_spans(l,dict(o,space=name),b))
        occupied=[]
        spans=[]
        for a,z,name in sorted(choices,key=lambda v:-math.dist(v[0],v[1])):
            lo,hi=sorted(line.project(sh.Point(pt)) for pt in (a,z))
            if any(min(hi,v)-max(lo,u)>1e-7 for u,v in occupied):continue
            occupied.append((lo,hi))
            spans.append((a,z,name))
        spans.sort(key=lambda v:line.project(sh.Point(v[0])))
    else:spans=choices
    minimum=.01 if o['other_space'] is None else GRID
    spans=[(a,z,name) for a,z,name in spans if math.dist(a,z)>=minimum-1e-9]
    key=oid(l,o)
    if not spans:
        remove_opening(b,l,o,'两侧完整墙段裁切后不足最小尺寸')
        return True
    if o['kind']=='door':spans=[max(spans,key=lambda v:math.dist(v[0],v[1]))]
    origin=b.origins.get(key)
    detail=b.aperture_details.get(key)
    used={v['id'] for v in l['opens']}
    b.origins.pop(key,None)
    b.aperture_details.pop(key,None)
    for i,(a,z,name) in enumerate(spans):
        piece=dict(o,space=name,p1=list(a),p2=list(z))
        if i:
            name=o['id']+'_'+str(i+1)
            while name in used:name+='_' 
            used.add(name)
            piece['id']=name
            l['opens'].append(piece)
        else:first=piece
        if origin:b.origins[oid(l,piece)]=origin
        if detail:b.aperture_details[oid(l,piece)]=dict(detail)
    o.update(first)
    b.review.append(f'{key} 已按两侧完整墙段裁切'+(f'，保留 {len(spans)} 段' if len(spans)>1 else ''))
    return True


def fit_diagonal(b,l):
    layout=l['layout']
    segments=layout.setdefault('_segments',{})
    for o in list(l['opens']):
        a,c=o['p1'],o['p2']
        # 幕墙整段是表皮，保留其覆盖范围。开口在输出时与宿主使用同一绝对标高网格。
        if b.origins.get(oid(l,o),('', '',0,''))[3]=='curtain':
            if list(map(mm,a))==list(map(mm,c)) or mm(l['z']+o['z'][1])<=mm(l['z']+o['z'][0]):
                remove_opening(b,l,o,'幕墙裁切后不足一毫米')
            continue
        if area(o)<=0 or mm(l['z']+o['z'][1])<=mm(l['z']+o['z'][0]):
            remove_opening(b,l,o,'洞口宽度或高度不足一毫米')
            continue
        if o['kind']=='open' and oid(l,o) not in b.origins:continue
        diagonal=a[0]!=c[0] and a[1]!=c[1]
        if not diagonal:
            if list(map(mm,a))==list(map(mm,c)):remove_opening(b,l,o,'宽度不足一毫米')
            continue
        key=o['space'],o['other_space']
        if key not in segments:
            p=layout['cells'][key[0]]['p']
            other=layout['cells'][key[1]]['p'] if key[1] else layout['plan']['out']
            from facade import parts as lines
            segments[key]=list(lines(overlay.intersection(p.boundary,other.boundary)))
        line=sh.LineString([a,c])
        candidates=[wall for wall in segments[key] if wall.distance(line.centroid)<.002
                    and wall.buffer(.002).covers(line)]
        if not candidates:
            remove_opening(b,l,o,'不能定位共墙或外墙')
            continue
        wall=max(candidates,key=lambda v:v.length)
        if wall.length<2*END+GRID:
            remove_opening(b,l,o,'斜墙两端各留 5 厘米后无净宽')
            continue
        x,y=(wall.project(sh.Point(p)) for p in (a,c))
        lo,hi=sorted([x,y])
        # 收回端点时预留半个网格对角线，发布后仍留足 5 厘米。
        margin=min(END+GRID/math.sqrt(2),(wall.length-GRID)/2)
        if lo>=margin and hi<=wall.length-margin and wall.distance(line.centroid)<1e-8:continue
        u=max(margin,lo)
        v=min(wall.length-margin,hi)
        if v-u<GRID-1e-9:
            width=min(max(GRID,mm(hi-lo)),wall.length-2*margin)
            u=max(margin,min(lo,wall.length-margin-width))
            v=u+width
        if v-u<.01 and o['other_space'] is None:
            remove_opening(b,l,o,'斜墙端点收边后不足一厘米')
            continue
        # 只在内核内保留墙参数的精确投影，XYZ 发布时统一上毫米格。
        pts=[list(wall.interpolate(t).coords[0]) for t in (u,v)]
        o['p1'],o['p2']=pts if x<y else pts[::-1]

def advisories(b):
    if b.errors and getattr(b,'clipping_causes',None):b.errors[:0]=list(dict.fromkeys(b.clipping_causes))
    for msg in b.errors:
        b.review.append(msg)
    b.errors.clear()

def observations(b,B,items,c,reports,labels):
    """仅材料推读有差时登记冲突。用户原话和明确要求仍由账本逐项核数。"""
    import quantities
    verified={(x['check']['what'],x['check']['value']) for x in items if 'check' in x and x['nature']!='guess'}
    for what,value,message in getattr(b,'legacy_quantities',[]):
        if (quantities.KEYS[what],value) not in verified:b.review.append(message)
    replaced={i for v in items for i in v.get('replaces',[])}
    for x in items:
        if x['id'] in replaced or x['nature']!='fact' or 'check' not in x:continue
        if any(x['id'] in row.get('items',[]) for row in c['conflicts']):continue
        what=x['check']['what']
        estimate=not (x.get('from') or x.get('refs')) and re.search('估算|估计|资料估|推测',x['text'])
        if what not in ('height','floor_height','area','other') and not estimate:continue
        try:quantities.verify(B,dict(items=[x]),c,reports,labels)
        except ValueError as exc:
            text=quantities.advice(b,B,x['check'],labels) or str(exc).split('。')[0]
            b.review.append(text)
            conflict=dict(text=text,items=[x['id']])
            if x.get('refs'):conflict['refs']=x['refs']
            c['conflicts'].append(conflict)

def blank(b):
    """整层还有一大片没写用途的，点名补一句。小块已按位置推断。"""
    import check
    from declare import role_name
    rows={}
    for l in b.levels:
        plan=l['layout']['plan']
        own=plan.get('guess_names',set())|{'unassigned'}
        if plan.get('implicit_rest'):own=own|{'open','余区'}
        cells=l['layout']['cells'].values()
        total=sum(v['p'].area for v in cells)
        left=[v['p'] for v in cells if v['base'] in own and not v.get('over') and role_name(v['role'])=='unknown']
        size=sum(p.area for p in left)
        if size<60 or size<.15*total:continue
        rows.setdefault(l['template'].split('@')[0],[]).append((l['id'],size,size/total,max(left,key=lambda p:p.area)))
    for k,items in rows.items():
        _,size,share,p=max(items,key=lambda t:t[1])
        x,y,X,Y=p.bounds
        policy.issue(b, 'unknown_use', f"plans.{k}：{check.ranges(i for i,*_ in items)} 有 {size:.0f}㎡（{share:.0%}）没写用途，最大一块在楼轴 X {x:.0f}–{X:.0f}、Y {y:.0f}–{Y:.0f}。"
                        '改法：在 rooms 里写明这块是什么，其余写 "余":["用途代码","rest"]，本来不该有的就缩 outline', plan=k, kind='hard')

def halls(b):
    """余区写成走廊，却是一大片，多半是丢了房间，或平面没画到外挑的那一段。"""
    import check
    from declare import canonical
    rows={}
    for l in b.levels:
        out=l['layout']['plan']['out'].boundary.buffer(.05)
        for v in l['layout']['cells'].values():
            if not v['rest'] or v['core'] or canonical(v['role']) not in ('circulation.general','circulation.corridor'):continue
            p=v['p']
            if p.area<100:continue
            fat=not p.buffer(-5).is_empty
            outside=2*p.area/p.length>3.5 and p.boundary.intersection(out).length>.3*p.length
            if not (fat and p.area>=150) and not outside:continue
            hard=fat and p.area>=300
            rows.setdefault((l['template'].split('@')[0],hard),[]).append((l['id'],p))
    for (k,hard),items in rows.items():
        _,p=max(items,key=lambda t:t[1].area)
        x,y,X,Y=p.bounds
        where=f"plans.{k}：{check.ranges(dict.fromkeys(i for i,_ in items))} 有一片 {p.area:.0f}㎡ 的余区写成了走廊，在楼轴 X {x:.0f}–{X:.0f}、Y {y:.0f}–{Y:.0f}"
        if hard:policy.issue(b, 'wide_hall', where+'，最宽处超过 10 米，不像走廊。改法：把里面的房间分出来；整片是一种用途就把余区改成那种用途，例如单元、商铺、停车、大堂、circulation.refuge 避难层', plan=k, box=list(p.bounds))
        else:b.review.append(where+'，又宽又贴着外墙，多半是平面没画到的那一段。请并进相邻房间，或写明用途')

def missing_core(b):
    """代码认出的楼梯和电梯，稿里那个位置既没画，也没说认错了。"""
    import paper
    from declare import role_name
    from blocks import numbers
    seen=set()
    for l in b.levels:
        plan=l['layout']['plan']
        c=plan.get('c')
        k=l['template'].split('@')[0]
        if not c or k in seen or not plan['raw'].get('image'):continue
        seen.add(k)
        d=next((t for t in b.pack['drawings'] if t['id']==c.get('drawing')),None) or next((t for t in b.pack['drawings'] if t['file']==c['file']),None)
        if not d:continue
        try:drop=set(numbers(plan['raw'].get('drop') or []))
        except (ValueError,TypeError):drop=set()
        cells=list(l['layout']['cells'].values())
        miss={'stairwell':[],'shaft':[]}
        for t in d.get('blocks',[]):
            kind={'stair.general':'stairwell','shaft.lift':'shaft'}.get(t.get('suggestion'))
            if not kind or t['id'] in drop or t['id'] in plan.get('block_names',{}):continue
            q=paper.geometry(paper.matrix(c),sh.Polygon(t['outer'],t.get('holes',[])))
            if q.intersection(plan['out']).area<.5*q.area:continue
            import plan_landing
            if plan_landing.occupied(cells,q):continue
            # A preparation hint can be explicitly reclassified. Require the
            # declared replacement to exist at this location before accepting it.
            declared=plan['raw'].get('use',{}).get(str(t['id']))
            if isinstance(declared,str) and sum(v['p'].intersection(q).area for v in cells
                    if role_name(v['role'])==role_name(declared))>=.3*q.area:continue
            if sum(v['p'].intersection(q).area for v in cells if role_name(v['role'])==kind)>=.3*q.area:continue
            if kind=='shaft' and any(role_name(v['role'])=='stairwell' and v['p'].intersection(q).area>.5*q.area for v in cells):continue
            miss[kind].append(t['id'])
        said=[('像楼梯' if kind=='stairwell' else '像电梯')+'的 '+'、'.join(ids) for kind,ids in miss.items() if ids]
        if not said:continue
        first=(miss['stairwell'] or miss['shaft'])[0]
        role='stair.general' if miss['stairwell'] else 'shaft.lift'
        text=f"plans.{k}：图 {d['id']} 上"+'，'.join(said)+f' 没有画。改法：照放大图补进 core，或写 "use":{{"{first}":"{role}"}}，认错了写 "drop":["{first}"]'
        if miss['stairwell']:policy.issue(b, 'missing_core', text, plan=k, drawing=d['id'])
        else:b.review.append(text)

def finish(b,stats):
    if b.errors and getattr(b,'clipping_causes',None):
        b.errors[:0]=list(dict.fromkeys(b.clipping_causes))
    report=b.stats.setdefault('rescue',{})
    groups=defaultdict(list)
    glass=Counter()
    for l in b.levels:
        for o in l['opens']:
            origin=b.origins.get(oid(l,o))
            if origin and origin[3] in ('window','curtain'):glass[origin[1][0]]+=area(o)
    blank(b)
    halls(b)
    missing_core(b)
    losses=Counter()
    for r in report.get('removed',[]):
        groups[r['kind'],r['reason']].append(r['where'])
        if r['side']:losses[r['side']]+=r['area']
    for side,lost in losses.items():
        share=lost/(glass[side]+lost)
        if share>.1:
            policy.issue(b, 'removed_glass', f'facades.{side} 已去掉窗和幕墙 {lost:.2f}㎡（{share:.1%}）。改法：核对 wall 两端、层号和沿墙起止距离', kind='processed')
    for (kind,why),where in groups.items():
        if kind=='附加洞口':
            detail=f'{len(where)} 处，首处 {where[0]}，逐项见 audit/result.json 的 rescue.removed'
        else:
            unique=list(dict.fromkeys(where))
            detail=unique[0]+(f' 等 {len(unique)} 处' if len(unique)>1 else '')
        msg=f'已去掉{kind} '+detail+'，原因 '+why
        if kind=='核心筒':
            policy.issue(b, 'removed_core', msg+'。改法：核对 core 的 box、levels 和相邻核心边界', kind='processed')
        else:b.review.append(msg)
    stats.update(b.stats)

def compile_building(b,plan,ws):
    import kernel
    # 有门的中庭分片保留；原 core 在相邻层上的等截面小片提前声明贯通。
    groups=defaultdict(list)
    for l in b.levels:
        for n,c in l['layout']['cells'].items():
            if c['core'] and n!=c['base'] and c['p'].area<=1.:
                groups[n,c['base'],c['role'],c['p'].normalize().wkb,l['part']].append(l)
    for (name,*_),levels in groups.items():
        run=[]
        for l in sorted(levels,key=lambda l:l['z']):
            if run and abs(run[-1]['z']+run[-1]['height']-l['z'])>1e-6:
                stack_fragments(b,[v['owners'][name]+':'+name for v in run])
                run=[]
            run.append(l)
        stack_fragments(b,[v['owners'][name]+':'+name for v in run])
    while True:
        for stack in getattr(b,'_fragment_stacks',[]):
            if not any(s['id']==stack['id'] for s in plan['continuous_spaces']):plan['continuous_spaces'].append(stack)
            b.spanning.update({bid+':'+stack['space']:stack['id']+':'+stack['space'] for bid in stack['instance_ids']})
        m,report=kernel.compile_plan(plan)
        if report['source_geometry_ready']:return m,report
        changed=False
        handled=set()
        for issue in kernel.issues(report):
            code=issue.get('code')
            raw=issue.get('reason','')
            why=next((v.split('，')[0] for k,v in kernel.REASONS.items() if k in raw),
                     kernel.HINTS.get(code,'边界或开口几何无效').split('，')[0])
            refs=issue.get('opening_ids') or issue.get('space_ids') or [issue.get('opening_id') or issue.get('space_id') or issue.get('floor_id')]
            if code=='source.vertical_continuity_decision_required' and stack_fragments(b,refs):
                handled.update(refs)
                changed=True
                continue
            if not any(refs):
                if changed:continue
                ref=next((k for k in kernel.index(b,plan) if ':' in k and k+':' in raw),None)
                if not ref:ref=kernel.locate(plan,issue)
                refs=[ref]
            # 相交的两房只修一侧；贯通判定的一串楼层则每层都要处理。
            targets=refs if code=='source.vertical_continuity_decision_required' or issue.get('opening_ids') else refs[-1:]
            for ref in targets:
                if not ref or ref in handled:continue
                handled.add(ref)
                if ':door:' in ref:
                    changed |= retry_opening(b,ref,why)
                elif ':' in ref:
                    other=refs[0] if len(refs)>1 and code!='source.vertical_continuity_decision_required' else None
                    same=twins(b,ref,other)
                    changed |= retry_space(b,ref,why,other)
                    for twin,peer in same:
                        if twin in handled:continue
                        handled.add(twin)
                        changed |= retry_space(b,twin,why,peer)
                elif code=='source.floor_coverage':
                    changed |= repair_floor(b,ref)
        if not changed:return m,report
        for l in b.levels:fit(b,l)
        plan.clear()
        plan.update(b.declaration())
        b.stats.setdefault('rescue',{}).setdefault('retries',[]).append(sorted(handled))


def stack_fragments(b,refs):
    """同一核心为避孔分成的相邻片，按原核心用途贯通，保留其共墙门。"""
    rows=[]
    for ref in refs:
        l,n=local(b,ref)
        if not l:return False
        c=l['layout']['cells'][n]
        if not c['core'] or n==c['base']:return False
        rows.append((l,n,c))
    if len(rows)<2:return False
    rows.sort(key=lambda row:row[0]['z'])
    first,name,cell=rows[0]
    if any(n!=name or c['base']!=cell['base'] or c['role']!=cell['role'] or not c['p'].equals(cell['p']) for l,n,c in rows):return False
    if any(abs(a['z']+a['height']-c['z'])>1e-6 or a['part']!=c['part'] for (a,_,_),(c,_,_) in zip(rows,rows[1:])):return False
    stacks=b.__dict__.setdefault('_fragment_stacks',[])
    members=[l['owners'][n] for l,n,c in rows]
    if any(s['space']==name and s['instance_ids']==members for s in stacks):return False
    from declare import evidence
    stacks.append(dict(id='FragmentStack_'+str(len(stacks)+1),space=name,instance_ids=members,
        **evidence('inference: '+cell['base'],'同一核心相邻层等截面分片贯通','中')))
    return True

def twins(b,ref,other=None):
    l,n=local(b,ref)
    if not l:return []
    p=l['layout']['cells'][n]['p']
    near=local(b,other)[1] if other else None
    result=[]
    for v in b.levels:
        c=v['layout']['cells'].get(n)
        if v is l or c is None or v['template'].split('@')[0]!=l['template'].split('@')[0] or not c['p'].equals(p):continue
        mine,other_cells=l['layout']['cells'],v['layout']['cells']
        if mine.keys()!=other_cells.keys() or not all(other_cells[k]['p'].equals(r['p']) for k,r in mine.items()):continue
        key=v['owners'][n]+':'+n
        result.append((key,v['owners'][near]+':'+near if near in v['owners'] else None))
    return result

def repair_floor(b,bid):
    """重铺一个块的未分配面片；保留原外框，不把大空缺直接从楼层剪掉。"""
    import declare
    done=b.__dict__.setdefault('_repaired_floors',set())
    if bid in done:return False
    done.add(bid)
    l=next((l for l in b.levels if bid in l['owners'].values()),None)
    if l is None:return False
    layout=l['layout']
    blocks=dict(b.blocks(l))
    block=blocks[bid]
    f=block['footprint']
    shell=sh.Polygon(f['vertices'],f['holes'])
    group={n:r for n,r in layout['cells'].items() if l['owners'][n]==bid}
    fresh=network(group,shell)
    if fresh.keys()!=group.keys():return False
    shapes=[r['p'] for r in fresh.values()]
    if not residual(overlay.symmetric_difference(shell,overlay.union_all(shapes))):return False
    spaces=[dict(s,**declare.shape(fresh[s['id']]['p'])) for s in block['spaces']]
    blocks[bid]=dict(block,spaces=spaces)
    l['layout']=dict(layout,cells={**layout['cells'],**fresh},blocks=list(blocks.values()),
                     template=dict(spaces=[s for part in blocks.values() for s in part['spaces']]))
    for key in ('_segments','_opening_edges','_opening_contacts'):l['layout'].pop(key,None)
    b.review.append(f'{bid} 按相邻房间共墙补齐外框内的未分配面片')
    return True


def network(cells,out,locked=None):
    """共墙、短边及重叠一起处理，逐轮合并至少一对节点。"""
    import check
    from shapely.ops import transform
    names=list(cells)
    shapes=[cells[n]['p'] for n in names]
    tree=sh.STRtree(shapes)
    lines=overlay.union_all([p.boundary for p in shapes]+[out.boundary],grid_size=GRID)
    seen=set()
    while True:
        nodes={}
        faces=list(parts(sh.polygonize(sh.get_parts(lines))))
        for q in faces:
            for a,c in check.segments(q):
                if a!=c and math.dist(a,c)<.01-1e-9:
                    a,c=collapse(a,c,locked)
                    nodes[c]=a
        key=tuple(sorted(nodes.items()))
        if not nodes or key in seen:break
        seen.add(key)
        def move(x,y):
            if isinstance(x,tuple):raise TypeError
            while (x,y) in nodes:x,y=nodes[x,y]
            return x,y
        lines=overlay.union_all(sh.get_parts(transform(move,lines)),grid_size=GRID)
    owned=defaultdict(list)
    for q in faces:
        pt=q.representative_point()
        hits=tree.query(pt,predicate='intersects')
        if len(hits):
            i=min(hits)
        elif out.covers(pt):
            i=tree.nearest(pt)
        else:continue
        owned[names[i]].append(q)
    result={}
    for n in names:
        if not owned[n]:continue
        p=overlay.union_all(owned[n],grid_size=GRID)
        group=sorted((t for q in parts(p) for t in split_holes(q)),key=lambda t:-t.area)
        for j,g in enumerate(group):
            k=n if not j else n+'_'+str(j+1)
            while k in result or j and k in cells:k+='_'
            r=grid(g)
            if r.geom_type=='Polygon' and not r.is_empty:
                result[k]=dict(cells[n],p=r)
    return result or cells


def atria(b):
    from declare import role_name
    levels=sorted(b.levels,key=lambda v:v['z'])
    uses=defaultdict(list)
    for l in levels:
        k=l['template']
        if k not in b.plans:continue
        for n,(role,p) in b.plans[k]['rooms'].items():
            if role_name(role)=='atrium' and p is not None:uses[k,n].append((l,p))
    for (k,n),items in uses.items():
        if any(abs(first['z']+first['height']-other['z'])<GRID and
               overlay.symmetric_difference(p,q).area<=AREA for values in uses.values()
               for l,p in items for m,q in values for first,other in ((l,m),(m,l))):
            plan=b.plans[k]
            plan['core'][n]=plan['rooms'].pop(n)
            plan['specs'][n]=dict(levels=[l['id'] for l,p in items])
            b.review.append(f'plans.{k}.rooms.{n} 同位置中庭已按 core 贯通')

def local(b,ref):
    for l in b.levels:
        for name,bid in l['owners'].items():
            if ref==bid+':'+name:return l,name
    for stack in b.declaration()['continuous_spaces']:
        if ref in (stack['id'],stack['id']+':'+stack['space']):
            return local(b,stack['instance_ids'][0]+':'+stack['space'])
    return None,None

def retry_opening(b,key,reason):
    for l in b.levels:
        for o in l['opens']:
            if oid(l,o)!=key:continue
            clipped=b.__dict__.setdefault('_clipped_retry',set())
            if key not in clipped and reason!='洞口重叠':
                clipped.add(key)
                if clip_opening(b,l,o):return True
                # 相邻层顶与洞口底只差浮点尾数时，接触区仍可能有极薄面积。
                # 沿标高收回一微米，毫米成品尺寸不变，不先缩掉整扇宽度。
                if reason=='洞口两侧不通' and o['z'][1]-o['z'][0]>2e-6:
                    o['z']=[o['z'][0]+1e-6,o['z'][1]-1e-6]
                    b.review.append(f'{key} 已按宿主标高收边')
                    return True
            done=b.__dict__.setdefault('_shortened',set())
            line=sh.LineString([o['p1'],o['p2']])
            if key not in done and line.length>2*END+GRID and reason!='洞口重叠':
                done.add(key)
                inset=max(END,line.length*.1)
                o['p1'],o['p2']=[list(line.interpolate(t).coords[0]) for t in (inset,line.length-inset)]
                b.review.append(f'{key} {o["space"]} {reason}，已沿墙缩短')
            else:
                remove_opening(b,l,o,reason)
            return True
    return False

def retry_space(b,ref,reason,other=None):
    """只改问题所在层，其他层即使复用模板也不受影响。"""
    import declare
    l,n=local(b,ref)
    if not l:return False
    layout=l['layout']
    old=layout['cells']
    part=next(v for bid,v in b.blocks(l) if bid==l['owners'][n])
    shell=sh.Polygon(part['footprint']['vertices'],part['footprint']['holes'])
    peers=[r for r in old if r!=n and l['owners'][r]==l['owners'][n]]
    bad=old[n]['p']
    done=b.__dict__.setdefault('_simplified',set())
    cells={k:dict(r) for k,r in old.items()}
    victim=None
    if ref not in done:
        done.add(ref)
        mask=overlay.union_all([cells[i]['p'] for i in peers])
        if other:
            level,key=local(b,other)
            if level:mask=mask.union(level['layout']['cells'][key]['p'])
        box=overlay.difference(overlay.intersection(sh.box(*bad.bounds),shell),mask)
        choices=sorted(parts(box),key=lambda p:-overlay.intersection(p,bad).area)
        if choices and not choices[0].equals(bad) and (other or residual(overlay.difference(bad,choices[0]))):
            cells[n]['p']=grid(choices[0])
            b.review.append(f'{ref} {reason}，已按外接矩形和相邻边裁剪')
        else:
            pieces=list(split_holes(bad))
            if len(pieces)==1:
                q=grid(bad.simplify(.01))
                if q.equals(bad) or not residual(overlay.symmetric_difference(q,bad)):
                    return retry_space(b,ref,reason,other)
                cells[n]['p']=q
            else:return retry_space(b,ref,reason,other)
    else:
        candidates=[]
        for i in peers:
            p=cells[i]['p']
            q=overlay.union(p,bad)
            if q.geom_type=='Polygon' and q.is_valid:
                candidates.append((not cells[i]['core'],overlay.intersection(p,bad).length,i,q))
        if not candidates:return False
        _,_,neighbor,q=max(candidates)
        victim=cells.pop(n)
        cells[neighbor]['p']=grid(q)
        # 同一口井在本层还在，去掉的只是裁切零头。
        rest=victim['core'] and any(r['base']==victim['base'] for r in cells.values())
        drop(b,'井梯零头' if rest else '核心筒' if victim['core'] else '房间',ref,reason+'，并入 '+neighbor)
    blocks=[]
    for bid,block in b.blocks(l):
        spaces=[dict(s,**declare.shape(cells[s['id']]['p'])) for s in block['spaces'] if s['id'] in cells]
        if not spaces:return False
        blocks.append(dict(block,spaces=spaces))
    for o in list(l['opens']):
        if victim and n in (o['space'],o['other_space']):
            if neighbor in (o['space'],o['other_space']):
                remove_opening(b,l,o,'并房后共墙消失')
            else:
                for field in ('space','other_space'):
                    if o[field]==n:o[field]=neighbor
    l['layout']=dict(layout,blocks=blocks,cells=cells,template=dict(spaces=[s for block in blocks for s in block['spaces']]))
    for key in ('_segments','_opening_edges','_opening_contacts'):l['layout'].pop(key,None)
    l['owners']=dict(l['owners'])
    if victim:l['owners'].pop(n)
    return True


def delivery_issue(b,message,original):
    refs=getattr(b,'component_refs',{})
    keys=re.findall(r'\b[OWS]\d+\b',message)
    openings=re.findall(r'[^ ,\s]+:door:o\d+',message)
    openings.extend(refs[k] for k in keys if k.startswith('O') and k in refs)
    reasons=('洞口接土','开口重叠','开口出了区域','虚边界','开口方向','开口面积损失','开口或局部区域越界')
    why=next((s for s in reasons if s in message),message.split(' ')[0])
    for key in [message,*[refs[k] for k in keys if k.startswith('O') and k in refs]]:
        extra=re.search(r'apertures\[(\d+)\]',key)
        if extra:
            j=int(extra[1])
            ap=original['apertures'].pop(j)
            drop(b,'附加洞口',f"delivery.apertures[{j}] {ap.get('space','')} {ap.get('kind','')}",why)
            return True
    if openings:
        return retry_opening(b,openings[-1],why)
    for k in keys:
        if k in refs and k[0] in 'WS':
            return retry_space(b,refs[k],message[:120])
    return False


def short_edges(cells,locked=None):
    import check
    # 只处理短边，不能用 simplify(0.01) 抹掉相邻房间的整条墙。
    while True:
        nodes={}
        for r in cells.values():
            for a,c in check.segments(r['p']):
                if a!=c and math.dist(a,c)<.01-1e-9:
                    a,c=collapse(a,c,locked)
                    nodes[c]=a
        if not nodes:return
        def replace(coords):
            for i,(x,y) in enumerate(coords):
                while (x,y) in nodes:x,y=nodes[x,y]
                coords[i]=x,y
            return coords
        for r in cells.values():
            p=sh.remove_repeated_points(sh.transform(r['p'],replace))
            if not p.is_valid:p=sh.make_valid(p)
            pieces=list(parts(p))
            r['p']=max(pieces,key=lambda q:q.area).simplify(0) if pieces else sh.Polygon()

def nest(b):
    """同一标高里又单写了一块，而它本来就在大块外框之内。独一层的并成大块里的房间，另有上下层的从大块里让出位置。"""
    def own(level):
        # 模板若还有别的层在用，改动只落在这一层。
        k=level['template']
        if sum(v['template']==k for v in b.levels)==1:return b.plans[k]
        name=k+'@'+level['id']
        while name in b.plans:name+='_'
        q=b.plans[k]
        b.plans[name]=dict(q,rooms=dict(q['rooms']),core=dict(q['core']),specs=dict(q['specs']))
        level['template']=name
        return b.plans[name]
    for l in list(b.levels):
        p=b.plans.get(l['template'])
        if not p:continue
        for host in b.levels:
            q=b.plans.get(host['template'])
            if host is l or not q or q is p or host['part']==l['part']:continue
            if min(host['z']+host['height'],l['z']+l['height'])-max(host['z'],l['z'])<=.05:continue
            size=p['out'].area
            larger=q['out'].area>size*1.02
            if not larger and (b.levels.index(host)>b.levels.index(l) or q['out'].area<size*.98):continue
            if overlay.intersection(p['out'],q['out']).area<.8*size:continue
            top=l['z']+l['height']-host['z']-host['height']
            alone=sum(v['part']==l['part'] for v in b.levels)==1
            if alone and abs(l['z']-host['z'])<=.3 and top<=.5:
                q=own(host)
                known=[r for _,r in [*q['rooms'].values(),*q['core'].values()] if r is not None]
                named=[r for _,r in [*p['rooms'].values(),*p['core'].values()] if r is not None]
                for field in ('core','rooms'):
                    for name,(role,r) in p[field].items():
                        if r is None:
                            if p.get('implicit_rest'):continue
                            r=overlay.difference(p['out'],overlay.union_all(named)) if named else p['out']
                            r=max(parts(r),key=lambda t:t.area,default=None)
                        if r is None or any(overlay.intersection(r,t).area>.5*r.area for t in known):continue
                        while name in q['rooms'] or name in q['core']:name+='_'
                        q[field][name]=(role,r)
                        if name in p['specs']:q['specs'][name]=p['specs'][name]
                b.levels.remove(l)
                b.review.append(f"{l['label'] or l['id']} 的 {l['part']} 本就在 {host['id']} 外框内，已并为其中房间")
                break
            if not larger:continue
            fresh=grid(overlay.difference(q['out'],p['out'],grid_size=GRID))
            if fresh.is_empty or fresh.geom_type not in ('Polygon','MultiPolygon'):continue
            own(host)['out']=fresh
            b.review.append(f"{host['id']} 已给 {l['id']} 让出 {q['out'].area-fresh.area:.1f}㎡")

def separate(b):
    """当两分部同标高有交集，优先保留先声明的完整层，后一层收边。"""
    known=[]
    clipped={}
    for l in b.levels:
        k=l['template']
        if k not in b.plans:continue
        p=b.plans[k]
        out=p['out']
        cuts=[]
        for prev,shape in known:
            if prev['part']==l['part']:continue
            if min(prev['z']+prev['height'],l['z']+l['height'])<=max(prev['z'],l['z'])+.001:continue
            if overlay.intersection(out,shape).area>1e-9:cuts.append(shape)
        if cuts:
            mask=overlay.union_all(cuts)
            fresh=overlay.difference(out,mask,grid_size=GRID)
            if fresh.area>.001 and fresh.geom_type in ('Polygon','MultiPolygon'):
                ident=k,mask
                if ident not in clipped:
                    name=k+'@'+l['id']
                    while name in b.plans:name+='_'
                    clipped[ident]=name
                    b.plans[name]=dict(p,out=grid(fresh))
                    for core,templates in b.core_plans.items():
                        if k in templates:
                            templates.add(name)
                            b.aliases[name,core]=b.aliases[k,core]
                l['template']=clipped[ident]
                out=fresh
                b.review.append(f"{l['id']} 与相邻分部重叠，按共墙收边 {p['out'].area-out.area:.3f}㎡")
        known.append((l,out))

def expand_group(b,k,field):
    import syntax
    plans=b.data['plans']
    try:return syntax.expand(plans,k,field)
    except Exception:
        raw=plans[k].get(field)
        if not isinstance(raw,dict):raise
    result={}
    for name,value in raw.items():
        try:
            trial={**plans,k:{field:{name:value}}}
            result.update(syntax.expand(trial,k,field))
        except Exception as exc:
            drop(b,'核心筒' if field=='core' else '房间',f'plans.{k}.{field}.{name}',str(exc))
    return result

def fallback_outline(b,k,p,err):
    """先保留合法外框或相邻截面，再尝试随稿房间的包围框。"""
    row=b.pack.get('outlines',[])
    z=next((l['z']+l['height']/2 for l in b.levels if l['template']==k),0)
    try:out=b.outline(p.get('outline'))
    except Exception:
        if row:
            ref=min(row,key=lambda r:min(abs(v-z) for v in r['z']))
            p['outline']='mesh@'+str(sum(ref['z'])/2)+'+*'
        else:
            p.pop('image',None)
            p.pop('outline',None)
            p.pop('$ref',None)
            defaults(dict(plans={k:p},levels=[dict(id='G',plan=k,h=1)]),b.pack)
        out=b.outline(p['outline'])
    from syntax import readable
    b.review.append(f'plans.{k} 外框已取备用轮廓，'+readable(err,'请核角点和截面'))
    return grid(out)


def distribute(b):
    """相邻显式标高能约束等高重复段时，按整段消化累计误差。单层大缝仍拦。"""
    import declare
    grouped=defaultdict(list)
    for l in b.levels:grouped[l['part']].append(l)
    for levels in grouped.values():
        for i,upper in enumerate(levels):
            if not i or 'z' not in b.data['levels'][upper['index']]:continue
            last=levels[i-1]
            if last['index']==upper['index'] or 'z' in b.data['levels'][last['index']]:continue
            run=[l for l in levels[:i] if l['index']==last['index']]
            if len(run)<2:continue
            start=run[0]['z']
            diff=upper['z']-last['z']-last['height']
            if abs(diff)<=.2 or abs(diff)/len(run)>.2:continue
            h=(upper['z']-start)/len(run)
            if h<=0:continue
            for j,l in enumerate(run):
                l['z']=declare.num(start+j*h)
                l['height']=declare.num(start+(j+1)*h-l['z'])
            b.review.append(f"{run[0]['id']}–{last['id']} 到 {upper['id']} 有累计差 {diff:.3f}m，按下一标高均分，暂取层高 {h:.3f}m")

def skipped(b,l,r,why,span=None):
    """成排项未落墙也要计入立面损失，不能只统计已送到内核的窗。"""
    from facade import spans
    kind=r['aperture']
    size=0
    if kind=='window':
        width=sum(v-u for u,v in ([span] if span else spans(r)))
        size=width*abs(r['window'][1]-r['window'][0])
    elif kind=='curtain':
        i=int(r['side'] in 'WE')
        bounds=l['layout']['plan']['out'].bounds
        size=max(0,r.get('to',bounds[i+2])-r.get('from',bounds[i]))*l['height']
    name={'window':'窗','curtain':'幕墙','door':'门','open':'开敞段','louver':'百叶'}.get(kind,kind)
    where=f"facades.{r['key']} {l['id']}"
    if span:where+=f' {span[0]:g}–{span[1]:g}m'
    drop(b,name,where,why,r['side'] if size else '',size)

