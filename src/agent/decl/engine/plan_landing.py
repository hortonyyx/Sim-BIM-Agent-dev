"""平面落地的坐标、空间和贴图证据；不依赖项目名称。"""
import numpy as np
import shapely as sh
import overlay
import paper


def outline(out, transform, rows, levels):
    """有图手写外框试纸面和楼轴两种解释；近似截面时直接采用截面。"""
    if transform is None or not levels:return out
    from prepare import polygon
    mid=levels[0]['z']+levels[0]['height']/2
    row=next((r for r in rows if r['z'][0]<=mid<r['z'][1]),None)
    if row is None:return paper.geometry(transform,out)
    section=polygon(row)
    if section.is_empty:return paper.geometry(transform,out)
    def cost(p):return overlay.symmetric_difference(p,section).area/max(section.area,1e-9)
    chosen=min((paper.geometry(transform,out),out),key=cost)
    if cost(chosen)<.06 and sh.hausdorff_distance(chosen.boundary,section.boundary,densify=.25)<1:
        return section
    return chosen


def clipping(b,k,rooms,out):
    positioned=[(n,q) for n,(_,q) in rooms.items() if q is not None and q.area>.1]
    lost=[n for n,q in positioned if overlay.intersection(q,out).area<.1*q.area]
    if positioned and len(lost)>=.1*len(positioned):
        text=f'plans.{k}：外框裁掉 {len(lost)}/{len(positioned)} 间房（超过一成），原因是房间位于外框外；请先核图纸/楼轴坐标、outline 和方向，再核分间数'
        b.review.insert(0,text)
        b.stats.setdefault('outline_clipping',{})[k]=dict(lost=lost,total=len(positioned))
        # 只在已有阻断时把真正原因置顶；不将可检查的裁剪增加为新阻断。
        b.__dict__.setdefault('clipping_causes',[]).append(text)


def occupied(cells,q):
    """手写空间优先于符号猜测；自动余区不算已经作答。"""
    return sum(overlay.intersection(c['p'],q).area for c in cells
               if not c.get('rest') and not c.get('guess'))>=.3*q.area


def manual_door(cells,name,point,width,partner=None):
    """门点最近的共墙。和点名的那间共墙不够宽时，0.65 米以上就按墙长收窄。"""
    from facade import parts
    from syntax import InputError
    source=[(s,c) for s,c in cells.items() if name in (s,c['base'],c.get('local'))]
    if not source:raise InputError(name+' 不在本层，请核房名')
    candidates=[]
    for s,c in source:
        others=sh.union_all([d['p'] for t,d in cells.items() if t!=s])
        for wall in parts(c['p'].boundary.difference(others)):
            if wall.length>=width-1e-7:candidates.append((wall.distance(point),s,None,wall))
        for t,d in cells.items():
            if s==t:continue
            need=min(width,.65) if partner is not None and partner in (t,d['base'],d.get('local')) else width
            for wall in parts(sh.line_merge(overlay.intersection(c['p'],d['p'])).simplify(.0001)):
                if wall.length>=need-1e-7:candidates.append((wall.distance(point),s,t,wall))
    # 距离须核最近墙，而不能绕到远处恰好够宽的墙。
    distance=min(c['p'].boundary.distance(point) for _,c in source)
    if distance>.8:raise InputError(f'门点离 {name} 墙 {distance:.2f}m，超过 0.8m，请改坐标')
    row=min(candidates,key=lambda r:r[0],default=None)
    if row is None or row[0]>distance+.15:raise InputError('门点最近墙没有足够宽的共墙，请核宽度和坐标')
    return row[1:]


def covered_bays(pack):
    """负空间须有上盖、两侧和背墙，并通到上盖外沿。"""
    from prepare import polygon
    rows=pack.get('outlines',[])
    result=[]
    for row in rows:
        if row['z'][1]-row['z'][0]<2:continue
        upper=next((r for r in rows if abs(r['z'][0]-row['z'][1])<.01),None)
        if upper is None:continue
        own,roof=polygon(row),polygon(upper)
        if own.is_empty or roof.is_empty:continue
        negative=overlay.difference(roof,own.buffer(.08,join_style=2))
        for piece in sh.get_parts(negative):
            if piece.geom_type!='Polygon' or piece.area<10:continue
            q=overlay.intersection(piece.buffer(.08,join_style=2),roof)
            x,y,X,Y=q.bounds
            if q.area<.93*(X-x)*(Y-y):continue
            edges={'E':sh.LineString([(X,y),(X,Y)]),'W':sh.LineString([(x,y),(x,Y)]),
                   'N':sh.LineString([(x,Y),(X,Y)]),'S':sh.LineString([(x,y),(X,y)])}
            for side,mouth in edges.items():
                depth=X-x if side in 'EW' else Y-y
                if depth<5 or mouth.length<1.5:continue
                if roof.boundary.intersection(mouth.buffer(.15)).length<.7*mouth.length:continue
                closed=[w for s,w in edges.items() if s!=side]
                if any(own.boundary.intersection(w.buffer(.18)).length<.75*w.length for w in closed):continue
                result.append(dict(z=row['z'],section=row['id'],side=side,box=[round(v,3) for v in q.bounds],depth=round(depth,2)))
                break
    return result


