"""在实际共墙上找单元门，并从首层入口核对通路。"""
import overlay
from collections import defaultdict
import heapq
import numpy as np
from PIL import Image
import shapely as sh
from declare import role_name

HALL={'corridor','lobby'}
UNIT={'office','retail','industrial','education','hotel','residential','dormitory'}
OLD={'office','office/enclosed','retail','manufacturing','workshop','classroom/lecture/training',
     'guest room','living quarters','sleeping quarters','multifamily'}

def _swing(gray,inv,wall,dashed=False):
    """四分之一圆弧应有径向门扇，弧内外应有反差。"""
    a,b=np.array(wall.coords)
    tangent=(b-a)/wall.length
    origin=inv[:2,:2]@a+inv[:2,2]
    along=inv[:2,:2]@tangent
    across=inv[:2,:2]@np.array([-tangent[1],tangent[0]])
    if np.linalg.norm(along)<9:return
    hinges=np.arange(0,wall.length+.01,.04)[:,None]
    angle=np.linspace(.17,1.4,19)
    def ink(u,v):
        x,y=origin[:,None,None]+along[:,None,None]*u+across[:,None,None]*v
        return gray[np.rint(y).astype(int).clip(0,gray.shape[0]-1),np.rint(x).astype(int).clip(0,gray.shape[1]-1)]<(218 if dashed else 204)
    best=None
    for side in (-1,1):
        leaf=np.logical_or.reduce([ink(hinges+d,side*np.linspace(.15,.74,12))
                                  for d in (-.04,0,.04)]).mean(1)
        threshold=.25 if dashed else .5
        if leaf.max()<threshold:continue
        for sign in (-1,1):
            dx,dy=sign*np.cos(angle),side*np.sin(angle)
            for radius in np.arange(.75,1.26,.05):
                middle=hinges[:,0]+sign*radius/2
                valid=(middle>=.39)&(middle<=wall.length-.39)&(leaf>=threshold)
                if not valid.any():continue
                def curve(r):return ink(hinges[valid]+dx*r,dy*r)
                arc=np.logical_or.reduce([curve(radius+d) for d in (-.04,0,.04)]).mean(1)
                contrast=arc-.5*(curve(radius-.17).mean(1)+curve(radius+.17).mean(1))
                score=np.where((arc>=(.28 if dashed else .63))&(contrast>(.18 if dashed else .46)),contrast+.3*leaf[valid],0)
                i=score.argmax()
                if score[i] and (not best or score[i]>best[0]):
                    best=float(score[i]),wall.interpolate(middle[valid][i]),float(radius)
    return best

_SWINGS={}
_SWING_IMAGES={}

def swing(gray,inv,wall,dashed=False):
    key=(id(gray),tuple(inv.flat),tuple(wall.coords),dashed)
    _SWING_IMAGES[id(gray)]=gray
    if key not in _SWINGS:_SWINGS[key]=_near_swing(gray,inv,wall,dashed)
    return _SWINGS[key]


def _near_swing(gray,inv,wall,dashed=False):
    """模型墙线允许偏图 0.3m，近处没有再看到 0.5m；结果投回宿主墙，不改变墙的位置。"""
    from shapely.affinity import translate
    found=_swing(gray,inv,wall,dashed)
    if found and not dashed:return found
    a,b=np.asarray(wall.coords)
    normal=np.array([-(b-a)[1],(b-a)[0]])/wall.length
    choices=[found] if found else []
    for step in (.2,.4):
        for offset in (-step,step):
            shifted=translate(wall,xoff=offset*normal[0],yoff=offset*normal[1])
            hit=_swing(gray,inv,shifted,dashed)
            if hit:
                score,point,width=hit
                choices.append((score-.08*abs(offset),wall.interpolate(wall.project(point)),width))
        # 虚线门弧淡，放远了会认错；近处找到的也不再往远处找。
        if choices or dashed:break
    return max(choices,key=lambda v:v[0],default=None)


def unit(c):
    return c['role'].split('.')[0] in UNIT or role_name(c['role']) in OLD


