"""区分本层用图与借核心；无图分区的保守兼容和屋面唯一用途。"""
from collections import defaultdict
import shapely as sh
import overlay


def direct_image(plans,key,trail=()):
    """只沿整模板或房间引用找图，核心引用不提供本层分区依据。"""
    if key in trail:return None
    p=plans.get(key,{})
    if not isinstance(p,dict):return None
    if 'image' in p:return p['image'] or None
    ref=p.get('$ref')
    if isinstance(ref,str):return direct_image(plans,ref,trail+(key,))
    ref=p.get('rooms')
    ref=ref.get('$ref') if isinstance(ref,dict) else None
    return direct_image(plans,ref,trail+(key,)) if isinstance(ref,str) else None


def image(plan):
    return plan.get('direct_image',plan.get('raw',{}).get('image'))


def space_evidence(b,cell,floors,sid,ev):
    from check import ranges
    levels=[b.levels[int(fid[1:])-1] for fid in floors]
    source=b.cores.get(cell.get('base'),(None,None,None))[2] if cell.get('core') else None
    source_image=image(b.plans[source]) if source in b.plans else None
    direct=[image(b.plans[l['template']]) for l in levels]
    observations=list(dict.fromkeys(key for key in direct if b.drawings.get(key)))
    refs=[b.drawings[key] for key in observations]
    borrowed=[]
    if cell.get('core') and source_image and b.drawings.get(source_image):
        borrowed=[l for l in levels if image(b.plans[l['template']])!=source_image]
        refs=[b.drawings[source_image]]
        measured=any(image(b.plans[l['template']])==source_image for l in levels)
        basis='observed' if measured else 'derived'
        origins=[l for l in b.levels if image(b.plans[l['template']])==source_image]
        names=lambda ls:ranges(l.get('label') or l['id'] for l in ls) or source
        note=f'由 {names(origins)} 的平面向 {names(levels)} 上下贯通'
        ev.record(sid,'geometry',basis=basis,refs=refs,note='按平面图量取井梯；'+note if measured else note,
                  **({'support':'measured'} if measured else {}))
        ev.record(sid,'function',basis=basis,refs=refs,note='按平面图井梯用途；'+note)
        if borrowed:
            text=f'电梯、楼梯、管井只画在 {names(origins)} 的图上，{names(borrowed)} 按同一位置上下贯通'
            row=next((r for r in ev.E['assumptions'] if r.get('text')==text),None)
            if row:row['targets'].append(sid)
            else:ev.summary('assumptions',text=text,refs=refs,targets=[sid])
    elif refs:
        ev.record(sid,'geometry',basis='observed',support='measured',refs=refs,note='按本层平面图量取分区')
        ev.record(sid,'function',**(dict(note='图上无字，按位置推断用途') if cell.get('guess') else
                  dict(basis='observed',refs=refs,note='按本层平面图用途')))
    else:
        ev.record(sid,'geometry',note='按无图平面的声明分区和空间关系推断')
        ev.record(sid,'function',note='按声明用途和空间关系推断')


def opening_evidence(b,old,o,regions):
    """绘图坐标不等于图上门洞，虚边界门及自动补门只作推断。"""
    notes='；'.join(old.get('assumptions',[]))
    symbolic=any(regions[r][0].get('open') for r in o['regions'])
    origin=next(iter(old.get('source_refs',[])),'')
    key=origin.removeprefix('drawing: ').split(' / ')[0]
    drawing=b.drawings.get(key) if origin.startswith('drawing: ') else None
    if not drawing:return None
    if o['kind']=='door':
        if symbolic or any(s in notes for s in ('示意','推断','中点','未标入口')):
            return dict(note='示意门或按相邻空间补门，门位推断')
        floor=next((l for l in b.levels if old['id'].startswith(l['id']+':')),None)
        direct=image(b.plans[floor['template']]) if floor else None
        measured=any(s in notes for s in ('平面门弧和门扇','门洞或缺口'))
        if not direct and not measured:return dict(note='无图平面按声明坐标推定门位')
        if not direct:
            return dict(basis='derived',refs=[drawing],note='借用核心平面的门洞位置，按贯通关系推定本层门')
    return dict(basis='observed',support='measured',refs=[drawing],note='按本层平面图量取洞口')


