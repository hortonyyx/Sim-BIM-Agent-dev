"""在分区之后收掉余区窄边。只处理未指定边界的余区，不移动核心筒。"""
import shapely as sh
import overlay
from declare import pieces,role_name,core_use,canonical

def _split(g,neighbors):
    # 贴外墙的长缝可能横跨一排房。把房间之间的隔墙延长至缝的对边。
    if len(neighbors)<2:return [g]
    cuts=[]
    # 单元之间也有缝时，隔墙没有共享线。把邻近平行端墙延到外缘，
    # 避免整条 U 形缝被一间房绕着其他房间吃掉。
    for q in neighbors:
        pts=list(q.exterior.coords)
        for a,b in zip(pts,pts[1:]):
            length=sh.Point(a).distance(sh.Point(b))
            if length<.75:continue
            for u,v in ((a,b),(b,a)):
                tip=sh.Point(u)
                if g.distance(tip)>.001 or not any(p is not q and p.distance(tip)<2.2 for p in neighbors):continue
                end=[x+2.3*(x-y)/length for x,y in zip(u,v)]
                cuts.append(sh.LineString([v,end]))
    for j,q in enumerate(neighbors):
        for p in neighbors[:j]:
            if not p.intersects(q):continue
            for line in sh.get_parts(overlay.intersection(p,q)):
                if line.geom_type!='LineString':continue
                for a,b in ((line.coords[0],line.coords[1]),(line.coords[-1],line.coords[-2])):
                    if g.distance(sh.Point(a))>.001:continue
                    length=sh.Point(a).distance(sh.Point(b))
                    if not length:continue
                    end=[v+3*(v-w)/length for v,w in zip(a,b)]
                    cuts.append(sh.LineString([b,end]))
    if not cuts:return [g]
    lines=overlay.union_all([g.boundary,*cuts])
    return [p for p in sh.get_parts(sh.polygonize(sh.get_parts(lines))) if g.covers(p.representative_point())]

def absorb(b,k,cells,out,remainder,rest):
    from access import HALL
    role=role_name(rest[1]) if rest else 'unknown'
    public=role in HALL or role=='unknown'
    protected=[c['p'] for c in cells.values() if core_use(c['role']) in ('lift','stairwell') or role_name(c['role']) in HALL]
    names=[n for n,c in cells.items() if not c['core'] and role_name(c['role']) not in HALL|{'atrium'}]
    if not names:return pieces(remainder)
    shapes=[cells[n]['p'] for n in names]
    tree=sh.STRtree(shapes)
    def touches_core(p):
        return any(t.intersects(p) and overlay.intersection(t,p).length>=.75 for t in protected)
    changes=[]
    large=[]
    for gap in pieces(remainder):
        linked=touches_core(gap)
        width=.25
        if public:
            # 能容纳行人的内部通道保留。孤立边条即使略宽，也不能充当走廊。
            width=.85 if linked else 1.55
            if not linked and protected and gap.buffer(-1.1).is_empty and overlay.intersection(gap,out.boundary).length>.25*gap.length:
                width=2.2
        inside=gap.buffer(-width/2,join_style=2)
        main=inside.buffer(width/2,join_style=2)
        if gap.area<.12 or public and not linked and protected and gap.area<12 and gap.buffer(-1.35).is_empty:main=sh.Polygon()
        candidates=pieces(overlay.difference(gap,main))
        if public and not main.is_empty:
            # 再筛一遍外墙边上较宽的盲端。与井梯相接或连接两段通道的部分不切。
            wide=gap.buffer(-.78,join_style=2).buffer(.78,join_style=2)
            if not wide.is_empty:
                for p in pieces(overlay.difference(main,wide)):
                    if p.area<.05 or touches_core(p):continue
                    if overlay.intersection(p,out.boundary).length<max(1,.25*p.length):continue
                    ends=sh.line_merge(overlay.intersection(p,wide))
                    if sum(t.length>.7 for t in sh.get_parts(ends))>1:continue
                    candidates.extend(pieces(overlay.intersection(gap,p)))
        taken=[]
        for piece in candidates:
            if piece.area<1e-7 or touches_core(piece) and piece.area>.12:continue
            if linked and piece.area>.12:
                # 防止切断连接两段厅廊的瓶颈。
                rest_parts=pieces(overlay.difference(gap,piece))
                if sum(not t.buffer(-.4).is_empty for t in rest_parts)>1:continue
            near=[i for i in tree.query(piece,predicate='intersects') if overlay.intersection(shapes[i],piece).length>1e-6]
            if not near:continue
            segments=_split(piece,[shapes[i] for i in near])
            def contact(g):return max((overlay.intersection(cells[names[i]]['p'],g).length,names[i]) for i in near)
            for g in sorted(segments,key=contact,reverse=True):
                if g.area<1e-7:continue
                length,name=contact(g)
                if length<1e-6:continue
                merged=overlay.union(cells[name]['p'],g)
                if merged.geom_type!='Polygon' or not merged.is_valid:continue
                cells[name]['p']=merged.simplify(0)
                taken.append(g)
                changes.append([k,name,round(g.area,3)])
        if taken:
            gap=overlay.difference(gap,overlay.union_all(taken))
        large.extend(pieces(gap))
    if changes:b.stats.setdefault('strips',[]).extend(changes)
    return large

