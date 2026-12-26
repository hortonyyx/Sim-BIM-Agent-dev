"""按实际楼面取截面，保留声明的模板名和出处。"""
import overlay
from collections import defaultdict
import shapely as sh
import prepare

def inherit(plans):
    from syntax import InputError
    # 补入的图号只留在展开结果里，不写回原声明，布局据此区分借图和本层自带图。
    plans={k:dict(v) if isinstance(v,dict) else v for k,v in plans.items()}
    def merge(base,over):
        result=dict(base)
        for k,v in over.items():
            if v is None:result.pop(k,None)
            elif isinstance(v,dict) and isinstance(result.get(k),dict):result[k]=merge(result[k],v)
            else:result[k]=v
        return result
    def resolve(k,trail=()):
        if k in trail or k not in plans:raise InputError('plans.$ref 引用循环或找不到 '+str(k))
        p=plans[k]
        if not isinstance(p,dict) or '$ref' not in p:return p
        return merge(resolve(p['$ref'],trail+(k,)),{i:v for i,v in p.items() if i!='$ref'})
    result={k:resolve(k) for k in plans}
    # 先展开模板，再沿房间或核心引用找底图。显式图号和本模板的方向优先。
    def inherit_image(k,trail=()):
        p=result.get(k)
        if k in trail or not isinstance(p,dict) or p.get('image'):return p
        for field in ('core','rooms'):
            ref=p.get(field)
            if isinstance(ref,dict):ref=ref.get('$ref')
            if not isinstance(ref,str):continue
            source=inherit_image(ref,trail+(k,))
            if isinstance(source,dict) and source.get('image'):
                p['image']=source['image']
                if 'up' in source:p.setdefault('up',source['up'])
                elif 'pick' in source and 'up' not in p:p.setdefault('pick',source['pick'])
                break
        return p
    for k in result:inherit_image(k)
    return result

def regularize(out,trim=False):
    if trim:
        # 长尖角通常是女儿墙侧缘。仅在有长突出、损失很小且保留各块时处理。
        inside=out.buffer(-.15,join_style=2)
        if not inside.is_empty:
            simple=inside.buffer(.15,join_style=2).simplify(.008)
            if (len(sh.get_parts(simple))==len(sh.get_parts(out))
                and overlay.symmetric_difference(simple,out).area<.01*out.area
                and sh.hausdorff_distance(simple,out)>1):
                out=sh.set_precision(simple,.001)
    if out.minimum_clearance>=.01:return out
    # 消掉毫米级毛刺和细缝，避免内核生成长度不足 1 cm 的墙。
    def offset(p,d):return p.buffer(d,join_style=2)
    q=offset(offset(offset(out,.01),-.02),.01).simplify(.012)
    return sh.set_precision(q,.001) if q.is_valid and not q.is_empty else out

def clean(out,keep_islands=False):
    from edges import room_shell
    if not keep_islands:out=room_shell(out)
    kept=[]
    for p in sh.get_parts(out):
        if keep_islands and p.area<=20 and not p.interiors:
            kept.append(p)
            continue
        core=p.buffer(-.4999,join_style=2)
        # 转角、局部加厚会在内缩后留下孤立小块。闭环平均宽约为面积除以中线长。
        if core.is_empty or (p.interiors and 2*p.area<p.length and core.area<.1*p.area):continue
        kept.append(p)
    if len(kept)==len(sh.get_parts(out)):return out
    return overlay.union_all(kept)

def steady(row,rows,l):
    """层中正好落在一圈深凹带，截面只剩几小块。上面还是整层，就改用本层内的大截面。"""
    lo,hi=l['z'],l['z']+l['height']
    if row is None or is_roof(l) or not row.get('area'):return row
    own=[r for r in rows if min(r['z'][1],hi)-max(r['z'][0],lo)>.2*l['height']]
    above=max((r['area'] for r in rows if row['z'][1]-.01<=r['z'][0]<hi+2),default=0)
    best=max(own,key=lambda r:r['area'],default=row)
    return best if best['area']>2.5*row['area'] and above>2*row['area'] else row

def exposed_transition(level,levels,row,roofs,foot):
    """A short parapet slice belongs to the nearest floor, never its ceiling."""
    if row is not None and row['z'][1]-row['z'][0]>=.5*level['height']:
        return None
    for roof in roofs:
        nearest=min((l for l in levels if l['part']==level['part']),key=lambda l:abs(l['z']-roof['z']))
        if nearest is level and roof['area_m2']>=.08*foot and level['z']-.5<=roof['z']<=level['z']+level['height']:
            return roof
    return None