def observed_doors(layout,opens,door,root,cache):
    """服务间及楼梯朝公共空间的门，逐段用图上门弧优先。"""
    from facade import parts
    cells=layout['cells']
    if 'observed_doors' not in layout:
        found=layout['observed_doors']=[]
        source=drawing(layout,root,cache)
        if source:
            for s,c in cells.items():
                if upper(c) or c['role'].split('.')[0] not in ('service','plant','stair'):continue
                for t,v in cells.items():
                    if t==s or role_name(v['role']) not in HALL:continue
                    for wall in parts(sh.line_merge(overlay.intersection(c['p'],v['p'])).simplify(.0001)):
                        if wall.length<.85:continue
                        arc=swing(*source[1:],wall)
                        if arc:found.append((s,t,wall,arc))
            best={}
            for proposal in found:
                s,t,wall,arc=proposal
                if s not in best or arc[0]>best[s][3][0]:best[s]=proposal
            layout['observed_doors']=list(best.values())
    for s,t,wall,arc in layout['observed_doors']:
        if any(o['kind']=='door' and s in (o['space'],o['other_space']) and
               sh.LineString([o['p1'],o['p2']]).distance(arc[1])<.7 for o in opens):continue
        door(s,t,wall,arc[1],arc[2],arc=True)

def upper(c):
    return c.get('over') or c.get('above')

def routes(layout):
    """从梯井向公共空间作广度搜索。记录实际可装门的共墙，不借道单元。"""
    if 'routes' in layout:return layout['routes']
    from declare import core_use
    from facade import parts
    cells=layout['cells']
    halls=[s for s,c in cells.items() if not upper(c) and role_name(c['role']) in HALL]
    hubs=[s for s,c in cells.items() if not upper(c) and core_use(c['role']) in ('stairwell','lift')]
    layout['has_halls']=bool(halls)
    walkable=[s for s in halls if not cells[s]['p'].buffer(-.39).is_empty]
    paths={}
    # 单层无井梯的旧稿仍可走地面大厅。楼内漏画井梯时不能据此认定走廊可达。
    if not hubs and not layout.get('require_hub'):
        paths={s:None for s in walkable}
    queue=sorted(hubs,key=lambda s:core_use(cells[s]['role'])=='lift')
    for t in queue:
        q=cells[t]['p']
        for s in walkable:
            if s in paths:continue
            p=cells[s]['p']
            if not p.intersects(q):continue
            edge=sh.line_merge(overlay.intersection(p,q)).simplify(.0001)
            walls=parts(edge)
            if 'plan' in layout and not layout['plan'].get('c'):walls=[e for e in (roomy(p,q,e) for e in walls) if e is not None]
            w=max(walls,key=lambda e:e.length,default=None)
            if w is None or w.length<.8-1e-7:continue
            paths[s]=(t,w)
            queue.append(s)
    layout['routes']=paths
    layout['isolated']=set(halls)-paths.keys()
    return paths

def open_halls(layout,pairs,root,cache):
    """走廊、大堂、电梯厅相邻，图上没画墙的那一段就是敞开的。写明有门的不动。"""
    from facade import parts
    cells=layout['cells']
    plan=layout['plan']
    doors=[set(r[:2]) for r in plan['raw'].get('doors',[]) if isinstance(r,list) and len(r)>2 and all(isinstance(v,str) for v in r[:2])]
    halls=[s for s,c in cells.items() if not upper(c) and role_name(c['role']) in HALL
           and c['role'] not in ('circulation.vestibule','circulation.refuge')]
    source=drawing(layout,root,cache)
    def gaps(line):
        """沿线每 8 厘米看一次，两侧 20 厘米内没有深色笔画的连续段。"""
        n=max(2,round(line.length/.08))
        pts=sh.get_coordinates(sh.line_interpolate_point(line,np.linspace(0,line.length,n)))
        if source is None:return [line]
        _,gray,inv=source
        u=pts[-1]-pts[0]
        side=np.array([-u[1],u[0]])/max(np.hypot(*u),1e-9)
        xy=pts[:,None,:]+side*np.linspace(-.2,.2,9)[:,None]
        px=np.rint(xy@inv[:2,:2].T+inv[:2,2]).astype(int)
        ink=(gray[px[...,1].clip(0,len(gray)-1),px[...,0].clip(0,gray.shape[1]-1)]<140).any(1)
        found=[]
        i=0
        while i<n:
            j=i
            while j<n and not ink[j]:j+=1
            a,b=line.length*i/(n-1),line.length*max(i,j-1)/(n-1)
            # 两端碰到墙角的笔画不算隔断。
            if a<.35:a=0
            if line.length-b<.35:b=line.length
            if j>i and b-a>=.9:found.append(sh.LineString([line.interpolate(a),line.interpolate(b)]))
            i=j+1
        return found
    for i,s in enumerate(halls):
        for t in halls[i+1:]:
            if (s,t) in pairs or (t,s) in pairs:continue
            names=[{cells[v]['base'],cells[v].get('local')} for v in (s,t)]
            if any(d&names[0] and d&names[1] for d in doors):continue
            try:edge=overlay.intersection(cells[s]['p'],cells[t]['p'])
            except sh.errors.GEOSException:continue
            if edge.length<.9:continue
            lines=[w for w in parts(sh.line_merge(edge).simplify(.0001)) if w.length>=.9-1e-7]
            # 一两米宽的接口上画着门弧，就是有门，不是敞开。
            if source is not None and edge.length<3 and any(swing(*source[1:],w) for w in lines):continue
            found=[g for w in lines for g in gaps(w)]
            if found:pairs[s,t]=found