def bay_guide(pack):
    items=pack.get('covered_bays')
    if items is None:items=covered_bays(pack)
    grouped={}
    for item in items:grouped.setdefault((tuple(item['z']),item['side']),[]).append(item)
    return [f'有盖深凹位：Z {z[0]:g}–{z[1]:g} m（截面层段），{side} 面 {len(group)} 间，楼轴框 '+
            '、'.join(','.join(f'{v:g}' for v in a['box']) for a in group)+
            '；深 '+','.join(str(a['depth']) for a in group)+' m，默认开敞装卸间，可用 bays 覆写。'
            for (z,side),group in grouped.items()]


def apply_bays(b,k,plan):
    raw=plan['raw']
    levels=[l for l in b.levels if l['template']==k]
    if not levels:return
    items=b.pack.get('covered_bays')
    if items is None:
        items=covered_bays(b.pack)
        b.pack['covered_bays']=items
    own=[a for a in items if any(a['z'][0]-.5<=l['z']<a['z'][1] and l['z']+l['height']>a['z'][1]-.5
        and a['z'][1]-a['z'][0]<1.5*l['height'] for l in levels)]
    own=[dict(a,box=list(a['box'])) for a in own]
    for side in 'ENWS':
        axis=1 if side in 'EW' else 0
        group=sorted([a for a in own if a['side']==side],key=lambda a:a['box'][axis])
        for a,c in zip(group,group[1:]):
            gap=c['box'][axis]-a['box'][axis+2]
            if 0<gap<2.5:
                middle=(c['box'][axis]+a['box'][axis+2])/2
                a['box'][axis+2]=c['box'][axis]=middle
    controls=raw.get('bays',{})
    if controls is False:return
    if not isinstance(controls,dict):return
    for i,a in enumerate(own):
        setting=controls.get(a['side'],'parking.loading')
        if setting in (False,None):continue
        if isinstance(setting,str):setting=dict(role=setting,open=True)
        if not isinstance(setting,dict):continue
        q=sh.box(*a['box'])
        # 保留主笔覆盖凹位的明确房间。
        if any(p is not None and overlay.intersection(p,q).area>.5*q.area for _,p in plan['rooms'].values()):continue
        name=f'bay_{a["side"]}_{i+1}'
        plan['rooms'][name]=(setting.get('role','parking.loading'),q)
        plan.setdefault('bay_rooms',{})[name]=dict(a,open=setting.get('open',True))
        # 填回负空间并将隔墙厚实体划归凹位至中线；内间边界收直。
        x,y,X,Y=q.bounds
        side=a['side']
        region=q
        plan['out']=overlay.union(plan['out'],q)
        for n,(role,p) in list(plan['rooms'].items()):
            if n==name or p is None or n in plan.get('bay_rooms',{}):continue
            plan['rooms'][n]=(role,overlay.difference(p,region))
        plan.setdefault('guess_names',set()).add(name)


def setback(b,level):
    """比下一层缩进一大圈的屋顶房间：立面上量到的玻璃多半在前面的围屏上。"""
    def area(l):
        out=((l.get('layout') or {}).get('plan') or {}).get('out')
        return out.area if out is not None else 0
    below=[l for l in b.levels if l['z']<level['z']-.01 and l.get('part')==level.get('part') and area(l)]
    return bool(below and area(level)) and area(level)<.6*area(max(below,key=lambda l:l['z']))


def window_on_surface(b,level,row,side,line,z):
    """自动玻璃只有在同标高的网格墙面上才落地；手写声明始终优先。"""
    if not row.get('auto') or not b.pack.get('outlines'):return True
    if row.get('edited') and not (row.get('spread') and setback(b,level)):return True
    from prepare import polygon
    low,high=level['z']+z[0],level['z']+z[1]
    sections=[r for r in b.pack['outlines'] if min(high,r['z'][1])-max(low,r['z'][0])>.25*(high-low)]
    if not sections:return False
    memo=b.__dict__.setdefault('_landing_window_support',{})
    support_key=(side,tuple(line.coords),tuple(tuple(r['z']) for r in sections))
    if support_key in memo:return memo[support_key]
    # 沿墙多个点都要贴网格，防止端部接触把退后的整排窗带进来。
    pts=[line.interpolate(t,normalized=True) for t in (.15,.5,.85)]
    cache=b.__dict__.setdefault('_landing_boundaries',{})
    for r in sections:
        key=tuple(r['z'])
        if key not in cache:cache[key]=polygon(r).boundary
        boundary=cache[key]
        bounds=boundary.bounds
        axis=0 if side in 'EW' else 1
        exposed=[]
        for p in pts:
            ray=sh.LineString([(bounds[0]-1,p.y),(bounds[2]+1,p.y)]) if axis==0 else sh.LineString([(p.x,bounds[1]-1),(p.x,bounds[3]+1)])
            coordinates=sh.get_coordinates(boundary.intersection(ray))
            if not len(coordinates):break
            front=(max if side in 'EN' else min)(coordinates[:,axis])
            exposed.append(abs((p.x if axis==0 else p.y)-front)<=1)
        if len(exposed)==len(pts) and all(exposed):
            memo[support_key]=True
            return True
    memo[support_key]=False
    return False
