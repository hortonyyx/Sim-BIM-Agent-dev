"""Short D declarations -> SDK source_polygon_v1 templates."""
import overlay
import difflib, re, math
from collections import Counter,defaultdict
import shapely as sh
from shapely.geometry.polygon import orient
import check,syntax,rescue
from syntax import InputError
from src.agent.roles import require_role, ROOM_TYPES

def num(v):
    x=float(v)
    if not math.isfinite(x): raise InputError('请填有限数字')
    return round(x,6)

def fid(v):
    v=re.sub(r'[\s/第]','',str(v).upper())
    if v in ('GF','G','F0','0','0F','GROUND','首层','地面层'): return 'G'
    m=re.fullmatch(r'[FL]?0*(\d+)(?:F|楼|层)?',v)
    return 'F'+str(int(m[1])) if m else v

def ids(v):
    if isinstance(v,list):
        for item in v: yield from ids(item)
        return
    for s in re.split('[,，、]',str(v)):
        t=[fid(x) for x in re.split('[-~至–—]',s)]
        if len(t)==1: yield t[0]
        else:
            first,last=t
            if 'G' in t:
                first,last=['F0' if x=='G' else x for x in t]
            a,b=[re.fullmatch(r'(.*?)(\d+)',x) for x in (first,last)]
            if not a or not b: raise InputError('层号范围请用相同前缀')
            if {a[1],b[1]}=={'B','F'}:
                limits={m[1]:int(m[2]) for m in (a,b)}
                for k in range(limits['B'],0,-1): yield 'B'+str(k)
                for k in range(limits['F']+1): yield fid('F'+str(k))
                continue
            if a[1]!=b[1]: raise InputError('层号范围请用相同前缀')
            lo,hi=sorted((int(a[2]),int(b[2])))
            for k in range(lo,hi+1): yield fid(a[1]+str(k))

def poly(raw):
    if isinstance(raw,sh.Polygon):return raw
    if len(raw)==4 and not isinstance(raw[0],list):
        p=sh.box(*map(num,raw))
    else:
        p=sh.Polygon([[num(x),num(y)] for x,y in raw])
    if not p.is_valid or p.area<.001: raise InputError('角点按环顺序写，避免自交或零面积')
    return rescue.grid(p)

def pieces(p):
    return sorted([g for g in sh.get_parts(p) if g.area>1e-7],key=lambda g:-g.area)

def same_core(a,b):
    return role_name(a[0])==role_name(b[0]) and a[1].equals(b[1])

def between(value,levels,part):
    """B1-RF、M-F3 这类两端前缀不同的范围，按楼层实际上下顺序取。"""
    names=[l['id'] for l in sorted(levels,key=lambda l:l['z']) if part is None or l['part']==part]
    found=set()
    for s in value if isinstance(value,list) else re.split('[,，、]',str(value)):
        ends=[fid(x) for x in re.split('[-~至–—]',str(s))]
        if len(ends)==2 and set(ends)<=set(names):
            a,b=sorted(map(names.index,ends))
            found.update(names[a:b+1])
        else:found.update(ids(s))
    return found

def selected_levels(value,levels,review=None,path='levels',part=None):
    valid={l['id'] for l in levels if part is None or l['part']==part}
    try:
        selected=valid if value=='*' else set(ids(value))
    except Exception:
        try:selected=between(value,levels,part)
        except Exception:raise InputError('levels 请写层号或范围，如 G-F2')
    aliases={fid(l.get('label') or l['id']):l['id'] for l in levels if part is None or l['part']==part}
    selected={aliases.get(k,k) for k in selected}|(selected&valid)
    if review is not None:
        if not valid and part is not None:
            review.append(f'{path}：未找到分部 {part}，已跳过')
        elif selected-valid:
            ordered=sorted(selected-valid,key=lambda x:(len(x),x))
            review.append(f'{path}：已跳过不存在的层号 {check.ranges(ordered)}')
    return selected & valid

def core_use(role):
    if role in ('lift','elevator','shaft.lift','电梯'): return 'lift'
    return role_name(role)

def ring(p):
    return [list(pt) for pt in p.coords[:-1]]

def shape(p):
    p=orient(p.simplify(0),1)
    return dict(polygon=ring(p.exterior),holes=[ring(h) for h in p.interiors])

def evidence(ref,reason,confidence):
    return dict(source_refs=[ref],assumptions=[reason+'，置信度'+confidence])

def lines(p):
    for a,b in check.segments(p):
        for d in (0,1):
            if abs(a[d]-b[d])<1e-6:
                yield d,a[d],*sorted((a[1-d],b[1-d]))

def kind(role):
    head=canonical(role)
    if head.startswith('stair'):return 'stair'
    if head.startswith('shaft'):return 'shaft'
    return 'toilet' if head=='service.toilet' else None

def marks(plan,drawings):
    """备料时从图上认出的楼梯、电梯、管井和厕所，换到这一层的坐标。"""
    import paper
    c=plan['c']
    d=next((d for d in drawings if d['id']==c.get('drawing')),None)
    out=[]
    for b in (d or {}).get('blocks',[]):
        what=kind(b.get('suggestion') or '')
        if not what:continue
        q=paper.geometry(paper.matrix(c),sh.Polygon(b['outer'],b.get('holes',[])))
        out.append((what,q))
    return out

def lean(items,refs,fixed=(),signs=(),minimum=6):
    """手写的房间，有的读得准，有的普遍偏半米。先量一遍偏多少，准的不动。
    偏的先认符号：压着图上认出的同类楼梯、井道，就用它的边；其余整道墙挪到最近的墙线。
    返回每间各条边的新位置 {房间:{(方向,原位置):新位置}}。"""
    edges=defaultdict(list)
    held=defaultdict(list)
    for name,(role,p) in items.items():
        if p is None:continue
        for d,v,l,h in lines(p):(held if name in fixed else edges)[d,v].append((l,h,name))
    # 首尾相连的算一道墙，一起动；隔开的只是碰巧同一个数，各挪各的。
    runs=[]
    for (d,v),spans in edges.items():
        part=[]
        for span in sorted(spans):
            if part and span[0]>max(h for _,h,_ in part)+.3:
                runs.append((d,v,part))
                part=[]
            part.append(span)
        runs.append((d,v,part))
    def near(d,v,spans,reach,cover,cost):
        found=[]
        for axis,t,a,b in refs:
            if axis!=d or abs(t-v)>reach:continue
            share=sum(max(0,min(b,h)-max(a,l)) for l,h,_ in spans)/max(.1,sum(h-l for l,h,_ in spans))
            if share>=cover:found.append((share-cost*abs(t-v),t))
        return max(found)[1] if found else None
    gaps=[abs(t-v) for d,v,spans in runs for s in spans if (t:=near(d,v,[s],.75,.5,2)) is not None]
    if len(gaps)<minimum or np.median(gaps)<.12:return {}
    reach=min(1,4*np.median(gaps))
    deviation=float(np.median(gaps))
    pairs=[]
    for name,(role,p) in items.items():
        if p is None or name in fixed or p.area<.95*p.envelope.area:continue
        same=[]
        for i,(what,q) in enumerate(signs):
            if what!=kind(role):continue
            if q.area<=.7*q.envelope.area:
                # A concave symbol may use its envelope only with strong overlap.
                box=q.envelope
                both=p.intersection(box).area
                if both/(p.area+box.area-both)<.7 or p.intersection(q).area<.7*q.area:continue
                same.append((both,(i,),box))
            else:same.append((p.intersection(q.envelope).area,(i,),q.envelope))
        # 一个框盖住好几块同类符号，就按合起来的外框认。
        inside=[(i,q) for both,i,q in same if both>=.5*q.area]
        if len(inside)>1:
            whole=sh.union_all([q for _,q in inside]).envelope
            same.append((p.intersection(whole).area,sum((i for i,_ in inside),()),whole))
        for both,i,q in same:
            share=both/(p.area+q.area-both)
            shift=max(abs(a-b) for a,b in zip(p.bounds,q.bounds))
            if shift>1 and shift>5*deviation and both<.25*min(p.area,q.area):continue
            if share>=.1:pairs.append((share,name,i,q.bounds))
    pins={}
    seen=set()
    for _,name,used,bounds in sorted(pairs,reverse=True):
        if seen&{name,*used}:continue
        seen|={name,*used}
        for n,(v,t) in enumerate(zip(items[name][1].bounds,bounds)):pins.setdefault((name,n%2,v),t)
    moves=[]
    for d,v,spans in runs:
        if any(min(b,h)-max(a,l)>-.3 for a,b,_ in held[d,v] for l,h,_ in spans):
            moves.append(None)
            continue
        pin=[(h-l,pins[name,d,v]) for l,h,name in spans if (name,d,v) in pins]
        if pin:
            moves.append(max(pin)[1])
            continue
        size=min(items[name][1].bounds[d+2]-items[name][1].bounds[d] for *_,name in spans)
        moves.append(near(d,v,spans,reach if size>=1.2 else min(reach,.45*size),.5 if len(spans)==1 else .3,.6))
    protected=[]
    for what,q in signs:
        if what not in ('stair','shaft') or q.is_empty:continue
        names=[name for name,(role,p) in items.items() if p is not None and kind(role)==what and p.intersects(q)]
        if names and sh.union_all([items[n][1] for n in names]).intersection(q).area>=.3*q.area:
            protected.append((q,names))
    def coverage(q,names,out):
        polygons=[]
        for name in names:
            p=items[name][1]
            at=out.get(name,{})
            def ring(r):return [[at.get((d,v),v) for d,v in enumerate(pt)] for pt in r.coords]
            moved=sh.Polygon(ring(p.exterior),[ring(r) for r in p.interiors])
            if moved.is_valid:polygons.append(moved)
        return sh.union_all(polygons).intersection(q).area
    # 挪完把哪间压掉一半以上，就放回它那个方向的墙。
    released=set()
    while True:
        out=defaultdict(dict)
        for (d,v,spans),t in zip(runs,moves):
            if t is not None:
                for *_,name in spans:
                    if (name,d) not in released:out[name][d,v]=float(t)
        bad={(name,d) for name,at in out.items() for d in (0,1)
             if at.get((d,items[name][1].bounds[d+2]),items[name][1].bounds[d+2])-at.get((d,items[name][1].bounds[d]),items[name][1].bounds[d])
                <.5*(items[name][1].bounds[d+2]-items[name][1].bounds[d])}
        if bad:
            for n,(d,v,spans) in enumerate(runs):
                if any((name,d) in bad for *_,name in spans):moves[n]=None
            continue
        lost=next(((q,names) for q,names in protected if coverage(q,names,out)+1e-8<.3*q.area),None)
        if lost is None:return dict(out)
        q,names=lost
        candidates=[]
        for name in names:
            for d in (0,1):
                at=out.get(name,{})
                keys=[key for key,t in at.items() if key[0]==d and abs(t-key[1])>1e-9]
                if not keys:continue
                trial={n:at.copy() for n,at in out.items()}
                impact=sum(abs(at[key]-key[1])*(items[name][1].bounds[3-d]-items[name][1].bounds[1-d]) for key in keys)
                for key in list(trial[name]):
                    if key[0]==d:trial[name].pop(key)
                candidates.append((coverage(q,names,trial),impact,name,d))
        if not candidates:raise ValueError('Symbol coverage cannot be restored')
        current=coverage(q,names,out)
        improving=[row for row in candidates if row[0]>current+1e-8]
        _,_,name,d=min(improving or candidates,key=lambda row:(row[1],-row[0],row[2],row[3]))
        released.add((name,d))