def connect_halls(layout,opens,door):
    paths=routes(layout)
    existing={frozenset((o['space'],o['other_space'])) for o in opens if o['kind'] in ('door','open')}
    for s,via in paths.items():
        if not via:continue
        t,w=via
        if role_name(layout['cells'][t]['role'])=='shaft':continue
        if frozenset((s,t)) not in existing:door(s,t,w)

def drawing(layout,root,cache):
    c=layout['plan'].get('c')
    if not c or not (root/c['file']).is_file():return
    import paper
    if c['file'] not in cache:
        with Image.open(root/c['file']) as pic:cache[c['file']]=np.asarray(pic.convert('L'))
    return c['file'],cache[c['file']],np.linalg.inv(paper.matrix(c))

def hall_doors(layout,opens,door,root,cache):
    """相邻的走廊、大堂、电梯厅要直接走得通，不能只靠穿过楼梯间或电梯。
    图上有门弧的共墙都开门，没有门弧的至少接通一处。"""
    from facade import parts
    cells=layout['cells']
    halls=[s for s,c in cells.items() if not upper(c) and role_name(c['role']) in HALL and not c['p'].buffer(-.39).is_empty]
    if 'hall_doors' not in layout:
        found=layout['hall_doors']=[]
        source=drawing(layout,root,cache)
        for i,s in enumerate(halls):
            for t in halls[i+1:]:
                # 坏边界的房间已另行提示，这里只跳过。
                try:shared=overlay.intersection(cells[s]['p'],cells[t]['p'])
                except sh.errors.GEOSException:continue
                if shared.length<.9-1e-7:continue
                for wall in parts(sh.line_merge(shared).simplify(.0001)):
                    if wall.length<.9-1e-7:continue
                    found.append((swing(*source[1:],wall) if source else None,wall,s,t))
        found.sort(key=lambda v:(v[0] is not None,v[1].length),reverse=True)
    group={s:s for s in halls}
    def head(s):
        while group[s]!=s:s=group[s]
        return s
    taken=defaultdict(list)
    for o in opens:
        s,t=o['space'],o['other_space']
        if o['kind'] not in ('door','open') or s not in group or t not in group:continue
        group[head(s)]=head(t)
        taken[frozenset((s,t))].append(sh.LineString([o['p1'],o['p2']]))
    for arc,wall,s,t in layout['hall_doors']:
        if any(wall.distance(line.centroid)<.1 for line in taken[frozenset((s,t))]):continue
        if arc:door(s,t,wall,arc[1],arc[2],arc=True)
        elif head(s)!=head(t):door(s,t,wall)
        else:continue
        group[head(s)]=head(t)

