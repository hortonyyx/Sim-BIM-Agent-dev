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

def swing(gray,inv,wall):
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
        return gray[np.rint(y).astype(int).clip(0,gray.shape[0]-1),np.rint(x).astype(int).clip(0,gray.shape[1]-1)]<204
    best=None
    for side in (-1,1):
        leaf=np.logical_or.reduce([ink(hinges+d,side*np.linspace(.15,.74,12))
                                  for d in (-.04,0,.04)]).mean(1)
        if leaf.max()<.5:continue
        for sign in (-1,1):
            dx,dy=sign*np.cos(angle),side*np.sin(angle)
            for radius in np.arange(.75,1.26,.05):
                middle=hinges[:,0]+sign*radius/2
                valid=(middle>=.39)&(middle<=wall.length-.39)&(leaf>=.5)
                if not valid.any():continue
                def curve(r):return ink(hinges[valid]+dx*r,dy*r)
                arc=np.logical_or.reduce([curve(radius+d) for d in (-.04,0,.04)]).mean(1)
                contrast=arc-.5*(curve(radius-.17).mean(1)+curve(radius+.17).mean(1))
                score=np.where((arc>=.63)&(contrast>.46),contrast+.3*leaf[valid],0)
                i=score.argmax()
                if score[i] and (not best or score[i]>best[0]):
                    best=float(score[i]),wall.interpolate(middle[valid][i]),float(radius)
    return best

def unit(c):
    return c['role'].split('.')[0] in UNIT or role_name(c['role']) in OLD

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
            w=max(parts(edge),key=lambda e:e.length,default=None)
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
            found=[g for w in parts(sh.line_merge(edge).simplify(.0001)) if w.length>=.9-1e-7 for g in gaps(w)]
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
                        if key not in cache:cache[key]=swing(*source[1:],wall)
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
        if s not in linked:
            if arc:door(s,t,wall,arc[1],arc[2],arc=True)
            else:door(s,t,wall)
    for s,t,wall,arc in layout['more_doors']:
        near=[o for o in opens if o['kind'] in ('door','open') and {o['space'],o['other_space']}=={s,t}]
        if not any(sh.LineString([o['p1'],o['p2']]).distance(arc[1])<2 for o in near):
            door(s,t,wall,arc[1],arc[2],arc=True)

def connect(b,level,door,note):
    """以已有通道为零代价，优先用公共空间到达厅、梯。"""
    from facade import parts
    cells=level['layout']['cells']
    roles={s:role_name(c['role']) for s,c in cells.items()}
    targets={s for s,r in roles.items() if r in ('stairwell','lobby')}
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
        wall=max(parts(overlay.intersection(polygons[i],polygons[j])),key=lambda w:w.length,default=None)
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