def better_on_axes(b,k,out,t):
    """没有图的平面多写了 up：照楼轴读几乎都在外框里、转过去反而出界的，按楼轴读。"""
    import paper,syntax
    from declare import poly
    try:group=syntax.expand(b.data['plans'],k,'rooms')
    except (KeyError,TypeError,ValueError):return False
    total=axis=turned=0
    for v in group.values():
        try:
            box=v['box'] if isinstance(v,dict) else v[1] if len(v)==2 else v[1:]
            if isinstance(box,str):continue
            q=poly(box);m=paper.geometry(t,q)
        except (KeyError,TypeError,ValueError,IndexError):continue
        total+=q.area;axis+=q.difference(out).area;turned+=m.difference(out).area
    return total>0 and axis<.08*total and turned>axis+.08*total


def coordinates(b,k,p,out,basis,original):
    """仅在整体楼轴越界、图纸坐标几乎全在外框内时兼容旧稿。"""
    import numpy as np
    import paper,syntax
    from declare import poly,canonical
    ref=original.get('core')
    if isinstance(ref,dict):ref=ref.get('$ref')
    if original.get('up') is not None or not isinstance(ref,str) or not basis:return None
    if not getattr(b,'direct_images',{}).get(ref,direct_image(b.data['plans'],ref)):return None
    transform=np.asarray(basis['to_world']) if basis.get('local') else None
    if transform is None:return None
    rooms=[]
    try:group=syntax.expand(b.data['plans'],k,'rooms')
    except (KeyError,TypeError,ValueError):return None
    for name,v in group.items():
        try:
            if isinstance(v,dict):role,box=v['role'],v['box']
            else:
                role,*coords=v
                box=coords[0] if len(coords)==1 else coords
            if isinstance(box,str) or isinstance(box,sh.Polygon):continue
            q=poly(box);m=paper.geometry(transform,q)
            rooms.append((name,canonical(role),q,m))
        except (KeyError,TypeError,ValueError):continue
    if not rooms:return None
    ratios=[(q.difference(out).area/q.area,m.difference(out).area/m.area) for _,_,q,m in rooms]
    total=sum(q.area for _,_,q,_ in rooms)
    axis=sum(q.difference(out).area for _,_,q,_ in rooms)/total
    drawing=sum(m.difference(out).area for _,_,_,m in rooms)/sum(m.area for _,_,_,m in rooms)
    mixed=any(a<.01 and d>.05 for a,d in ratios) and any(a>.05 and d<.01 for a,d in ratios)
    # 同时比较大堂、走道是否挨到所借的井梯。没有厅廊时只用外框判据。
    cores=[]
    try:core=syntax.expand(b.data['plans'],ref,'core')
    except (KeyError,TypeError,ValueError):core={}
    for v in core.values():
        try:
            role,box=(v['role'],v['box']) if isinstance(v,dict) else (v[0],v[1] if len(v)==2 else v[1:])
            if canonical(role).split('.')[0] not in ('shaft','stair'):continue
            cores.append(paper.geometry(transform,poly(box)))
        except (KeyError,TypeError,ValueError):continue
    contacts=[sum(any(q.distance(c)<.45 for c in cores) for _,role,*pair in rooms
                  if role.startswith('circulation.') for q in [pair[i]]) for i in (0,1)]
    # 大房间不能稀释小房间明显越界的比例；任一手写房间超过 5% 即为不合。
    axis_max=max(a for a,_ in ratios)
    b.stats.setdefault('coordinate_trials',{})[k]=dict(axis_outside=axis,axis_room_max=axis_max,drawing_outside=drawing,contacts=contacts,mixed=mixed)
    if axis_max>.05 and drawing<.01 and not mixed and contacts[1]>=contacts[0]:
        b.review.append(f'{k} 平面按 {basis.get("drawing",p.get("image",ref))} 的坐标读了')
        return transform
    outside=[name for (name,_,_,_),(a,_) in zip(rooms,ratios) if a>.01]
    if outside:b.review.append(f'{k} 平面按楼轴坐标读取，'+('疑有两套坐标混写，' if mixed else '')+'轮廓外房间：'+'、'.join(outside))
    return None