def unit_doors(layout,opens,door,root,cache):
    from facade import parts
    cells=layout['cells']
    if 'unit_doors' not in layout:
        proposals=layout['unit_doors']={}
        more=layout['more_doors']=[]
        halls=routes(layout)
        source=drawing(layout,root,cache)
        for s,u in cells.items():
            if upper(u) or not unit(u):continue
            choices=[]
            for t in halls:
                if t==s:continue
                shared=overlay.intersection(u['p'],cells[t]['p'])
                if shared.length<.9-1e-7:continue
                for wall in parts(sh.line_merge(shared).simplify(.0001)):
                    if wall.length<.9-1e-7:continue
                    arc=None
                    if source:
                        key=source[0],tuple(source[2].flat),tuple(wall.coords)
                        virtual=layout.get('dashed',{}).get((s,t),[])+layout.get('dashed',{}).get((t,s),[])
                        is_dashed=any(seg.intersection(wall.buffer(.01)).length>.5*wall.length for seg in virtual)
                        key=(*key,is_dashed)
                        if key not in cache:cache[key]=swing(*source[1:],wall,dashed=is_dashed)
                        arc=cache[key]
                    choices.append((arc[0] if arc else 0,wall.length,t,wall,arc))
            if choices:
                best=proposals[s]=max(choices,key=lambda v:v[:2])
                # 开敞的大间常有几处门，图上看得见门弧的都留下。
                more+=[(s,*c[2:]) for c in choices if c[4] and c is not best]
    linked=set()
    for o in opens:
        s,t=o['space'],o['other_space']
        if t is None or o['kind'] not in ('open','door'):continue
        if t in layout['routes']:linked.add(s)
        if s in layout['routes']:linked.add(t)
    for s,(_,_,t,wall,arc) in layout['unit_doors'].items():
        virtual=layout.get('dashed',{}).get((s,t),[])+layout.get('dashed',{}).get((t,s),[])
        schematic=arc and any(seg.distance(arc[1])<.01 for seg in virtual)
        if arc and (s not in linked or schematic):
            near=[o for o in opens if o['kind']=='door' and {o['space'],o['other_space']}=={s,t}]
            if not any(sh.LineString([o['p1'],o['p2']]).distance(arc[1])<2 for o in near):
                door(s,t,wall,arc[1],arc[2],arc=True)
        elif s not in linked:door(s,t,wall)
    for s,t,wall,arc in layout['more_doors']:
        virtual=layout.get('dashed',{}).get((s,t),[])+layout.get('dashed',{}).get((t,s),[])
        schematic=any(seg.distance(arc[1])<.01 for seg in virtual)
        near=[o for o in opens if (o['kind']=='door' or o['kind']=='open' and not schematic) and {o['space'],o['other_space']}=={s,t}]
        if not any(sh.LineString([o['p1'],o['p2']]).distance(arc[1])<2 for o in near):
            door(s,t,wall,arc[1],arc[2],arc=True)

def lift_stops(b,level,s):
    """井道经过的楼层与实际停靠分开；对象 stops 只限定门。"""
    from authoring import selected_levels
    cell=level['layout']['cells'][s]
    plan=level['layout']['plan']
    spec=plan.get('specs',{}).get(cell.get('local',cell['base']),{})
    if 'stops' not in spec:
        for name,(_,_,origin) in b.cores.items():
            if name==cell['base']:
                spec=b.plans[origin].get('specs',{}).get(b.aliases.get((origin,name),name),{})
                break
    if 'stops' not in spec:return True
    stops=spec['stops']
    if not isinstance(stops,list) or not all(isinstance(v,str) for v in stops):
        from syntax import InputError
        raise InputError('core.stops 请写层号或层段数组')
    return level['id'] in selected_levels(','.join(stops),b.levels,part=level['part'])


def lift_gap(source,wall):
    """墙中间连续的白缺口，两端必须仍看得见墙；留白整面不能算门。"""
    if source is None:return
    _,gray,inv=source
    n=max(3,round(wall.length/.08)+1)
    pts=sh.get_coordinates(sh.line_interpolate_point(wall,np.linspace(0,wall.length,n)))
    u=pts[-1]-pts[0];side=np.array([-u[1],u[0]])/wall.length
    xy=pts[:,None,:]+side*np.linspace(-.1,.1,5)[:,None]
    px=np.rint(xy@inv[:2,:2].T+inv[:2,2]).astype(int)
    valid=(px[...,0]>=0)&(px[...,0]<gray.shape[1])&(px[...,1]>=0)&(px[...,1]<len(gray))
    ink=(gray[px[...,1].clip(0,len(gray)-1),px[...,0].clip(0,gray.shape[1]-1)]<160).any(1)
    i=0;gaps=[]
    while i<n:
        j=i
        while j<n and not ink[j] and valid[j].all():j+=1
        width=(j-i-1)*wall.length/(n-1)
        if 0<i<j<n and width>=1.1-1e-7 and ink[i-1] and ink[j]:
            gaps.append((width,wall.interpolate((i+j-1)*wall.length/(2*(n-1)))))
        i=max(i+1,j+1)
    return max(gaps,key=lambda v:v[0],default=None)