def registered(plan,d,value,inverse=False):
    registration=plan.get('registration')
    if registration is None:return value
    result=registration['inverse' if inverse else 'forward'][d](value)
    return float(result) if np.ndim(result)==0 else result


def well_nodes(cores):
    """Prefer a registered well corner, then its wall, when collapsing nodes."""
    polygons=[rescue.grid(q) for role,q,_ in cores.values() if core_use(role) in ('stairwell','lift','shaft')]
    points=sh.STRtree([sh.Point(pt) for q in polygons for r in (q.exterior,*q.interiors) for pt in r.coords])
    walls=sh.STRtree([sh.LineString([a,b]) for q in polygons for a,b in check.segments(q)])
    def rank(pt):
        p=sh.Point(pt)
        if len(points.query(p,predicate='dwithin',distance=1e-8)):return 2
        return int(bool(len(walls.query(p,predicate='dwithin',distance=1e-8))))
    return rank


def couple(plans,drawings):
    """Agree on walls of vertical spaces at the same original world position."""
    parent={};spans={};groups=defaultdict(list);anchors=set();fixed=set()
    def find(n):
        parent.setdefault(n,n)
        if parent[n]!=n:parent[n]=find(parent[n])
        return parent[n]
    def join(a,b):parent[find(a)]=find(b)
    originals={}
    for k,p in plans.items():
        own={**p['prelean_core'],**p['prelean_rooms']}
        originals[k]=own
        refs={'@core:'+n:row for n,row in p.get('shared_before',{}).items()}
        held=set(p.get('block_names',{}).values())|p.get('draft_names',set())
        import reading_units
        held |= reading_units.fixed_rooms(k,p)
        for n,(role,q) in {**own,**refs}.items():
            if q is None:continue
            nodes=[]
            for d,v,a,b in lines(q):
                node=(k,n,d,v);find(node);spans.setdefault(node,[]).append((a,b));nodes.append(node)
                if n in held:fixed.add(node)
            use=core_use(role)
            if use not in ('stairwell','lift','shaft'):continue
            original=p.get('unleaned_core',{}).get(n,(None,None))[1]
            if n.startswith('@core:'):
                ref=p.get('raw',{}).get('core')
                if isinstance(ref,str) and ref in plans:original=plans[ref].get('unleaned_core',{}).get(n[6:],(None,None))[1]
            if original is None:
                original=sh.transform(q,lambda a:np.column_stack([registered(p,d,a[:,d]) for d in (0,1)])) if p.get('registration') else q
            groups[use,original.normalize().wkb].append((k,n,set(nodes)))
        by_axis=defaultdict(list)
        for node,parts in list(spans.items()):
            if node[0]==k:
                for a,b in parts:by_axis[node[2:]].append((a,b,node))
        for rows in by_axis.values():
            previous=None;end=-math.inf
            for a,b,node in sorted(rows):
                if previous is not None and a<=end+.3:join(previous,node)
                previous=node;end=max(end,b) if a<=end+.3 else b
    # The same original well can have slightly different outlines on different
    # storeys. Join overlapping instances, but never two wells on one plan.
    keys=list(groups)
    for i,key in enumerate(keys):
        if not groups[key]:continue
        a=sh.from_wkb(key[1])
        for other in keys[i+1:]:
            if not groups[other] or key[0]!=other[0]:continue
            if {k for k,_,_ in groups[key]}&{k for k,_,_ in groups[other]}:continue
            b=sh.from_wkb(other[1])
            threshold=.3 if key[0] in ('stairwell','lift') else .65
            if a.intersection(b).area/max(a.area,b.area)<threshold:continue
            groups[key].extend(groups[other]);groups[other]=[]
    linked=set()
    for rows in groups.values():
        if len({k for k,_,_ in rows})<2:continue
        if not any(any(abs(t-v)>1e-6 for (d,v),t in plans[k]['lean_moves'].get(n,{}).items())
                   for k,n,_ in rows if not n.startswith('@core:')):continue
        wall=defaultdict(list)
        for k,n,nodes in rows:
            q=originals[k][n][1] if not n.startswith('@core:') else plans[k]['shared_before'][n[6:]][1]
            for node in nodes:
                d,v=node[2:]
                side=0 if abs(v-q.bounds[d])<1e-6 else 1 if abs(v-q.bounds[d+2])<1e-6 else ('inner',v)
                wall[d,side].append(node)
                if not n.startswith('@core:'):anchors.add(node)
        for nodes in wall.values():
            if len({node[0] for node in nodes})<2:continue
            for node in nodes[1:]:join(nodes[0],node)
            linked.update(nodes)
    components=defaultdict(list)
    for node in parent:components[find(node)].append(node)
    linked={find(node) for node in linked}
    targets={}
    for root in linked:
        nodes=components[root];votes=defaultdict(list)
        for k,n,d,v in nodes:
            if (k,n,d,v) in anchors:votes[k].append(registered(plans[k],d,plans[k]['lean_moves'].get(n,{}).get((d,v),v)))
        values=[t for row in votes.values() for t in row]
        if not values:continue
        if not any(abs(plans[k]['lean_moves'].get(n,{}).get((d,v),v)-v)>1e-6
                   for k,n,d,v in nodes if (k,n,d,v) in anchors):continue
        v=nodes[0][3]
        targets[root]=None if fixed.intersection(nodes) or max(values)-min(values)>.3+1e-8 else float(np.median([np.median(row) for row in votes.values()]))
        if targets[root] is not None:targets[root]=float(sh.set_precision(sh.Point(targets[root],0),.001).x)
    def moves_for(k):
        result={n:at.copy() for n,at in plans[k]['lean_moves'].items() if not n.startswith('@core:')}
        for root,t in targets.items():
            for plan,n,d,v in components[root]:
                if plan==k and not n.startswith('@core:'):result.setdefault(n,{})[d,v]=v if t is None else registered(plans[k],d,t,inverse=True)
        return result
    def moved(q,at):
        def ring(r):return [[at.get((d,v),v) for d,v in enumerate(pt)] for pt in r.coords]
        return sh.Polygon(ring(q.exterior),[ring(r) for r in q.interiors])
    # Agreement must still satisfy the existing validity, size and symbol checks.
    while True:
        revert=set()
        for k,p in plans.items():
            at=moves_for(k);current={n:(role,None if q is None else moved(q,at.get(n,{}))) for n,(role,q) in originals[k].items()}
            bad=set()
            for n,(_,q) in originals[k].items():
                if q is None:continue
                r=current[n][1]
                if not r.is_valid or any(r.bounds[d+2]-r.bounds[d]<.5*(q.bounds[d+2]-q.bounds[d]) for d in (0,1)):bad.add(n)
            wells={n for n,(role,q) in p['prelean_core'].items() if q is not None and core_use(role) in ('stairwell','lift','shaft')}
            for n in wells:
                others=wells-{n}
                q=originals[k][n][1];r=current[n][1]
                if not others or not r.is_valid:continue
                before=sh.union_all([originals[k][other][1] for other in others])
                after=sh.union_all([current[other][1] for other in others if current[other][1].is_valid])
                # A narrow well beside a stair can already overlap its hand box.
                # Moving the exposed strip inside the stair must not erase it.
                if q.difference(before).area>1e-6 and r.difference(after).area<1e-6:bad.add(n)
            for n in wells:
                old=p.get('unleaned_core',{}).get(n,(None,None))[1]
                if old is None or not current[n][1].is_valid:continue
                fresh=sh.transform(current[n][1],lambda a:np.column_stack([registered(p,d,a[:,d]) for d in (0,1)]))
                for other,(role,obstacle) in p.get('unleaned_all_core',{}).items():
                    if other in p['prelean_core'] or core_use(role) not in ('stairwell','lift','shaft'):continue
                    if old.intersection(obstacle).area>1e-7:continue
                    overlap=fresh.intersection(obstacle).area
                    if overlap<=1e-7:continue
                    choices=[]
                    for root,t in targets.items():
                        if t is None:continue
                        keys=[(d,v) for plan,name,d,v in components[root] if (plan,name)==(k,n)]
                        if not keys:continue
                        trial=at.get(n,{}).copy()
                        impact=sum(abs(trial.get(key,key[1])-key[1]) for key in keys)
                        for key in keys:trial[key]=key[1]
                        q=moved(originals[k][n][1],trial)
                        if not q.is_valid:continue
                        q=sh.transform(q,lambda a:np.column_stack([registered(p,d,a[:,d]) for d in (0,1)]))
                        if q.intersection(obstacle).area<overlap-1e-7:choices.append((impact,root))
                    # An agreed wall must not newly cut into a separate well
                    # drawn by the survey: that would split its stack at a scope end.
                    if choices:revert.add(min(choices)[1])
            for what,q in marks(p,drawings) if p.get('c') else ():
                if what not in ('stair','shaft'):continue
                names=[n for n,(role,r) in originals[k].items() if r is not None and kind(role)==what and r.intersects(q)]
                if not names or sh.union_all([originals[k][n][1] for n in names]).intersection(q).area<.3*q.area:continue
                if any(not current[n][1].is_valid for n in names) or sh.union_all([current[n][1] for n in names]).intersection(q).area+1e-8<.3*q.area:bad.update(names)
            for n in bad:
                for node in parent:
                    if node[:2]==(k,n) and find(node) in targets and targets[find(node)] is not None and abs(targets[find(node)]-registered(p,node[2],node[3]))>1e-9:revert.add(find(node))
        if not revert:break
        for root in revert:targets[root]=None
    targets={root:t if t is None or any(abs(t-registered(plans[node[0]],node[2],node[3]))>1e-9 for node in components[root]) else None for root,t in targets.items()}
    for k,p in plans.items():
        p['lean_moves']={n:{key:t for key,t in at.items() if abs(key[1]-t)>1e-9} for n,at in moves_for(k).items()}
        p['lean_moves']={n:at for n,at in p['lean_moves'].items() if at}
        p['tie_locks']={(d,t):t for root,t in targets.items() if t is not None for plan,n,d,v in components[root] if plan==k}
        for field in ('core','rooms'):
            for n,(role,q) in p['prelean_'+field].items():
                at=p['lean_moves'].get(n)
                p[field][n]=(role,rescue.grid(moved(q,at))) if q is not None and at else (role,q)
            p['postlean_'+field]=p[field].copy()
    for p in plans.values():
        ref=p.get('raw',{}).get('core')
        source=plans.get(ref,{}) if isinstance(ref,str) else {}
        p['inherited_moves']={n:{(d,a[d]):registered(p,d,registered(source,d,b[d]),inverse=True)
                                for a,b in zip(q.exterior.coords,p['shared_after'][n][1].exterior.coords) for d in (0,1)
                                if abs(a[d]-registered(p,d,registered(source,d,b[d]),inverse=True))>1e-9}
                              for n,(_,q) in p.get('shared_before',{}).items()}