def guarded(b,k,plan,name,out):
    """手写的门和外墙开口占住的位置，那里的窄片留给原来的空间。"""
    protected=[]
    import paper
    for row in plan['raw'].get('doors',[]):
        if not isinstance(row,(list,tuple)) or len(row)<3 or name not in row[:2]:continue
        try:
            pt=sh.Point(row[2])
            if plan.get('transform') is not None:pt=paper.geometry(plan['transform'],pt)
            protected.append(pt.buffer(max(.5,float(row[3])/2 if len(row)>3 else .5)))
        except (TypeError,ValueError):continue
    rows=getattr(b,'rows',None) or b.data.get('facades',{})
    from check import segments,wall_side
    for side,value in rows.items():
        if side not in ('S','N','E','W'):continue
        seen=set()
        while isinstance(value,str) and value in rows and value not in seen:
            seen.add(value);value=rows[value]
        if isinstance(value,dict):value=[value]
        if not isinstance(value,list):continue
        for row in value:
            if not isinstance(row,dict) or not {'open','loading','door'} & row.keys():continue
            if row.get('part') and not any(l['template']==k and l['part']==row['part'] for l in b.levels):continue
            if 'selected' in row and not any(l['template']==k and l['id'] in row['selected'] for l in b.levels):continue
            if 'levels' in row:
                from declare import selected_levels
                selected=selected_levels(row['levels'],b.levels)
                if not any(l['template']==k and l['id'] in selected for l in b.levels):continue
            vals=next((row[n] for n in ('open','loading','door') if n in row),None)
            if not isinstance(vals,list) or len(vals)!=2:continue
            if 'wall' in row:
                protected.append(sh.LineString(row['wall']).buffer(.05))
                continue
            lo,hi=sorted(vals);axis=int(side in 'EW')
            for a,c in segments(out):
                if wall_side(a,c,out)[0]!=side or abs(a[axis]-c[axis])<1e-9:continue
                low,high=sorted((a[axis],c[axis]));u,v=max(low,lo),min(high,hi)
                if v<=u:continue
                def at(t):return [x+(y-x)*(t-a[axis])/(c[axis]-a[axis]) for x,y in zip(a,c)]
                protected.append(sh.LineString([at(u),at(v)]).buffer(.05))
    return protected


def fronts(cells,piece,out,upper=False):
    """余区窄片夹在外墙和一间房的平行墙之间的那一段。"""
    from check import segments
    from declare import canonical
    for n,c in cells.items():
        if (c['core'] or c.get('over')) and not upper or canonical(c['role']).startswith(('shaft.','stair.')):continue
        for a,e in segments(c['p']):
            axis=0 if abs(a[1]-e[1])<1e-6 else 1 if abs(a[0]-e[0])<1e-6 else None
            if axis is None:continue
            for g,h in segments(out):
                if abs(g[1-axis]-h[1-axis])>1e-6 or not .001<abs(g[1-axis]-a[1-axis])<1.2:continue
                lo=max(min(a[axis],e[axis]),min(g[axis],h[axis]))
                hi=min(max(a[axis],e[axis]),max(g[axis],h[axis]))
                if hi-lo<.8:continue
                near,far=sorted((a[1-axis],g[1-axis]))
                rect=sh.box(lo,near,hi,far) if axis==0 else sh.box(near,lo,far,hi)
                if overlay.intersection(rect,piece).area>=.98*rect.area:yield n,rect


def merge_rest(b,k,plan,cells,large,rest,out):
    """无图非走道余区的不足 2m 窄片归入共边邻室，保留入口所在空间。"""
    from declare import canonical,pieces
    if image(plan) or not rest or canonical(rest[1]).startswith('circulation.'):return large
    protected=guarded(b,k,plan,rest[0],out)
    merged=0;remaining=[]
    for gap in large:
        main=gap.buffer(-.9999,join_style=2).buffer(.9999,join_style=2).intersection(gap)
        taken=[]
        work=list(pieces(gap.difference(main)))
        while work:
            piece=work.pop(0)
            if any(piece.intersects(p) for p in protected):
                for n,rect in fronts(cells,piece,out):
                    if not any(rect.intersects(p) for p in protected):continue
                    q=overlay.union(cells[n]['p'],rect).simplify(0)
                    if q.geom_type!='Polygon' or not q.is_valid:continue
                    cells[n]['p']=q;taken.append(rect);merged+=1
                    work.extend(pieces(piece.difference(rect)))
                    break
                continue
            choices=[]
            for n,c in cells.items():
                role=canonical(c['role'])
                if c['core'] or c.get('over') or role.startswith(('shaft.','stair.')):continue
                length=piece.intersection(c['p']).length
                if length<.001:continue
                priority=2 if role==canonical(rest[1]) else 1 if role.startswith('retail.') else 0
                choices.append((priority,length,n))
            for _,_,name in sorted(choices,reverse=True):
                q=overlay.union(cells[name]['p'],piece).simplify(0)
                if q.geom_type!='Polygon' or not q.is_valid:continue
                cells[name]['p']=q;taken.append(piece);merged+=1
                break
        remaining.extend(pieces(gap.difference(overlay.union_all(taken))) if taken else [gap])
    if merged:
        counts=b.stats.setdefault('rest_merged',{})
        counts[k]=counts.get(k,0)+merged
        prefix=f'{k} 无图平面的余区窄块已并入相邻房间'
        b.review[:]=[s for s in b.review if not s.startswith(prefix)]
        b.review.append(f'{prefix}，共 {counts[k]} 块，面积保留')
    return remaining