def roomy(p,q,w):
    """共墙上前后都有净深的一段。井与井之间的窄缝开不了门；整间都窄的房照旧。"""
    import plan_doors
    if w is None or w.length<.6 or p.buffer(-.4).is_empty or q.buffer(-.4).is_empty:return w
    a,b=np.array(w.coords)[[0,-1]]
    n=round(w.length/.1)+2
    pts=a+np.linspace(0,1,n)[:,None]*(b-a)
    tangent=(b-a)/w.length
    ok=plan_doors.clearance(p,q,pts,np.array([-tangent[1],tangent[0]]))
    runs=np.flatnonzero(np.diff(np.r_[False,ok,False])).reshape(-1,2)
    if not len(runs):return
    i,j=max(runs,key=lambda r:r[1]-r[0])
    return w if i<=1 and j>=n-1 else sh.LineString([pts[i],pts[j-1]])


def home_sides(b,level,lifts,root,cache):
    """同一口井在画了图的那层，门朝哪侧。"""
    import plan_doors
    layout=level['layout']
    found={}
    for s in lifts:
        base=layout['cells'][s]['base']
        origin=b.cores[base][2] if base in b.cores else None
        ref=next((l for l in b.levels if l.get('template')==origin and l['layout'] is not layout),None)
        if ref is None:continue
        if 'lift_doors' not in ref['layout']:
            plan_doors.ready(ref['layout'])
            lift_doors(b,ref,None,root,cache,None)
        row=next((r for k,r in ref['layout'].get('lift_doors',{}).items() if ref['layout']['cells'][k]['base']==base),None)
        if row:found[s]=row[-1]
    return found


def lift_doors(b,level,door,root,cache,note):
    from declare import core_use
    from facade import parts
    layout=level['layout'];cells=layout['cells'];plan=layout['plan']
    lifts=[s for s,c in cells.items() if core_use(c['role'])=='lift' and not upper(c)]
    if not lifts:return
    if 'lift_doors' not in layout:
        source=drawing({'plan':dict(c=plan.get('c') or plan.get('basis'))},root,cache)
        choices={s:[] for s in lifts}
        whole=[s for s,c in cells.items() if unit(c)]
        for s in lifts:
            p=cells[s]['p']
            for t,c in cells.items():
                if upper(c) or t==s:continue
                role=c['role'];r=role_name(role)
                rank={'circulation.lift_lobby':0,'circulation.vestibule':1,'circulation.lobby':2}.get(role)
                if rank is None:
                    if r=='corridor':rank=3
                    elif role.startswith('parking.') or (len(whole)==1 and t in whole and c['p'].area>=.5*plan['out'].area):rank=4
                    else:continue
                for wall in parts(sh.line_merge(overlay.intersection(p,c['p'])).simplify(.0001)):
                    if not plan.get('c'):wall=roomy(p,c['p'],wall)
                    if wall is None or wall.length<1.1-1e-7:continue
                    d=np.array(wall.centroid.coords[0])-np.array(p.centroid.coords[0])
                    axis=int(abs(d[1])>abs(d[0]));side=(axis,int(d[axis]>0))
                    gap=lift_gap(source,wall)
                    if layout.get('dense'):
                        import plan_doors
                        if not plan_doors.lift_clear(layout,s,t,wall,gap):continue
                    choices[s].append((gap is None,rank,-wall.length,t,wall,gap,side))
        # 同排相邻的井以共同可开的方向为准；不可为了统一方向开进禁用空间。
        homes=home_sides(b,level,lifts,root,cache) if not plan.get('c') else {}
        groups=[]
        for s in lifts:
            group={s}
            for other in list(groups):
                if any(cells[s]['p'].distance(cells[t]['p'])<.4 and min(abs(cells[s]['p'].centroid.x-cells[t]['p'].centroid.x),abs(cells[s]['p'].centroid.y-cells[t]['p'].centroid.y))<.35 for t in other):
                    group|=other;groups.remove(other)
            groups.append(group)
        proposals=layout['lift_doors']={}
        for group in groups:
            available=[{r[-1] for r in choices[s]} for s in group if choices[s]]
            common=set.intersection(*available) if available else set()
            manual_sides=[]
            for s in group:
                names={s,cells[s]['base'],cells[s].get('local')}
                for raw in plan['raw'].get('doors',[]):
                    if not isinstance(raw,list) or len(raw)<3 or not any(n in names for n in raw[:2]):continue
                    target=next((n for n in raw[:2] if n not in names),None)
                    manual_sides.extend(r[-1] for r in choices[s] if target in (r[3],cells[r[3]]['base'],cells[r[3]].get('local')))
            def score(d):
                return (d not in manual_sides,bool(homes) and d not in {homes[s] for s in group if s in homes},sum(min((r[0],r[1]) for r in choices[s] if r[-1]==d)[0]*10+min(r[1] for r in choices[s] if r[-1]==d) for s in group if choices[s]))
            direction=min(common,key=score,default=None)
            for s in group:
                rows=[r for r in choices[s] if direction is None or r[-1]==direction]
                if rows:proposals[s]=min(rows,key=lambda r:r[:3])
    if door is None:return
    missing=[]
    manual=plan['raw'].get('doors',[])
    for s in lifts:
        if not lift_stops(b,level,s):continue
        names={s,cells[s]['base'],cells[s].get('local')}
        if any(isinstance(r,list) and len(r)>2 and any(n in names for n in r[:2]) for r in manual):continue
        if any(o['kind']=='door' and s in (o['space'],o['other_space']) for o in level['opens']):continue
        row=layout['lift_doors'].get(s)
        if row is None:missing.append(cells[s].get('local',cells[s]['base']));continue
        _,_,_,t,wall,gap,_=row
        door(s,t,wall,gap[1] if gap else None,1.1,lift=True,observed=gap is not None)
    if missing:note('core.lift', '电梯 '+ '、'.join(sorted(missing))+' 未邻接可设门的公共空间，未补门，请核井位或停层')