def snap(items,outline,walls,stats,locked):
    groups=defaultdict(list)
    for role,p in items.values():
        if p is not None:
            for d,v,l,h in lines(p): groups[d,v].append((l,h))
    targets=locked.copy()
    for (d,v),spans in groups.items():
        if (d,v) in targets: continue
        for source,limit,refs in [('outline',.35,lines(outline)),('drawing',.25,walls)]:
            choices=[]
            for axis,value,a,b in refs:
                if d!=axis or abs(value-v)>limit+1e-8: continue
                overlap=sum(max(0,min(b,h)-max(a,l)) for l,h in spans)
                # 轮廓拐点处两条同轴边可能只在端点相遇，毫米误差会留下短台阶。
                if source=='outline' and abs(value-v)<.01 and any(max(a,l)-min(b,h)<.01 for l,h in spans):
                    choices.append((math.inf if value==v else 1/abs(value-v),value))
                elif overlap>.3: choices.append((overlap/(1+abs(v-value)*3),value))
            if choices:
                target=max(choices)[1]
                targets[d,v]=target
                stats.append([source,d,v,target])
                break
    for name,(role,p) in items.items():
        if p is None: continue
        def ring(r):return [[targets.get((d,v),v) for d,v in enumerate(pt)] for pt in r.coords]
        q=sh.Polygon(ring(p.exterior),[ring(r) for r in p.interiors])
        if not q.is_valid:
            stats.append(['保留原边',name])
            continue
        items[name]=(role,q)
    return targets

import json
from pathlib import Path
CAT=json.loads(Path(__file__).with_name('room_types.json').read_bytes())
TYPES={x['code']:x for x in CAT['types']}
def canonical(v):
    aliases={'shaft':'shaft.general','lift':'shaft.lift','elevator':'shaft.lift','电梯':'shaft.lift','电梯井':'shaft.lift',
             'circulation.corridor':'circulation.general','stair':'stair.general','楼梯':'stair.general',
             'toilet':'service.toilet','厕所':'service.toilet','atrium':'circulation.atrium',
             '中庭':'circulation.atrium','井道':'shaft.general','楼梯间':'stair.general'}
    return aliases.get(v.lower(),v)

def role_name(v):
    v=canonical(v)
    if v in ('shaft.lift','shaft.general'):return 'shaft'
    if v=='parking.general':return 'interior parking'
    if v in ('office.general','office.duty'):return 'office'
    if v in ('circulation.lift_lobby','circulation.vestibule'):return 'lobby'
    if v in ('circulation.general','circulation.refuge'):return 'corridor'
    if v=='pantry': v='service.general'
    if v in TYPES:
        return next((k for k,t in CAT['old_codes'].items() if t==v),
                    next((k for k,t in CAT['old_codes'].items() if t==v.split('.')[0]+'.general'),'unknown'))
    aliases=dict(open='unknown',duct='shaft',管井='shaft',开敞='unknown',lift='shaft',elevator='shaft',commercial='retail',parking='interior parking',
                 plant='electrical/mechanical',wc='restroom',hall='corridor',shop='retail',stairs='stairwell')
    try: return require_role(aliases.get(v.lower(),v))
    except ValueError: raise InputError(v+' 用途可改为 '+nearest(v,list(ROOM_TYPES)+list(aliases)))

def nearest(k,options):
    return (difflib.get_close_matches(k,options,1,0) or ['有效名称'])[0]

import paper
import numpy as np