def assign(b):
    import check
    import storey_physics
    import edges
    edges.measure(b.pack)
    geom=b.pack.get('storey_geometry')
    if geom is None:
        geom=storey_physics.mesh_evidence(b.pack)
        b.pack['storey_geometry']=geom
    elif 'exposed_roofs' not in geom:
        geom['exposed_roofs']=storey_physics.mesh_evidence(b.pack).get('exposed_roofs',[])
    plans=b.data.get('plans',{})
    b.auto_shells=set()
    rows=b.pack.get('outlines',[])
    cache={}
    errors=defaultdict(list)
    thin=set()
    inferred=defaultdict(list)
    b.roof_limits={}
    omit=[]
    def section(row):
        key=tuple(row['z'])
        if key not in cache:
            raw=prepare.polygon(row)
            cache[key]=raw,clean(raw)
        return cache[key]
    for k,p in list(plans.items()):
        if not isinstance(p,dict):continue
        levels=[l for l in b.levels if l['template']==k]
        ref=p.get('outline')
        if isinstance(ref,str) and ref.strip().lower().rstrip('@') in ('mesh','glb','auto','default','网格','默认',''):
            ref=None
            p.pop('outline')
        if isinstance(ref,str) and any(d['id']==ref for d in b.pack['drawings']):
            p.setdefault('image',ref)
            ref=None
            p.pop('outline',None)
        if not rows:
            if isinstance(ref,list):inferred[k].extend(l['id'] for l in levels)
            if ref is None and p.get('image'):
                try:
                    c=b.drawing(p)
                    d=next(v for v in b.pack['drawings'] if v['file']==c['file'])
                    x,y,X,Y=d['bbox_px']
                    p['outline']=[[sum(a*t for a,t in zip(line,[u,v,1])) for line in c['affine']] for u,v in [(x,y),(X,y),(X,Y),(x,Y)]]
                except (KeyError,ValueError,StopIteration):pass
            continue
        manual=None
        if ref is not None:
            try:manual=b.outline(ref)
            except (ValueError,TypeError,IndexError,AttributeError):continue
            if isinstance(ref,list) and p.get('image'):
                import plan_landing,numpy as np
                try:
                    c=b.drawing(p)
                    transform=np.asarray(c['to_world']) if c and c.get('local') else None
                    manual=plan_landing.outline(manual,transform,rows,levels)
                except (ValueError,TypeError,KeyError):pass
            if isinstance(ref,str):
                trimmed=clean(manual,keep_islands=keep_small(ref,levels))
                if trimmed.area<manual.area-.0001:thin.add(k)
                if trimmed.is_empty:
                    omit.extend(levels)
                    continue
                manual=trimmed
        variants=[]
        original_manual=manual
        for l in levels:
            manual=original_manual
            z=l['z']+l['height']/2
            row=next((r for r in rows if r['z'][0]<=z<r['z'][1]),None)
            # At a podium transition the floor belongs to the tower above.
            # Never borrow the larger podium below across this boundary.
            # Small annex roofs and isolated mesh caps do not establish a
            # building-wide podium transition. Explicit terrace captions can.
            transition=any(r['area_m2']>=.4*max(t['area'] for t in rows) and l['z']-.5<=r['z']<=l['z']+l['height']*.5 for r in geom['roofs'])
            exposed=exposed_transition(l,b.levels,row,geom['exposed_roofs'],max(t['area'] for t in rows)) if geom.get('exposed_roofs') else None
            transition=transition or exposed is not None
            sealed_gap=any(d['section_ratio']<.15 and max(d['background_fraction'])<.05 and d['z'][0]-.5<=l['z']+l['height']*.5<d['z'][1] for d in geom['decks'])
            if sealed_gap:
                transition=False
                exposed=None
                b.review.append(f"{l['id']} 网格截面缺口但立面封闭，保留相邻完整截面，请核网格封口")
            import re
            source=next((b.pack.get('captions',{}).get(d['image']) for d in b.pack.get('drawings',[]) if d['id']==p.get('image')),None)
            # The ledger takes facts out of data before outlines are chosen; b.facts keeps them.
            # The roof seen beside this floor is its own level up to a parapet about one storey high.
            beside=[r for r in geom['roofs'] if l['z']-.5<=r['z']<=l['z']+1.3*l['height']]
            flat=source is not None and bool(beside) and any(isinstance(f,dict) and f.get('from')==source
                and re.search(r'FLAT ROOF|平台|露台',str(f.get('say','')),re.I) for f in b.facts or [])
            if transition or flat:
                probe=l['z']+l['height']*.5
                if flat:
                    probe=max(probe,min(beside,key=lambda r:abs(r['z']-(l['z']+l['height'])))['z']+.1)
                candidates=[r for r in rows if r['z'][1]>probe and r['z'][0]<=probe+2*l['height'] and r['area']>.15*max(t['area'] for t in rows)]
                # Prefer the following storey's interior. A short open mesh
                # seam or a parapet fragment is not the tower footprint.
                tower=next((r for r in candidates if r['z'][0]<=probe+l['height']<r['z'][1]),None)
                if exposed:
                    proposed=next((r for r in rows if r['z']==exposed['tower_z']),None)
                    # An intermediate support/core slice below a taller tower
                    # cannot replace the full section already found above.
                    if proposed and (tower is None or abs(proposed['area']/tower['area']-1)<=.05):tower=proposed
                if tower is None:tower=max(candidates,key=lambda r:r['area'],default=None)
                if tower:
                    row=tower;z=sum(tower['z'])/2
                    manual=None
            whole=row if transition or flat else steady(row,rows,l)
            if whole is not row:
                b.review.append(f"外形 {l['id']} 中部 {row['z'][0]:.1f}–{row['z'][1]:.1f} m 网格只剩 {row['area']:.0f}㎡，上下都是整层，按 {whole['area']:.0f}㎡ 的截面建，真是架空层请写 outline")
                row,z=whole,sum(whole['z'])/2
            if not row:
                if manual is not None:
                    inferred[k].append(l['id'])
                    continue
                row=min(rows,key=lambda r:min(abs(z-h) for h in r['z']))
                z=sum(row['z'])/2
                b.review.append(f"{l['id']} 中部缺闭合截面，暂用 mesh@{z:g}，请核外形")
            raw,q=section(row)
            if manual is not None:
                # 手绘附楼、地下室保留独立体量。屋面和网格相交时只留实心部分。
                roof=is_roof(l)
                # 窄环在大天台上可能连 5% 都不到，内环覆盖范围仍属于有网格依据的屋面。
                cover=overlay.union_all([sh.Polygon(a.exterior) for a in sh.get_parts(raw)]) if roof else raw
                if overlay.intersection(cover,manual).area<.05*manual.area:
                    inferred[k].append(l['id'])
                    continue
                if roof:
                    other=[a for a in sh.get_parts(manual) if a.disjoint(cover)]
                    solid=overlay.union_all([a for a in sh.get_parts(overlay.intersection(manual,q)) if a.area>1e-6]+other)
                    if solid.is_empty:
                        omit.append(l)
                        thin.add(k)
                        continue
                    if manual.area-solid.area>.05:
                        key=k
                        if len(levels)>1:
                            key=k+'@'+l['id']
                            while key in plans:key+='_'
                            plans[key]=dict(p)
                            l['template']=key
                        b.roof_limits[key]=solid
                        b.review.append(f"外形 {key} 屋面按实心截面收边，露天 {manual.area-solid.area:.1f}㎡ 不作房间")
                        continue
                if q.is_empty:continue
                diff=overlay.symmetric_difference(manual,q).area/q.area
                drift=sh.hausdorff_distance(manual.boundary,q.boundary,densify=.25)
                if (diff>.05 or drift>1.5) and not roof and l is not min(b.levels,key=lambda v:v['z']) and stray_slice(ref,l,row,rows):
                    b.review.append(f"外形 {l['id']} 写的 {ref} 只切到本层一小截，已按本层主要截面 mesh@{z:.3f} 取")
                else:
                    if diff>.05 or drift>1.5:
                        errors[k,tuple(row['z']),round(diff,3),round(drift,2)].append((l['id'],z))
                    continue
            if raw.area-q.area>.0001:thin.add(k)
            if q.is_empty:
                above=any(t['z']>l['z'] and t['part']==l['part'] for t in b.levels)
                other=next((r for r in sorted(rows,key=lambda r:min(abs(h-z) for h in r['z']))
                            if not section(r)[1].is_empty),None) if above else None
                if not other or is_roof(l):
                    omit.append(l)
                    continue
                z=sum(other['z'])/2
                q=section(other)[1]
                b.review.append(f"外形 {l['id']} 中部仅余窄条，借用相邻闭合截面 mesh@{z:g}，请看立面核实")
            if variants and overlay.symmetric_difference(q,variants[-1][0]).area<=.015*q.area and sh.hausdorff_distance(
                    q.boundary,variants[-1][0].boundary,densify=.25)<.45:
                l['template']=variants[-1][1]
                continue
            name=k if not variants else k+'@'+l['id']
            while name!=k and name in plans:name+='_'
            plans[name]=dict(p,outline=f'mesh@{z:.9f}+*')
            b.auto_shells.add(name)
            variants.append((q,name))
            l['template']=name
        if not levels and ref is None:
            p['outline']='mesh@'+str(sum(max(rows,key=lambda r:r['area'])['z'])/2)+'+*'
    for k,names in inferred.items():
        if names:b.review.append(f"外形 {k} {check.ranges(names)} 网格没有，按图推断")
    edges.remember_roofs(b,omit)
    for l in omit:b.levels.remove(l)
    for k in thin:
        if not any(l['template']==k for l in b.levels):plans.pop(k,None)
    if thin:b.review.append('外形已去掉宽不足 1 米的女儿墙窄环、窄条，不作房间，涉及 '+'、'.join(sorted(thin)))
    for (k,_,diff,drift),items in errors.items():
        z=items[0][1]
        b.review.append(f"外形 {k} {check.ranges([i for i,z in items])} 与截面差 {diff:.1%}，边界偏离 {drift:g} 米，建议删 outline 或用 mesh@{z:.3f}+*")