def connect(b,level,door,note):
    """以已有通道为零代价，优先用公共空间到达厅、梯。"""
    from facade import parts
    cells=level['layout']['cells']
    roles={s:role_name(c['role']) for s,c in cells.items()}
    from declare import core_use
    targets={s for s,r in roles.items() if r in ('stairwell','lobby') or core_use(cells[s]['role'])=='lift' and lift_stops(b,level,s)}
    if not targets:return
    entry=set()
    doors=set()
    walls=defaultdict(dict)
    for o in level['opens']:
        if o['kind'] not in ('door','open'):continue
        s,t=o['space'],o['other_space']
        if t is None:
            detail=b.aperture_details.get(level['owners'][s]+':door:'+o['id'],{})
            if detail.get('kind') not in ('louver','loading'):
                entry.add(s)
                if o['kind']=='door':doors.add(s)
        else:walls[s][t]=walls[t][s]=None
    if not entry:return
    start=max(doors or entry,key=lambda s:(roles[s]=='lobby',roles[s]=='corridor',cells[s]['p'].area,s))
    keys=[s for s in cells if not upper(cells[s]) and roles[s] not in ('shaft','atrium','plenum','attic')]
    polygons=[cells[s]['p'] for s in keys]
    for i,j in zip(*sh.STRtree(polygons).query(polygons)):
        if i>=j:continue
        s,t=keys[i],keys[j]
        if t in walls[s] or s in level['layout']['isolated'] or t in level['layout']['isolated']:continue
        if level['layout']['has_halls'] and (unit(cells[s]) or unit(cells[t])) and roles[s] not in HALL and roles[t] not in HALL:continue
        wall=max((w for w in (roomy(polygons[i],polygons[j],w) for w in parts(overlay.intersection(polygons[i],polygons[j]))) if w),
                 key=lambda w:w.length,default=None)
        if wall and wall.length>=.8:walls[s][t]=walls[t][s]=wall
    queue=[(0,start)]
    dist={start:0}
    prev={}
    while queue:
        d,s=heapq.heappop(queue)
        if d!=dist[s]:continue
        for t,w in walls[s].items():
            cost=0 if w is None else 1+.1/w.length+2*(roles[t] not in HALL|{'stairwell'})
            if d+cost<dist.get(t,float('inf')):
                dist[t]=d+cost
                prev[t]=s
                heapq.heappush(queue,(d+cost,t))
    for target in sorted(targets):
        if target not in dist:
            note('首层',f'{start} 至 {target} 无可用共墙通路')
            continue
        t=target
        while t!=start:
            s=prev[t]
            if walls[s][t] is not None:
                door(s,t,walls[s][t])
                walls[s][t]=walls[t][s]=None
            t=s