class Building:
    def __init__(self,data,pack,facts=None,settled=None):
        self.settled=settled
        self.changed={}
        if settled is not None:
            import settle
            current=settle.snapshot(data,settled['mode'])
            for k,fields in current['rooms'].items():
                prior=settled['rooms'].get(k,{})
                self.changed[k]={n for field,group in fields.items() for n,v in group.items()
                                 if n not in prior.get(field,{}) or v!=prior[field][n]}
        self.facts=facts if facts is not None else data.get('facts',[])
        self.data,self.pack=dict(data),pack
        self.review=[]
        self.stats=dict(snap=[],fit=[],cuts=[],doors=[],stops=[],walls={},windows={})
        if self.settled:self.stats['settled']=self.settled['mode']
        self.errors=syntax.Problems(self.stats.setdefault('all_errors',[]))
        self.plans={}
        self.levels=[]
        self.cores={}
        self.scope={}
        self.cars={}
        self.stated_cars=set()
        self.aliases={}
        self.core_plans=defaultdict(set)
        self.rows=defaultdict(list)
        self.notes=data.get('notes',[])
        if isinstance(self.notes,str): self.notes=[self.notes]
        broken=list(syntax.damaged(data))
        if broken:
            seq=[v for v in broken if v.startswith('notes[')]
            if len(seq)>3 and len(seq)==len(self.notes):
                broken=[v for v in broken if v not in seq]+['notes 全部']
            self.review.append('连续问号，请用 UTF-8 文件重写 '+', '.join(broken))
        self.parse()

    def keys(self,path,row,allowed,required=''):
        if not isinstance(row,dict):
            self.errors.append(path+' 应为对象')
            return False
        for k in sorted(row.keys()-set(allowed.split())):
            self.errors.append(f'{path}.{k}：未识别。改法：核对是否应为 {nearest(k,allowed.split())}')
        missing=set(required.split())-row.keys()
        for k in sorted(missing): self.errors.append(f'{path} 请补 {k}')
        return not missing

    def drawing(self,p):
        name=p.get('image')
        if not name: return None
        drawings=self.pack['drawings']
        d=next((v for v in drawings if name in (v['image'],v['id'],v['file'])),None)
        if not d: raise InputError('image 请改为 '+nearest(name,[x['id'] for x in drawings]))
        f=self.data.get('frame',{})
        c=paper.select(d,p,f,self.review)
        anchors=p.get('anchors',f.get('anchors'))
        if anchors is not None:
            was=paper.turned(d,c,anchors) if p.get('up',f.get('up')) else None
            if was=='':
                raise InputError(f'{name} 的 anchors 和 up={paper.up(c)} 方向不合，改方向请删掉 anchors 或按新方向重填')
            if was:
                self.review.append(f'{name} 的 anchors 是按 up={was} 摆的，已按 up={paper.up(c)} 重新摆放')
            else:
                syntax.calibrate(c,anchors)
                self.stats.setdefault('calibration',{})[name]=c['anchor_max_m']
                if c['anchor_max_m']>.6: self.review.append(f"{name} 控制点最大残差 {c['anchor_max_m']}m，请核点对")
            paper.bind(d,c)
            return c
        if c.get('residual_m',[0,0])[1]>.6:
            self.review.append(f"{name} 外框残差偏大 P90 {c['residual_m'][1]}m，可填 anchors 校准")
        why=p.get('why') or f.get('why')
        if c.get('ambiguous') and (not isinstance(why,str) or len(why.strip())<3):
            self.review.append(f'frame.why {name} 旋转180°贴合度接近，请在 frame.why 写街道或入口依据')
        import streets
        known=streets.facing(self.pack).get(d['id'])
        if known and known['up']!=paper.up(c):
            self.review.append(f"{name} 写了 up={paper.up(c)}，但{known['text']}")
        elif not known and c.get('ambiguous') and c['rotation'] in (180,270):
            self.review.append(f'{name} 选了 up={paper.up(c)}，反向外框同样贴合，请核对街道和入口')
        if c['fit']<.6: self.review.append(f'{name} 外框贴合度 {c["fit"]}，请核米尺与方向')
        scale=num(f.get('scale',1))
        if scale<=0: raise InputError('scale 请填正数')
        if scale!=1:
            if 'strokes' in c: c['strokes']=[[d,x*scale,y*scale,z*scale] for d,x,y,z in c['strokes']]
            c.update(affine=[[v*scale for v in r] for r in c['affine']],
                     walls=[[d,x*scale,y*scale,z*scale] for d,x,y,z in c['walls']])
        paper.bind(d,c)
        return c

    def outline(self,s):
        if isinstance(s,list):
            if not s: raise InputError('outline 不能为空')
            if not isinstance(s[0],list) or all(len(pt)==2 and not isinstance(pt[0],list) for pt in s):
                return poly(s)
            blocks=[poly(v) for v in s]
            out=sh.MultiPolygon(blocks)
            if not out.is_valid: return overlay.union_all(blocks,grid_size=.001)
            return out if len(blocks)>1 else blocks[0]
        arg=s.lower().removeprefix('mesh@').split('+')
        z=num(arg[0])
        r=next((x for x in self.pack['outlines'] if x['z'][0]<=z<x['z'][1]),None)
        if not r: raise InputError(f'高度 {z} 无闭合截面，请按 pack.md 换高度或写多边形')
        section=check.prep.polygon(r)
        parts=pieces(section)
        if arg[1:]==['*'] and parts: return section
        if len(parts)>1 and len(arg)==1: self.review.append(f'{s} 有 {len(parts)} 块，仅取最大块，请核对')
        if len(arg)>2 or len(arg)==2 and (not arg[1].isdigit() or not 1<=int(arg[1])<=len(parts)):
            raise InputError(f'{s} 请用 +1 至 +{len(parts)} 或 +*')
        return parts[int(arg[1])-1 if len(arg)>1 else 0]

    def parse(self):
        data=self.data
        self.keys('building.json',data,'frame levels plans facades materials notes counts delivery about facts guesses conflicts roof_areas escalators groups parts inputs','levels plans')
        for key in ('plans','frame','materials','facades'):
            if not isinstance(data.get(key,{}),dict):
                self.errors.append(key+' 请写为对象 {}')
                data[key]={}
        if not isinstance(data.get('levels',[]),list):
            self.errors.append('levels 请用数组 []')
            data['levels']=[]
        if not isinstance(self.notes,list) or not all(isinstance(v,str) for v in self.notes):
            self.errors.append('notes 请写字符串数组')
            self.notes=[]
        self.keys('frame',data.get('frame',{}),'up pick why scale anchors')
        self.keys('materials',data.get('materials',{}),'wall window door roof floor louver open shade')
        self.counts=syntax.normalize_counts(data.get('counts'),self.errors,self.review)
        import roofstep
        roofstep.fold(self)
        z=0
        tops={}
        for i,row in enumerate(data.get('levels') or []):
            if not self.keys(f'levels[{i}]',row,'id plan z h height parking part label','id plan'): continue
            try:
                if not ('h' in row or 'height' in row): raise InputError('请补 h 层高')
                h=num(row.get('h',row.get('height',0)))
                if h<=0: raise InputError('请填正层高 h')
                part=row.get('part','主体')
                if not isinstance(part,str) or not part.strip(): raise InputError('part 请填分部名')
                names=list(ids(row['id']))
                if 'z' not in row and part not in tops:
                    # 新分部没写标高，就和已有的同号层平齐。
                    z=next((l['z'] for l in self.levels if l['id']==names[0]),z)
                z=num(row.get('z',tops.get(part,z)))
                segment_top=num(z+h*len(names))
                step=round(h,3)
                for number,k in enumerate(names):
                    h=step if number<len(names)-1 else round(segment_top-z,3)
                    label=row.get('label')
                    if any(l['id']==k and l['part']!=part for l in self.levels):
                        # 裙楼、附楼各自从 G、F1 编号很自然，内部加分部名区分，图上仍显示原层号。
                        label,k=label or k,k+'_'+part
                    if any(l['id']==k for l in self.levels): self.errors.append(f'levels[{i}].id {k} 层号重复，请合并或按分部区分层号')
                    self.levels.append(dict(id=k,z=z,height=h,template=row['plan'],parking=row.get('parking'),part=part,index=i,label=label))
                    z=tops[part]=num(z+h)
            except Exception as e: self.errors.append(f'levels[{i}] '+syntax.readable(e,'请核层号、层高和层底数字'))
        if not self.levels: self.errors.append('levels 请写至少一层 id、h、plan')
        import shells,heights,vertical
        vertical.tuck(self)
        heights.regularize(self,self.facts)
        # 归整器可能重分配段内余量；展开结果最终仍以毫米逐层累加。
        for index,row in enumerate(data.get('levels') or []):
            segment=[l for l in self.levels if l['index']==index]
            if not segment:continue
            end=segment[-1]['z']+segment[-1]['height']
            bottom=num(row.get('z',segment[0]['z']))
            step=round(sum(l['height'] for l in segment)/len(segment),3)
            for number,l in enumerate(segment):
                l['z']=bottom
                l['height']=step if number<len(segment)-1 else round(end-bottom,3)
                bottom=num(bottom+l['height'])
        originals=data.get('plans',{})
        data['plans']=rescue.inherit(self,originals)
        borrowed={k for k,p in originals.items() if isinstance(p,dict) and not p.get('image')
                  and '$ref' not in p and data['plans'][k].get('image')}
        import records
        direct_images=self.direct_images={k:records.direct_image(originals,k) for k in originals}
        shells.assign(self)
        for k,p in (data.get('plans') or {}).items():
            if not self.keys('plans.'+k,p,'image outline setbacks core rooms doors windows skylights dashed up pick why anchors draft use drop join split bays'): continue
            c=basis=t=direction=None
            try:
                out=self.outline(p['outline'])
                if isinstance(p['outline'],str):
                    keep=shells.keep_small(p['outline'],[l for l in self.levels if l['template']==k])
                    out=shells.clean(out,keep_islands=keep)
                if k in self.auto_shells:
                    clean=shells.regularize(out,self.pack.get('version') in (6,7))
                    if sh.hausdorff_distance(out,clean)>1:self.review.append(k+' 截面已收去狭长尖角，请核轮廓')
                    out=clean
                if k in self.roof_limits:out=self.roof_limits[k]
                try:
                    c=self.drawing(p)
                    basis=paper.inherited(self,k,c)
                    # 借用底图坐标不代表本层有相同的隔墙；块号仍用继承的图号和方向。
                    if k.split('@')[0] in borrowed and not any(
                        isinstance(v,dict) and 'blocks' in v for field in ('rooms','core')
                        if isinstance(p.get(field),dict) for v in p[field].values()):c=None
                except Exception as exc:
                    self.review.append(f'plans.{k} 已略过无效配准 '+syntax.readable(exc,'请核图号、方向与控制点'))
                t=np.asarray(basis['to_world']) if basis and basis.get('local') else None
                # 无图的手写米数属于楼轴；借核心底图不改变本层坐标系。
                if k.split('@')[0] in borrowed or not p.get('image'):
                    direction=originals.get(k.split('@')[0],{}).get('up')
                    t=None
                    if direction is not None:
                        if basis:
                            own=self.drawing(dict(image=basis.get('drawing',basis['file']),up=direction))
                            t=np.asarray(own['to_world'])
                        else:
                            x,y,X,Y=out.bounds
                            turns={'N':[[1,0,0],[0,1,0],[0,0,1]],
                                   'E':[[0,1,x],[-1,0,Y],[0,0,1]],
                                   'S':[[-1,0,X],[0,-1,Y],[0,0,1]],
                                   'W':[[0,-1,X],[1,0,y],[0,0,1]]}
                            if str(direction).upper() not in turns:raise InputError('up 请填 N、E、S 或 W')
                            t=np.asarray(turns[str(direction).upper()])
                    if t is not None and records.better_on_axes(self,k,out,t):
                        self.review.append(f'{k} 的坐标是楼轴米数，不用再转，已忽略 up={direction}')
                        t=None
                direct_image=direct_images.get(k.split('@')[0])
                if not direct_image and direction is None:
                    t=records.coordinates(self,k,p,out,basis,originals.get(k.split('@')[0],{}))
                if c and isinstance(p.get('outline'),list):
                    import plan_landing
                    out=plan_landing.outline(out,t,self.pack.get('outlines',[]),
                        [l for l in self.levels if l['template']==k])
                cuts=p.get('setbacks',[])
                if cuts and isinstance(cuts[0],(int,float)):cuts=[cuts]
                for cut in cuts:
                    strip=poly(cut)
                    if t is not None:strip=paper.geometry(t,strip)
                    if not out.boundary.intersects(strip) or overlay.intersection(out,strip).area<.001:
                        raise InputError('setbacks 退进区要横跨外框边')
                    out=overlay.difference(out,strip)
                    if out.is_empty or out.geom_type not in ('Polygon','MultiPolygon'):
                        raise InputError('退进后没有有效的建筑外框')
                out=rescue.grid(out)
            except Exception as e:
                out=rescue.fallback_outline(self,k,p,e)
            plan=self.plans[k]=dict(out=out,c=c,basis=basis,transform=t,rooms={},core={},specs={},raw=p,direct_image=direct_images.get(k.split("@")[0]))
            for field in ('core','rooms'):
                try:
                    group=rescue.expand_group(self,k,field)
                    if field=='core' and isinstance(p.get(field),str): continue
                    import blocks
                    group=blocks.expand(plan,field,group,self.pack['drawings'])
                except Exception as e:
                    self.errors.append('plans.'+k+'.'+field+' '+syntax.readable(e,'请核房名、引用和排列'))
                    continue
                loose={}
                for name,v in group.items():
                    try:
                        if field=='rooms' and isinstance(v,dict) and 'levels' in v:
                            plan['specs'][name]=dict(v,through=True,part=next((l['part'] for l in self.levels if l['template']==k),'主体'))
                            v=[v['role'],v['box']]
                        if field=='core' and isinstance(v,dict):
                            if type(v.get('cars',1))!=int or v.get('cars',1)<1:
                                self.review.append(f'plans.{k}.core.{name}.cars：轿厢数不是正整数，按 1 台')
                                v=dict(v,cars=1)
                            plan['specs'][name]=v
                            v=[v['role'],v['box']]
                        if field=='rooms' and (isinstance(v,str) or isinstance(v,list) and len(v)==1):
                            role=v if isinstance(v,str) else v[0]
                            if role=='rest': role='unknown'
                            role_name(role)
                            loose[name]=canonical(role)
                            continue
                        role,*coords=v
                        role=canonical(role)
                        role_name(role)
                        raw=coords[0] if len(coords)==1 else coords
                        if raw=='rest' and field=='core': raise InputError('core 需要角点')
                        target='core' if role_name(role) in ('shaft','stairwell') and raw!='rest' else field
                        if plan['specs'].get(name,{}).get('through'):target='core'
                        if target=='core' and raw=='rest': raise InputError('请给井道或楼梯写角点')
                        if isinstance(raw,sh.Polygon) and target=='core' and field=='rooms':
                            plan['specs'][name]=plan['block_specs'][name]
                        q=None if raw=='rest' else poly(raw)
                        item_t=t
                        if field=='core' and isinstance(p.get('core'),dict):
                            owner=k;seen=set()
                            while owner not in seen:
                                seen.add(owner)
                                group=data['plans'][owner].get('core',{})
                                if isinstance(group,dict) and name in group:break
                                ref=group if isinstance(group,str) else group.get('$ref')
                                if not isinstance(ref,str) or ref not in data['plans']:break
                                owner=ref
                            if owner!=k:
                                src=self.plans.get(owner)
                                if src:item_t=src.get('transform')
                                else:
                                    source=self.drawing(data['plans'][owner])
                                    item_t=np.asarray(source['to_world']) if source and source.get('local') else None
                        if item_t is not None and q is not None and not isinstance(raw,sh.Polygon):
                            q=rescue.grid(paper.geometry(item_t,q))
                        plan[target][name]=(role,q)
                    except Exception as e: self.errors.append(f'plans.{k}.{field}.{name} 请写 [用途,角点] 或 [用途,"rest"]，'+syntax.readable(e,'请核用途和坐标'))
                if loose:
                    # A list of uses gives no evidence for extra partition lines.
                    rooms=plan['rooms']
                    if not any(q is None for _,q in rooms.values()):
                        name=min(loose,key=lambda n:(n in plan['core'],loose[n]=='unknown'))
                        dest=name if name not in plan['core'] else '余区'
                        while dest in rooms or dest in plan['core']: dest+='_'
                        rooms[dest]=(loose[name],None)
                        plan['implicit_rest']=True
                    self.review.append(f'{k} 未给位置，合并到余区 '+ '、'.join(n+'('+v+')' for n,v in loose.items()))
            if 'draft' in p:
                plan['pending_draft']=True
            elif {'use','join','split'} & p.keys() or ('drop' in p and not (
                    isinstance(p['drop'],list) and all(str(v).startswith('d') and str(v)[1:].isdigit() for v in p['drop']))):
                self.errors.append('plans.'+k+' 按块修改请先写 draft 单元用途')
            self.review.extend(f'{k} {msg}' for msg in plan.get('notices',[]))
            if plan.get('block_names') and k in self.auto_shells:
                plan['out']=blocks.clean_outline(plan['out'])
            plan['open']={n for n,(role,_) in plan['rooms'].items() if role in ('open','开敞') or
                         (n=='open' and role=='unknown' and isinstance(p.get('rooms'),dict))}
            if not plan['rooms']:
                plan['rooms']['open']=('unknown',None)
                plan['implicit_rest']=True
                if plan.get('pending_draft'):plan['draft_rest']=True
            if set(plan['rooms']) & set(plan['core']): self.errors.append('plans.'+k+'.rooms 核心与房间重名，请分开命名')
            if sum(p is None for _,p in plan['rooms'].values())>1: self.errors.append('plans.'+k+'.rooms 余区重复，请只写一个 rest，将自动分块')
        import plan_landing
        for k,plan in self.plans.items():plan_landing.apply_bays(self,k,plan)
        shells.filter_parts(self)
        rescue.distribute(self)
        self.align_levels()
        rescue.atria(self)
        for l in self.levels:
            if l['template'] not in data.get('plans',{}): self.errors.append(f"levels[{l['index']}].plan 找不到模板，请补 plans.{l['template']}")
        rescue.nest(self)
        available={d['id'] for d in self.pack['drawings']}
        if available and self.plans and not any(p['c'] for p in self.plans.values()):
            self.review.append('未引用备料平面，请核对 image 和朝向 '+', '.join(sorted(available)))
            if any(c.get('ambiguous') for d in self.pack['drawings'] for c in d['candidates']) and not data.get('frame',{}).get('why'):
                self.review.append('frame.why 图纸存在正反180°近似候选，请补 frame.why 说明方向或未使用原因')
        alignment=None
        if not self.settled:
            import core_match,copy
            from types import SimpleNamespace
            alignment=SimpleNamespace(plans=copy.deepcopy(self.plans),levels=self.levels,stats={},review=[])
            for k,p in alignment.plans.items():
                if p.get('pending_draft'):
                    if p.get('draft_rest'):p['rooms'].pop('open',None)
                    try:blocks.draft(p,self.pack['drawings'])
                    except (ValueError,TypeError,KeyError,sh.errors.GEOSException):pass
                    if p.get('block_names') and k in self.auto_shells:p['out']=blocks.clean_outline(p['out'])
            boxes={k:overlay.union_all([q for role,q in p['core'].values() if q is not None and core_use(role) in ('stairwell','lift')]).bounds for k,p in alignment.plans.items()}
            affines={k:np.array(p['c']['affine'],float)[:,2].copy() for k,p in alignment.plans.items() if p['c']}
            import reading_units
            core_match.align(reading_units.alignment_view(alignment))
            for k,p in self.plans.items():
                prior=alignment.plans[k]
                move=alignment.stats.get('aligned',{}).get(k)
                if move:
                    dx,dy,_=move
                    delta=np.array(prior['c']['affine'],float)[:,2]-affines[k]
                    if np.any(delta):dx,dy=delta
                    forward=core_match.warp(prior['out'],boxes[k],dx,dy)
                    inverse=[]
                    for d in (0,1):
                        lo,hi=prior['out'].bounds[d],prior['out'].bounds[d+2]
                        a,c=boxes[k][d],boxes[k][d+2]
                        knots=np.array(sorted({lo-1e4,a-1e4,lo,a,c,hi,c+1e4,hi+1e4}))
                        values=forward[d](knots)
                        inverse.append(lambda t,x=knots,y=values:np.interp(t,y,x))
                    p['registration']=dict(forward=forward,inverse=inverse)
                baseline={**prior['core'],**prior['rooms']}
                snap(baseline,prior['out'],prior['c']['walls'] if prior['c'] else [],[],{})
                p['unleaned_core']={n:baseline[n] for n in p['core'] if n in baseline}
                p['unleaned_all_core']={n:baseline[n] for n in prior['core']}
        for p in self.plans.values():
            p['prelean_core']=p['core'].copy()
            p['prelean_rooms']=p['rooms'].copy()
        visited=set()
        def lean_plan(k,trail=()):
            if k in visited:return
            if k in trail:raise InputError('core 引用循环')
            p=self.plans[k]
            together={**p['core'],**p['rooms']}
            fixed=set(p.get('block_names',{}).values())|p.get('draft_names',set())
            import reading_units
            fixed |= reading_units.fixed_rooms(k,p)
            if self.settled:
                allowed=self.changed.get(k,self.changed.get(k.split('@')[0],set()))
                fixed.update(n for n in together if self.settled['mode']=='edit' or n not in allowed)
            shared={}
            ref=p['raw'].get('core')
            if isinstance(ref,str) and ref in self.plans:
                lean_plan(ref,trail+(k,))
                src=self.plans[ref]
                before=src.get('shared_before',src['prelean_core'])
                after=src.get('shared_after',src['core'])
                p['shared_before'],p['shared_after']=before,after
                inherited={}
                for name,(_,q) in before.items():
                    dest=after[name][1]
                    at={(d,x[d]):y[d] for x,y in zip(q.exterior.coords,dest.exterior.coords)
                        for d in (0,1) if abs(x[d]-y[d])>1e-9}
                    if at:inherited[name]=at
                    for d,v,a,b in lines(q):
                        # Only a connected common wall follows the referenced core.
                        for n,(_,room) in together.items():
                            if room is None or n in fixed:continue
                            for axis,u,l,h in lines(room):
                                if axis==d and abs(u-v)<1e-6 and min(b,h)-max(a,l)>-.3:
                                    pts=list(q.exterior.coords)
                                    targets=list(dest.exterior.coords)
                                    t=next((y[d] for x,y in zip(pts,targets) if abs(x[d]-v)<1e-6),v)
                                    shared.setdefault(n,{})[d,v]=t
                    label='@core:'+name
                    together[label]=('unknown',q)
                    fixed.add(label)
                p['inherited_moves']=inherited
            moves={}
            if (p['c'] or {}).get('rails') and not (self.settled and self.settled['mode']=='edit'):
                args=(together,[*p['c']['rails'],*lines(p['out'])],fixed,marks(p,self.pack['drawings']))
                moves=lean(*args,minimum=4) if self.settled else lean(*args)
            for name,at in shared.items():moves.setdefault(name,{}).update(at)
            moves={n:{key:t for key,t in at.items() if abs(key[1]-t)>1e-9} for n,at in moves.items()}
            moves={n:at for n,at in moves.items() if at}
            p['lean_moves']=moves
            if moves:self.stats.setdefault('moves',{})[k]={n:[[d,v,t] for (d,v),t in at.items()] for n,at in moves.items()}
            for field in ('core','rooms'):
                for name,(role,q) in list(p[field].items()):
                    if q is None or name not in moves:continue
                    at=moves[name]
                    def ring(r):return [[at.get((d,v),v) for d,v in enumerate(pt)] for pt in r.coords]
                    p[field][name]=(role,rescue.grid(sh.Polygon(ring(q.exterior),[ring(r) for r in q.interiors])))
            p['postlean_core']=p['core'].copy()
            p['postlean_rooms']=p['rooms'].copy()
            visited.add(k)
        for k in self.plans:lean_plan(k)
        if not self.settled:
            import reading_units
            couple(reading_units.coupling_plans(self.plans),self.pack['drawings'])
            self.stats.pop('moves',None)
            for k,p in self.plans.items():
                if p['lean_moves']:self.stats.setdefault('moves',{})[k]={n:[[d,v,t] for (d,v),t in at.items()] for n,at in p['lean_moves'].items()}
        # Draft cells are cut around handwritten cores. Build them from the
        # leaned cores, just as they will be built from a settled declaration.
        import blocks
        for k,p in self.plans.items():
            if not p.pop('pending_draft',False):continue
            if p.pop('draft_rest',False):
                p['rooms'].pop('open',None)
                p.pop('implicit_rest',None)
            try:blocks.draft(p,self.pack['drawings'])
            except (ValueError,TypeError,KeyError,sh.errors.GEOSException) as e:
                self.errors.append('plans.'+k+'.draft '+syntax.readable(e,'请核用途、块号和切分坐标'))
            self.review.extend(f'{k} {msg}' for msg in p.get('notices',[]))
            if p.get('block_names') and k in self.auto_shells:p['out']=blocks.clean_outline(p['out'])
            if not p['rooms']:
                p['rooms']['open']=('unknown',None)
                p['implicit_rest']=True
        if alignment is not None:
            self.stats.update(alignment.stats)
            self.review.extend(alignment.review)
            # Replay the original registration after drafting, so a wall proposal
            # cannot change the building coordinate frame used for agreement.
            for k,p in self.plans.items():
                if not p.get('registration'):continue
                for field in ('core','rooms'):
                    for n,(role,q) in list(p[field].items()):
                        if q is None:continue
                        moved=sh.transform(q,lambda a:np.column_stack([registered(p,d,a[:,d]) for d in (0,1)]).round(6))
                        if not moved.is_valid:moved=max(sh.get_parts(sh.make_valid(moved)),key=lambda t:t.area)
                        if moved.geom_type=='Polygon' and moved.area>.3*q.area:
                            rounded=pieces(rescue.grid(moved))
                            if rounded:p[field][n]=(role,rounded[0])
                p['c']=alignment.plans[k]['c']
        import reading_units
        reading_units.prepare_rooms(self.plans)
        for k,p in self.plans.items():
            ref=p['raw'].get('core')
            if isinstance(ref,str) and ref not in self.plans:self.errors.append('plans.'+k+'.core 找不到 '+ref+'，请核引用模板名')
            try:
                p['original_core']=p['core'].copy()
                p['original_rooms']=p['rooms'].copy()
                together={**p['core'],**p['rooms']}
                if self.settled:
                    allowed=self.changed.get(k,self.changed.get(k.split('@')[0],set())) if self.settled['mode']=='check' else set()
                    active={n:row for n,row in together.items() if n in allowed}
                    p['snap_before']=active.copy()
                    p['locks']=snap(active,p['out'],p['c']['walls'] if p['c'] else [],self.stats['snap'],{})
                    p['snap_moves']={n:p['locks'] for n in active}
                    together.update(active)
                    p['locked_names']=set(together)-set(active)
                else:p['locks']=snap(together,p['out'],p['c']['walls'] if p['c'] else [],self.stats['snap'],p.get('tie_locks',{}))
                for name in p['core']:p['core'][name]=together[name]
                for name in p['rooms']:p['rooms'][name]=together[name]
            except ValueError as e:self.errors.append('plans.'+k+' '+syntax.readable(e,'请核吸附边'))
        self.register_cores()
        rescue.separate(self)
        from facade import parse_rows
        parse_rows(self)

    def align_levels(self):
        # 保留声明顺序和已交付的分部、楼层 ID。只有邻接判断按标高排。
        previous={}
        below=[]
        corrections={}
        notices=defaultdict(list)
        for b in sorted(self.levels,key=lambda l:l['z']):
            part=b['part']
            a=previous.get(part)
            # 跨分部只接平面确有重合的近邻。避难层可以隔开上下两段同一分部。
            if b['template'] in self.plans:
                out=self.plans[b['template']]['out']
                candidates=[]
                for other in below:
                    if other['template'] not in self.plans or other['part']==part: continue
                    offset=abs(num(b['z']-other['z']-other['height']))
                    if offset>.2 or a and other['z']<=a['z']: continue
                    overlap=overlay.intersection(out,self.plans[other['template']]['out']).area
                    if overlap>1e-7: candidates.append((offset,-overlap,other))
                if candidates: a=min(candidates,key=lambda t:t[:2])[2]
            previous[part]=b
            below.append(b)
            if not a: continue
            top=num(a['z']+a['height'])
            gap=num(b['z']-top)
            if not gap: continue
            field=f"levels[{b['index']}].z"
            desc=f"{a['part']} {a['id']} 与 {part} {b['id']} "+('有间隙' if gap>0 else '重叠')+f'{abs(gap):.6f}'.rstrip('0').rstrip('.')+'m'
            if abs(gap)<=.2 and abs(gap)<min(a['height'],b['height'])/2:
                b['z']=top
                source=corrections.get(a['id'])
                if not source or source[1]!=gap:
                    source=field,gap,desc,top
                corrections[b['id']]=source
                notices[source].append(b['id'])
            elif a['part']==part and -.45*a['height']<=gap<=max(2,.6*a['height']) and a['height']+gap>=2:
                # 写明的层底优先，空出来或压住的一截由下面那层的层高让。
                old=a['height']
                a['height']=num(b['z']-a['z'])
                self.review.append(f"{a['id']} 层高由 {old:g} 改为 {a['height']:g}，接到 {b['id']} 的 z {b['z']:g}，请核")
            elif a['part']==part:
                self.errors.append(f'{field}：{desc}。改法：把 {b["id"]} 的 z 改为 {top}，或核对 {a["id"]} 的层高 h')

        for (field,_,desc,top),floors in notices.items():
            follow='，同步调整 '+check.ranges(floors[1:]) if len(floors)>1 else ''
            self.review.append(f'{field}：{desc}，已接到 {top}m{follow}')

    def register_cores(self):
        groups={}
        self.car_names=defaultdict(set)
        # 层数多、有图的平面先立井位，其他平面往它上面归。
        import reading_units
        floors=reading_units.support_counts(self)
        for k,p in sorted(self.plans.items(),key=lambda r:(not r[1]['c'],-floors[r[0]])):
            taken=defaultdict(float)
            for n,(role,q) in p['core'].items():
                use=core_use(role)
                spec=p['specs'].get(n,{})
                scope=None
                if spec.get('levels','*')!='*' or 'part' in spec:
                    scope=rescue.core_scope(self,k,n,spec)
                matches=[]
                if use in ('lift','stairwell'):
                    # 本层画成一大口，别层分成几口的，几口都到本层。
                    inside=[name for name,(r,v,_) in self.cores.items() if core_use(r)==use and k not in self.core_plans[name]
                            and v.area<.75*q.area and overlay.intersection(q,v).area>=.7*v.area]
                    if len(inside)>1 and overlay.intersection(q,overlay.union_all([self.cores[name][1] for name in inside])).area>=.55*q.area:
                        for name in inside:
                            groups[name].append((k,n,scope))
                            self.core_plans[name].add(k)
                            self.aliases[k,name]=n
                        self.review.append(f"plans.{k}.core.{n} 在别层分为 {'、'.join(inside)}，按几口井贯通")
                        continue
                for name,(r,v,origin) in self.cores.items():
                    if core_use(r)!=use or (use not in ('shaft','lift','stairwell','atrium') and n!=name): continue
                    raw=self.plans[origin]['original_core'][self.aliases[origin,name]][1]
                    overlap=max(overlay.intersection(q,v).area/max(q.area,v.area),float(p['original_core'][n][1].equals(raw)))
                    # 井梯对齐后仍差一点是画法粗细，同位置不会并排有两口。
                    # 两口电梯不会只重叠一半。同位置画法有粗细，仍是一口。
                    if overlap>=(.3 if use in ('lift','stairwell') and taken[name]<overlap else .65): matches.append((overlap,name))
                if matches:
                    overlap,name=max(matches)
                    taken[name]=max(taken[name],overlap)
                    old=self.cores[name]
                    if name!=n or not self.plans[old[2]]['original_core'][self.aliases[old[2],name]][1].equals(p['original_core'][n][1]):
                        self.review.append(f'plans.{k}.core.{n}：与 {old[2]}.{name} 同轴，已合并，优先采用有图边界')
                    if p['c'] and not self.plans[old[2]]['c']: self.cores[name]=(role,q,k)
                else:
                    name=n
                    while name in self.cores: name+='_'+k
                    self.cores[name]=(role,q,k)
                    groups[name]=[]
                groups[name].append((k,n,scope))
                self.core_plans[name].add(k)
                self.aliases[k,name]=n
                if use=='lift':
                    self.car_names[name].add(n)
                    self.cars[name]=max(self.cars.get(name,1),spec.get('cars',1))
                    if 'cars' in spec:self.stated_cars.add(name)
        import crumbs
        crumbs.weld(self.cores,core_use)
        for name,items in groups.items():
            scopes=[s for k,n,s in items if s is not None]
            if scopes:
                unbounded={k for k,n,s in items if s is None}
                self.scope[name]=set.union(*scopes) | {l['id'] for l in self.levels if l['template'] in unbounded}
        self.stats['cars']=self.cars
        self.limits=self.scope.copy()

    def lift_size(self,name):
        x,y=sh.get_coordinates(self.cores[name][1].minimum_rotated_rectangle)[:4].T
        a,b=sorted(float(np.hypot(x[i+1]-x[i],y[i+1]-y[i])) for i in (0,1))
        return a,b,max(1,round(b/2.6)) if a<=3.4 else max(1,round(a/2.8)*round(b/2.6))

    def estimate_cars(self):
        """材料写明总部数，而井块没写 cars 时，按井的大小估；合计正好对上才采用。"""
        for row in self.facts or []:
            check=row.get('check') if isinstance(row,dict) else None
            if not isinstance(check,dict) or type(check.get('lifts'))!=int or 'levels' in check:continue
            part=check.get('part')
            names=[n for n in self.car_names if n in self.cores and (part is None or part in
                   {l['part'] for l in self.levels if l['template'] in self.core_plans[n]})]
            if not names or sum(self.cars.get(n,1) for n in names)==check['lifts']:continue
            guess={n:self.cars[n] if n in self.stated_cars else self.lift_size(n)[2] for n in names}
            if sum(guess.values())!=check['lifts']:continue
            self.cars.update(guess)
            self.review.append('电梯井按大小估部数，'+'、'.join(f'{n} {v}' for n,v in guess.items())+f"，合计 {check['lifts']} 与材料一致，请核图")
            return

    def layout(self):
        # 账本在解析后才挂入。先按原名取数，再按归并后实际井名交给核数。
        delivery=self.data.get('delivery',{})
        if isinstance(delivery,dict) and isinstance(delivery.get('cars'),dict):
            cars=delivery['cars']
            for name,aliases in self.car_names.items():
                values=[cars.get(n) for n in aliases]
                self.cars[name]=max([self.cars[name]]+[v for v in values if type(v)==int and v>0])
            self.estimate_cars()
            cars.update(self.cars)
        active=defaultdict(dict)
        ordered=sorted(self.levels,key=lambda l:l['z'])
        ranges=defaultdict(list)
        for name,(role,q,origin) in self.cores.items():
            scope=self.limits.get(name)
            use=core_use(role)
            local_names={self.aliases[k,name] for k in self.core_plans[name]}
            # 已画出同用途但位置不同的模板截断外推；限层声明仍可补其他井。
            seeds=[]
            allowed=[]
            for l in ordered:
                k=l['template']
                p=self.plans[k]
                local=k in self.core_plans[name]
                if scope is not None and l['id'] not in scope: continue
                ref=p['raw'].get('core')
                if isinstance(ref,dict) and '$ref' in ref and ref['$ref'] in self.plans and not local:
                    if local_names.intersection(syntax.expand(self.data['plans'],ref['$ref'],'core')): continue
                if not local and (local_names.intersection(p['core']) or
                        scope is None and any(core_use(v[0])==use for v in p['core'].values())):
                    ranges[name,'不同位置，分段贯通'].append(l['id'])
                    continue
                source=self.plans[origin]
                original=source.get('unleaned_core',{}).get(self.aliases[origin,name])
                if not self.settled and not local and isinstance(ref,str) and ref not in self.core_plans[name] and original and origin not in self.stats.get('aligned',{}):
                    old=original[1]
                    if p['out'].covers(q) and not p['out'].covers(old):
                        # Narrowing a neighbouring core must not introduce an
                        # extra well into a plan referencing a different core.
                        above=any(t['template'] in self.core_plans[name] and t['z']<l['z'] for t in ordered)
                        cuts=pieces(overlay.intersection(old,p['out']))
                        if scope is None and (not cuts or cuts[0].area<.5*old.area or above):continue
                part=q
                through=self.plans[origin]['specs'].get(self.aliases[origin,name],{}).get('through')
                if not p['out'].covers(q) and not (through and not local):
                    cuts=pieces(overlay.intersection(q,p['out']))
                    above=any(t['template'] in self.core_plans[name] and t['z']<l['z'] for t in ordered)
                    if not cuts or (not local and scope is None and (cuts[0].area<q.area*.5 or above)):
                        if local or scope is not None: ranges[name,'超出外框，已停止贯通'].append(l['id'])
                        continue
                    part=cuts[0]
                    ranges[name,'按外框收边'].append(l['id'])
                allowed.append((l,part))
                if local or scope is not None or (isinstance(ref,str) and ref in self.core_plans[name]):
                    seeds.append(l)
            # 仅沿有实际上下接触的层延伸。同标高的并排塔楼互不截断。
            reached={l['id'] for l in seeds}
            if scope is None:
                joins=defaultdict(list)
                for l,part in allowed:
                    for z in (l['z'],num(l['z']+l['height'])): joins[z].append((l,part))
                todo=list(seeds)
                while todo:
                    l=todo.pop()
                    for z in (l['z'],num(l['z']+l['height'])):
                        for other,part in joins[z]:
                            if other['id'] in reached or other['z']==l['z']: continue
                            reached.add(other['id'])
                            todo.append(other)
            for l,part in allowed:
                if l['id'] in reached: active[l['id']][name]=(role,part)
        self.bridge_cores(active,ordered)
        import shells
        for l in list(self.levels):
            # 屋面写了空房间就是没有房间。有楼梯头、机房井才留这些井，其余露天。
            p=self.plans.get(l['template'],{})
            if len(self.levels)>1 and shells.is_roof(l) and p.get('implicit_rest') and p['raw'].get('rooms') in ({},[]) and (l['height']<1.8 or not active.get(l['id'])):
                self.__dict__.setdefault('roof_markers',[]).append(dict(l))
                self.levels.remove(l)
                ordered.remove(l)
                active.pop(l['id'],None)
                self.review.append(f"{l['id']} 写明没有房间，屋面不另建层")
        for (name,msg),floors in ranges.items():
            floors=[i for i in floors if name not in active[i]]
            if not floors:continue
            k=self.cores[name][2]
            line=f'plans.{k}.core.{self.aliases[k,name]}：{check.ranges(floors)} {msg}'
            self.stats['stops'].append(line)
            self.review.append(line)
        cache={}
        through={name for name,(_,_,origin) in self.cores.items()
                 if core_use(self.cores[name][0])=='atrium' or self.plans[origin]['specs'].get(self.aliases[origin,name],{}).get('through')}
        upper={}
        prior={}
        for l in ordered:
            part=l['part']
            z,prev=prior.get(part,(l['z'],set()))
            here=through.intersection(active[l['id']])
            upper[l['id']]=frozenset(prev&here if abs(z-l['z'])<.001 else ())
            prior[part]=(l['z']+l['height'],here)
        for l in self.levels:
            names=active[l['id']]
            high=upper[l['id']]
            key=l['template'],tuple(names.items()),high
            if key not in cache:
                cache[key]=self.partition(l['template'],names)
                for cell in cache[key]['cells'].values():
                    if cell['base'] in high:cell['above']=True
            l['layout']=cache[key]
            l['owners']={s['id']:bid for bid,block in self.blocks(l) for s in block['spaces']}
        import vertical
        parts=defaultdict(list)
        for l in ordered:parts[l['part']].append(l)
        for group in parts.values():
            vertical.extend(self,group)
            vertical.atria(self,group)
        # 复核器据此区分新井段起点和漏掉的下层。
        for name in self.cores:
            self.scope[name]={l['id'] for l in ordered if name in active[l['id']]}

    def bridge_cores(self,active,ordered):
        # 只填同一分部、层底层顶相接、上下都实际出现同一井梯的空档。
        spans=defaultdict(list)
        for level in ordered:spans[level['part']].append(level)
        for levels in spans.values():
            last={}
            for j,level in enumerate(levels):
                if j and abs(levels[j-1]['z']+levels[j-1]['height']-level['z'])>.001:last.clear()
                for name,(role,q) in active[level['id']].items():
                    if core_use(role) not in ('stairwell','lift','shaft'):continue
                    start=last.get(name,j)
                    last[name]=j
                    if j<=start+1:continue
                    lower=active[levels[start]['id']][name][1]
                    overlap=pieces(overlay.intersection(q,lower))
                    if not overlap:continue
                    for mid in levels[start+1:j]:
                        key=mid['id']
                        if key not in self.limits.get(name,{key}) or name in active[key]:continue
                        active[key][name]=(role,overlap[0])
                        self.review.append(f"{key} 按上下层补贯通 {name}")
                        self.stats.setdefault('bridged',[]).append([key,name])

    def aligned_rooms(self,k,names):
        p=self.plans[k]
        if self.settled:return p['rooms']
        if not names: return p['rooms']
        rooms=p['original_rooms'].copy()
        # 只传播本层实际贯通、与房间确实共边的原始坐标，避免别层同值误吸附。
        walls=defaultdict(list)
        for _,q in rooms.values():
            if q is not None:
                for d,v,a,b in lines(q): walls[d,v].append((a,b))
        locks={}
        for name in names:
            src=self.plans[self.cores[name][2]]
            if p['c'] and k not in self.core_plans[name]: continue
            # 同轴但局部坐标有偏移时，同步移动当地原本与井道共边的墙线。
            local=self.aliases.get((k,name))
            if local and k!=self.cores[name][2]:
                for d,v,a,b in lines(p['original_core'][local][1]):
                    if not any(min(b,h)>max(a,l) for l,h in walls[d,v]): continue
                    choices=[(abs(u-v),u) for axis,u,l,h in lines(names[name][1])
                             if axis==d and abs(u-v)<=.5 and min(b,h)>max(a,l)]
                    if choices: locks.setdefault((d,v),min(choices)[1])
            for d,v,a,b in lines(src['original_core'][self.aliases[self.cores[name][2],name]][1]):
                target=src.get('locks',{}).get((d,v),v)
                if not any(min(b,h)>max(a,l) for l,h in walls[d,v]): continue
                if target==p.get('locks',{}).get((d,v),v): continue
                if locks.setdefault((d,v),target)!=target:
                    self.review.append(f'{k} 核心共墙在 {v:g}m 有多个吸附目标，请核 {name}')
        if not locks: return p['rooms']
        try:
            snap(rooms,p['out'],[],[],{**p.get('locks',{}),**locks})
            self.stats.setdefault('core_alignment',{})[k]=[[d,v,t] for (d,v),t in locks.items()]
            return rooms
        except InputError as e:
            self.review.append('plans.'+k+'.core：共墙未吸附，保留原边 '+str(e))
            return p['rooms']

    def partition(self,k,names):
        plan=self.plans[k]
        out=plan['out']
        extra=[q for _,q in names.values() if not out.covers(q) and overlay.difference(q,out).area>1e-6]
        if extra:
            # 过渡层截面可能只含局部实体，外形仅补井梯本身。
            out=rescue.grid(overlay.union_all([out,*extra]))
            plan=dict(plan,out=out)
        cells={}
        removed=set()
        rest=None
        used=sh.Polygon()
        def add(name,role,p,remaining=False):
            for i,q in enumerate(pieces(p)):
                # GEOS 差集偶尔留下沿共墙折返的零宽刺，先移去折返端点。
                def clean(ring):
                    pts=list(ring.coords)[:-1]
                    for j in reversed(range(len(pts))):
                        a,b,c=pts[j-1],pts[j],pts[(j+1)%len(pts)]
                        if sh.Point(c).distance(sh.LineString([a,b]))<1e-9 or sh.Point(a).distance(sh.LineString([b,c]))<1e-9:
                            pts.pop(j)
                    return pts
                rings=[clean(ring) for ring in (q.exterior,*q.interiors)]
                if all(len(r)>=3 for r in rings):
                    reduced=sh.Polygon(rings[0],rings[1:])
                    if reduced.is_valid and abs(reduced.area-q.area)<1e-8:q=reduced
                sid=name if not i else f'{name}_{i+1}'
                while sid in cells: sid+='_'
                cells[sid]=dict(role=role,p=q.simplify(0),rest=remaining,base=name,core=name in names)
        for_core={name:self.aliases.get((k,name),name) for name in names}
        rooms=rescue.snap_edges(self.aligned_rooms(k,names),out)
        if self.pack.get('version') in (6,7):
            import blocks as measured
            rooms=measured.align(rooms,names,out)
        auto=set(plan.get('block_names',{}).values()) | plan.get('draft_names',set())
        import plan_landing
        plan_landing.clipping(self,k,rooms,out)
        priority=sorted(((q.area,n,q) for n,(_,q) in rooms.items() if q is not None),key=lambda v:v[0])
        # 先扣更小的房间，成品空间编号仍按原声明顺序发放。
        smaller={}
        index=sh.STRtree([q for _,_,q in priority])
        for area,n,q in priority:
            hits=[]
            for j in sorted(index.query(q)):
                a,other,v=priority[j]
                if other in auto and n not in auto:continue
                if a<area or n in auto and other not in auto:
                    try:
                        if overlay.intersection(v,q).area>1e-7:hits.append(v)
                    except sh.errors.GEOSException:
                        self.review.append(f'plans.{k}.rooms.{n} 与 {other} 边界复杂，按声明顺序裁剪')
            if hits: smaller[n]=hits
        # A broad service block on a schematic level can contain the detailed
        # stair/lift/toilet group propagated from the drawing. Keep the latter.
        blocks={}
        for name,(role,q) in names.items():
            if role_name(role)!='electrical/mechanical': continue
            detailed=[v for n,(_,v) in names.items() if self.cores[n][2]!=self.cores[name][2]
                      and v.area<q.area and q.covers(v)]
            if len(detailed)>=2:
                try:blocks[name]=overlay.difference(q,overlay.union_all(detailed))
                except sh.errors.GEOSException:
                    self.review.append(f'plans.{k}.core.{name} 设备区边界复杂，请拆分后再细分')
                    continue
                self.review.append(f'{k}.{name} 按其他层的核心筒细分，设备区只取剩余部分')
        for name,(role,q) in [*names.items(),*sorted(rooms.items(),key=lambda item:item[0] in auto)]:
            if name in blocks:
                q=blocks[name]
                if q.is_empty: continue
            if q is None:
                rest=name,role
                continue
            if name in cells:
                # 每张图的块号各自从 1 排起，跨层贯通的井也叫 B14 时，本层的 B14 换个名，不丢房。
                fresh=next(t for i in range(2,999) for t in [f'{name}_{i}'] if t not in cells and t not in names and t not in rooms)
                if name in plan.get('guess_names',()):plan['guess_names'].add(fresh)
                if name in auto:auto=set(auto)|{fresh}
                if name in smaller:smaller[fresh]=smaller[name]
                name=fresh
            area=q.area
            path=f"plans.{k}."+('core.' if name in names else 'rooms.')+for_core.get(name,name)
            try:
                if name in smaller:q=overlay.difference(q,overlay.union_all(smaller[name]))
                part=overlay.surfaces(overlay.intersection(q,out))
                part=overlay.surfaces(overlay.difference(part,used))
                if part.area>1e-7:combined=overlay.union(used,part)
            except sh.errors.GEOSException:
                removed.add(for_core.get(name,name))
                self.review.append(path+' 边界无法裁剪，已跳过，请简化角点或拆成几间')
                continue
            if part.area<=1e-7:
                removed.add(for_core.get(name,name))
                if name in names:self.review.append(path+'：无剩余面积，已去掉，请核位置')
                continue
            if part.area<=.7*area+1e-7:
                self.review.append(f'{path}：按外框和优先空间已扣 {area-part.area:.2f}㎡（{1-part.area/area:.0%}），请核边界')
            add(name,role,part)
            used=combined
        remainder=overlay.difference(out,used)
        import strips
        revised={n:dict(c) for n,c in cells.items()}
        try:
            large=strips.absorb(self,k,revised,out,remainder,rest)
            cells=revised
        except sh.errors.GEOSException:
            large=pieces(remainder)
            self.review.append(f'plans.{k} 余区边界复杂，暂保留窄缝，请核单元外墙')
        if large and rest and cells:
            try:large=strips.unhall(self,k,plan,cells,large,rest,out)
            except sh.errors.GEOSException:pass
        if large and not rest and cells:
            large=strips.settle(cells,large)
        if large and not rest and cells:
            import vertical
            # 夹层图上没画房间的地方不是楼板，留给下层做通高。
            import shells
            bare=plan.get('implicit_rest') and plan['raw'].get('rooms') in ({},[])
            if all(vertical.MEZZ.match(l['id']) or bare and shells.is_roof(l) for l in self.levels if l['template']==k):
                out=overlay.surfaces(overlay.difference(out,overlay.union_all(large),grid_size=.001))
                large=[]
        for n,c in cells.items():
            if c['role']=='service.general' and c['p'].area>80:
                self.review.append(f"{k} 的“{n}”写成了茶水休息，有 {c['p'].area:.0f}㎡，请核用途；后勤、仓库、机房用各自的代号")
        if large and not rest:
            rest=('unassigned','unknown')
            self.review.append(f'{k} 未划分 {sum(g.area for g in large):.1f}㎡，暂列 unknown，请核用途')
        if large and rest:
            import records
            large=records.merge_rest(self,k,plan,cells,large,rest,out)
        if large and rest: add(*rest,overlay.union_all(large),True)
        if rest and not large and not plan.get('implicit_rest'):
            removed.add(rest[0])
            # rescue.soft 汇总同一模板各层的空余区。
        locked=well_nodes(self.cores) if not self.settled and self.stats.get('moves') else None
        out=rescue.partition(self,k,cells,out,locked)
        strips.tidy(self,k,cells)
        import shells
        try:strips.infer(plan,cells,out,all(shells.is_roof(l) for l in self.levels if l['template']==k))
        except sh.errors.GEOSException:pass
        import core_enclosure
        core_enclosure.apply(self,k,dict(plan,out=out),cells)
        import records
        records.merge_cells(self,k,plan,cells,out)
        import crumbs
        for s,n in crumbs.sweep(cells):self.stats.setdefault('strips',[]).append([k,n,s])
        return self.layout_cells(k,dict(plan,out=out),cells,removed)

    def layout_cells(self,k,plan,cells,removed):
        out=plan['out']
        spaces=[]
        for sid,r in cells.items():
            src=self.plans[self.cores[r['base']][2]] if r['core'] else plan
            raw=src['raw']
            origin=self.cores[r['base']][2] if r['core'] else k
            import records
            source_image=records.image(src)
            ref='drawing: '+source_image if source_image else 'inference: '+origin+' '+r['role']
            if r['core']:
                r['local']=self.aliases.get((k,r['base']),r['base'])
                if r['base'] in self.cars: r['cars']=self.cars[r['base']]
            if r['core']: ref+=' / '+r['role']+' '+sid
            reason='按图面位置推定用途' if source_image else '按楼层用途和空间关系推定'
            if r['core']:
                scope=self.limits.get(r['base'])
                reason+='，限定于 '+check.ranges(l['id'] for l in self.levels if l['id'] in scope) if scope else '，同轴延伸至可容纳层'
            if r['rest']: reason+='，外框扣除已划空间'
            if r.get('guess'):reason='图上无字，按位置推断'
            if r['base'] in plan.get('bay_rooms',{}):
                ref='inference: covered bay'
                reason='网格上盖和三面围合的深凹位，推断装卸间'
                r['guess']=True
            ev=evidence(ref,reason,'中' if source_image and not r.get('guess') else '低')
            role=role_name(r['role'])
            if r.get('over'):
                role='unknown'
                ev=evidence('inference: '+r['over'],'夹层以上延续下层房间','中')
            spaces.append(dict(id=sid,role=role,**shape(r['p']),**ev,
                role_evidence=dict(role=role,basis='unknown' if role=='unknown' else 'inferred',**ev)))
        # The SDK accepts a single polygon per instance. Keep one layout until export.
        blocks=[]
        for block in sh.get_parts(out):
            outer=shape(block)
            members=spaces if out.geom_type=='Polygon' else [
                s for s in spaces if block.covers(cells[s['id']]['p'].representative_point())]
            blocks.append(dict(footprint=dict(vertices=outer['polygon'],holes=outer['holes']),spaces=members))
        return dict(cells=cells,plan=plan,removed=removed,blocks=blocks,template=dict(spaces=spaces))

    @staticmethod
    def blocks(level):
        for i,block in enumerate(level['layout']['blocks'],1):
            yield (level['id'] if i==1 else f"{level['id']}~{i}"),block

    def declaration(self):
        plan=dict(schema_version='source_polygon_v1',templates={},instances=[],assumptions=self.review.copy(),
                  unresolved=self.notes,continuous_spaces=[])
        why=self.data.get('frame',{}).get('why')
        if why: plan['assumptions'].append('平面方向 '+why)
        if self.data.get('counts'): plan['assumptions'].append('声明数量 '+str(self.data['counts']))
        if self.pack['mesh_frame']: plan['mesh_frame']=self.pack['mesh_frame']
        for l in self.levels:
            k=l['id']
            p=l['layout']
            ref=p['plan']['raw']['outline']
            if l.get('parking') is not None: plan['assumptions'].append(k+' 车位 '+str(l['parking']))
            for bid,block in self.blocks(l):
                plan['templates'][bid]=dict(block,doors=[o for o in l['opens'] if l['owners'][o['space']]==bid and not o.get('_deferred')])
                plan['instances'].append(dict(id=bid,template=bid,z=l['z'],height=l['height'],
                    source_refs=['mesh: '+ref+' 截面，外框置信度高' if isinstance(ref,str) else 'inference: 手绘轮廓，置信度中']))
        ordered=sorted(self.levels,key=lambda l:l['z'])
        self.spanning={}
        for name in self.cores:
            runs=[]
            top=None
            prev=None
            for l in ordered:
                cell=l['layout']['cells'].get(name)
                if not cell or not cell['core']: continue
                cur=(cell['role'],cell['p'])
                if not prev or top!=l['z'] or not same_core(cur,prev): runs.append([])
                runs[-1].append(l['owners'][name])
                top=num(l['z']+l['height'])
                prev=cur
            for i,members in enumerate(runs):
                if len(members)>1:
                    plan['continuous_spaces'].append(dict(id='Stack_'+name+('_'+str(i) if i else ''),space=name,instance_ids=members,
                        **evidence('inference: '+name,'同轴等截面空间贯通','中')))
                    self.spanning.update({v+':'+name:plan['continuous_spaces'][-1]['id']+':'+name for v in members})
        return plan

    def proposal(self):
        from kernel import expand
        return expand(self.declaration())