def stray_slice(ref,l,row,rows):
    """mesh@z 切在本层的薄片上（露台女儿墙那一截），或切在别的楼层；架空层自己占满一层，不算。"""
    if not isinstance(ref,str) or not ref.startswith('mesh@'):return False
    try:z=float(ref[5:].split('+')[0])
    except ValueError:return False
    lo,hi=l['z'],l['z']+l['height']
    share=lambda r:max(0,min(hi,r['z'][1])-max(lo,r['z'][0]))/(hi-lo) if r else 0
    cut=next((r for r in rows if r['z'][0]<=z<r['z'][1]),None)
    return share(row)>.55 and share(cut)<.35


def is_roof(l):
    import re
    return bool(re.match(r'^(?:RF|R$|ROOF|天台|天面|屋面|屋顶)',str(l['id']),re.I))

def keep_small(ref,levels):
    if any(is_roof(l) for l in levels):return False
    # 明确的 +序号 保留细小实体，+* 等房间和井道归位后再筛选。
    return '+' in ref

def filter_parts(b):
    # 等点名的房、井和块号全部转到楼轴之后，才剔除脱离主体的小岛。
    removed=[]
    for k,p in b.plans.items():
        if k not in b.auto_shells and not str(p['raw'].get('outline','')).endswith('+*'):continue
        parts=sorted(sh.get_parts(p['out']),key=lambda a:-a.area)
        keep=parts[:1]
        explicit=[q for group in (p['rooms'],p['core']) for _,q in group.values() if q is not None]
        ref=p['raw'].get('core')
        if isinstance(ref,str):explicit.extend(q for _,q in b.plans.get(ref,{}).get('core',{}).values())
        for a in parts[1:]:
            # 房间大半落在小岛上才算点名。只沾到一角的是前场里的柱子，不留。
            if a.area>20 or any(overlay.intersection(a,q).area>.3*min(q.area,20) for q in explicit):
                keep.append(a)
            else:removed.append((k,a.area))
        if len(keep)<len(parts):
            p['out']=overlay.union_all(keep)
            for n,(_,q) in list(p['rooms'].items()):
                if q is not None and overlay.intersection(q,p['out']).area<.5 and any(q.intersects(a) for a in parts[1:]):p['rooms'].pop(n)
    if removed:
        b.review.append(f"外形已去掉 {len(removed)} 个离开主体的独立小块（≤20㎡），涉及 "+
            '、'.join(dict.fromkeys(k for k,_ in removed))+'，需要时用房间点名或显式 outline')