def merge_cells(b,k,plan,cells,out):
    """统一节点和核心围合后再收一次窄片，此时原先的微缝才真正共边。"""
    if image(plan):return
    retail_fragments(b,k,plan,cells,out)
    from declare import canonical
    for name in list(cells):
        if name not in cells:continue
        cell=cells[name]
        if not cell.get('rest') or cell['core'] or canonical(cell['role']).startswith('circulation.'):continue
        if not cell['p'].buffer(-.9999,join_style=2).is_empty:continue
        others={n:c for n,c in cells.items() if n!=name}
        left=merge_rest(b,k,plan,others,[cell['p']],(cell['base'],cell['role']),out)
        if not left:
            cells.update(others)
            del cells[name]


def retail_fragments(b,k,plan,cells,out):
    """无图营业余区被井梯切出的内侧小块，不另立成店；显式房间和入口不动。"""
    from declare import canonical
    if image(plan):return
    for name in list(cells):
        if name not in cells:continue
        c=cells[name];p=c['p']
        if not c.get('rest') or c.get('core') or not canonical(c['role']).startswith('retail.'):continue
        siblings=[v['p'] for n,v in cells.items() if n!=name and v.get('rest') and v.get('base')==c['base']]
        if not siblings or p.area>.1*max(q.area for q in siblings) or p.area>16:continue
        if p.distance(out.boundary)<.3:continue
        if any(p.intersects(g) for g in guarded(b,k,plan,c['base'],out)):continue
        core=[];halls=[]
        for n,v in cells.items():
            if n==name:continue
            wall=p.intersection(v['p'])
            if wall.length<.01:continue
            role=canonical(v['role'])
            if v.get('core') and role.startswith(('shaft.','stair.')):core.append(wall)
            elif not v.get('core') and role.startswith('circulation.') and role not in ('circulation.atrium','circulation.ramp'):
                halls.append((wall.length,n,wall))
        if not core or overlay.union_all(core).length<.2*p.length:continue
        if overlay.union_all(core+[w for _,_,w in halls]).length<.9*p.length:continue
        for length,n,_ in sorted(halls,reverse=True):
            if length<.8:continue
            merged=overlay.union(cells[n]['p'],p).simplify(0)
            if merged.geom_type!='Polygon' or not merged.is_valid:continue
            cells[n]['p']=merged
            del cells[name]
            action='并入相邻厅廊 '+n
            break
        else:
            c.update(role='service.utility',guess=True)
            action='暂列服务用房，请核用途'
        b.stats.setdefault('retail_fragments',[]).append(dict(plan=k,room=name,area=round(p.area,3),action=action))
        b.review.append(f'{k}.{name} 无临外边的营业余区碎块 {p.area:.2f}㎡，{action}，面积保留')


def exclusive_roofs(B,regions):
    """后写的用途覆盖先写的；重叠部分做差集，局部改用途不丢余下面积。"""
    from topology import parts
    occupied={};rows=[]
    for raw in reversed(B['roof_areas']):
        for rid in dict.fromkeys(raw['regions']):
            _,_,pl,host=regions[rid]
            q=pl.project(raw['polygon']) if 'polygon' in raw else host
            left=q.difference(occupied[rid]) if rid in occupied else q
            occupied[rid]=overlay.union(occupied[rid],q) if rid in occupied else q
            for p in parts(left):
                row=dict(regions=[rid],use=raw['use'])
                if not p.equals(host):row['polygon']=pl.lift(p)
                rows.append(row)
    B['roof_areas']=[dict(row,id='R'+str(i)) for i,row in enumerate(reversed(rows),1)]


def roof_conflicts(B):
    """按宿主区域检查屋面用途是否占了同一块面积，允许无重叠的局部区。"""
    hosts={r['id']:r.get('polygon',f['polygon']) for f in B['faces'] if f['kind']=='ceiling' for r in f['regions']}
    prior=defaultdict(list);bad=[]
    for row in B.get('roof_areas',[]):
        for rid in row['regions']:
            raw=row.get('polygon',hosts.get(rid))
            if not raw:continue
            q=sh.Polygon([p[:2] for p in raw['outer']],[[p[:2] for p in ring] for ring in raw.get('holes',[])])
            for name,p in prior[rid]:
                if q.intersection(p).area>1e-8:bad.append((rid,name,row['id']))
            prior[rid].append((row['id'],q))
    return bad