def tidy(b,k,cells):
    """统一节点后，孤立的厅廊碎片才显形。只沿共边吞并整片，不挪动井梯。"""
    from access import HALL,routes
    from check import segments
    import math
    layout=dict(cells=cells)
    routes(layout)
    for s in sorted(layout['isolated']):
        u=cells[s]
        if u['core']:continue
        p=u['p']
        thin=p.buffer(-.39).is_empty
        if not thin and (not u['rest'] or not p.buffer(-1.1).is_empty):continue
        try:
            choices=[]
            for n,v in cells.items():
                if n==s or v['core'] or role_name(v['role']) in HALL|{'atrium'}:continue
                q=v['p']
                if not p.intersects(q):continue
                w=overlay.intersection(p,q).length
                if w>.001:choices.append((w,n))
            if not choices:continue
            _,name=max(choices)
            q=overlay.union(cells[name]['p'],p).simplify(0)
            if q.geom_type!='Polygon' or not q.is_valid:continue
            if any(h.intersects(q.exterior) for h in q.interiors):continue
            if any(math.dist(a,c)<.01-1e-9 for a,c in segments(q)):continue
            cells[name]['p']=q
            del cells[s]
            b.stats.setdefault('strips',[]).append([k,name,round(p.area,3)])
        except sh.errors.GEOSException:
            b.review.append(f'plans.{k}.rooms.{s} 边界复杂，未并入邻室，请核走廊')

def settle(cells,large):
    """没分到用途的小块，归给贴得最紧的厕所、走廊或房间，不另立一间未知。井梯要上下一致，不动。"""
    weight=dict(restroom=1.3,corridor=1,lobby=.9)
    rest=[]
    for g in sorted(large,key=lambda q:q.area):
        if g.area>8 and not g.buffer(-.55).is_empty:
            rest.append(g)
            continue
        choices=[]
        for n,v in cells.items():
            use=role_name(v['role'])
            if v['core'] or v.get('over') or use=='atrium' or not g.dwithin(v['p'],.02):continue
            w=v['p'].buffer(.03,join_style=2).intersection(g.boundary).length
            if w>=.4:choices.append((w*weight.get(use,.5),n))
        for _,n in sorted(choices,reverse=True):
            q=overlay.union(cells[n]['p'],g,grid_size=.001).simplify(0)
            if q.geom_type=='Polygon' and q.is_valid and not any(h.intersects(q.exterior) for h in q.interiors):
                cells[n]['p']=q
                break
        else:rest.append(g)
    return rest

def unhall(b,k,plan,cells,large,rest,out):
    """余区写成走廊时，把靠外墙、三米半以上宽的大块分出来当单元。图上多半是门洞太宽没闭合，单元和走廊连成了一片。"""
    from access import HALL
    unit=plan['raw'].get('draft')
    if not isinstance(unit,str) or not rest or role_name(rest[1]) not in HALL:return large
    unit=canonical(unit)
    if role_name(unit) in HALL or any(l['id'].split('~')[0][:1] in 'GBR' for l in b.levels if l['template']==k):return large
    units=[v['p'].area for v in cells.values() if v['role']==unit]
    if len(units)<3:return large
    floor=max(25,.25*sorted(units)[len(units)//2])
    core=[v['p'] for v in cells.values() if v['core']]
    left=[]
    for g in large:
        found=[]
        for c in pieces(g.buffer(-1.75,join_style=2)):
            q=overlay.surfaces(overlay.intersection(g,c.buffer(1.75,join_style=2),grid_size=.001))
            if q.geom_type!='Polygon' or q.area<floor or out.boundary.intersection(q.buffer(.3)).length<3:continue
            # 挨着梯井的宽处是梯厅，不动。
            if any(q.buffer(.3,join_style=2).intersection(p.boundary).length>=1 for p in core if p.dwithin(q,.3)):continue
            found.append(q)
        for q in found:
            n=next(t for i in range(1,99) for t in [f'余单元{i}'] if t not in cells)
            cells[n]=dict(role=unit,p=q.simplify(0),rest=False,base=n,core=False,guess=True)
            b.review.append(f'plans.{k}：走廊余区里靠外墙的 {q.area:.0f}㎡ 已分成 {n}，按单元算，请核')
        if found:left.extend(p for p in pieces(overlay.difference(g,overlay.union_all(found),grid_size=.001)) if p.area>.05)
        else:left.append(g)
    return left

def infer(plan,cells,out,roof):
    """图上没写字、也没人认的块，按位置补一个最可能的用途，低置信。认不准的大块仍留未知。"""
    from access import HALL
    unit=plan['raw'].get('draft')
    unit=canonical(unit) if isinstance(unit,str) else None
    guesses=plan.get('guess_names',set())
    todo=[n for n,v in cells.items() if role_name(v['role'])=='unknown' and not v['core'] and not v.get('over')
          and (v['base'] in guesses or v['base']=='unassigned')]
    done={}
    for n in sorted(todo,key=lambda n:-cells[n]['p'].area):
        p=cells[n]['p']
        if roof:
            if p.area<400:done[n]='plant.general'
            continue
        touch={}
        for m,v in cells.items():
            if m==n or not p.dwithin(v['p'],.02):continue
            w=v['p'].buffer(.03,join_style=2).intersection(p.boundary).length
            if w>.5:touch[m]=w
        use={m:role_name(cells[m]['role']) for m in touch}
        rooms=sum(canonical(cells[m]['role'])==unit for m in touch) if unit else 0
        hall=sum(w for m,w in touch.items() if use[m] in HALL)
        wall=out.boundary.buffer(.03).intersection(p.boundary).length
        core=any(cells[m]['core'] or use[m]=='restroom' for m in touch)
        width=2*p.area/p.length
        if unit and wall>=2.5 and p.area>=12 and width>1.6:done[n]=unit
        elif width<1.75 and (hall>.9 or rooms>1):done[n]='circulation.general'
        elif p.area<=60 and (core or hall>.9):done[n]='plant.general'
        elif rooms>2 and hall>.9:done[n]='circulation.general'
    for n,role in done.items():cells[n].update(role=role,guess=True)
