"""屋面外边、沿线遮挡及网格窄环。只生成 shades，不参与房间或用途。"""
import math
from collections import defaultdict

import shapely as sh


def polygons(row):
    return sh.union_all([sh.Polygon(p['outer'], p.get('holes', [])) for p in row['polygons']])


def narrow(p):
    core = p.buffer(-.4999, join_style=2)
    return core.is_empty or (bool(p.interiors) and 2*p.area < p.length and core.area < .1*p.area)


def split_shell(p, open_ends=False):
    """贴着实体塔楼的裙楼窄环也可能只有一个连通块。"""
    if narrow(p):
        return sh.Polygon(), [p]
    if not p.interiors and not open_ends:
        return p, []
    core = p.buffer(-.4999, join_style=2)
    opened = sh.set_precision(p.intersection(core.buffer(.4999, join_style=2)), .001)
    scraps = [q for q in sh.get_parts(p.difference(opened)) if q.area > .02 and narrow(q)]
    return (opened, scraps) if scraps else (p, [])


def measured_scraps(original,above):
    scraps=split_shell(original, open_ends=True)[1]
    if original.interiors or narrow(original):return scraps
    # 开口细边连着实体墙时，只取上方退开后露天的一段，不能把墙脚饰线延成围栏。
    return [p for q in scraps for p in sh.get_parts(q.difference(above.buffer(.05)))
            if p.geom_type=='Polygon' and p.area>.02 and narrow(p)]


def room_shell(out):
    return sh.union_all([split_shell(p)[0] for p in sh.get_parts(out)])


def remember_roofs(b, omitted):
    """没有实体房间的 RF 仍是遮挡可引用的屋面标高。"""
    from shells import is_roof
    markers=b.__dict__.setdefault('roof_markers',[])
    known={(l['id'],l['part']) for l in markers}
    markers.extend(dict(l) for l in omitted if is_roof(l) and (l['id'],l['part']) not in known)


def segments(p):
    for q in sh.get_parts(sh.orient_polygons(p)):
        if q.geom_type == 'Polygon':
            xy = list(q.exterior.coords)
            yield from zip(xy, xy[1:])


def lines(g):
    for p in sh.get_parts(g):
        if p.geom_type in ('LineString', 'LinearRing') and p.length > .01:
            xy = list(p.coords)
            yield from ((a, c) for a, c in zip(xy, xy[1:]) if math.dist(a, c) > .01)


def projected_intervals(roof, p, tolerance=.5):
    """把平行窄条正投影到檐线，端头不作缓冲，保留短断口。"""
    source = list(zip(list(p.exterior.coords), list(p.exterior.coords)[1:]))
    spans = []
    for index,(a,c) in enumerate(segments(roof)):
        dx,dy=c[0]-a[0],c[1]-a[1]
        size=math.hypot(dx,dy)
        for u,v in source:
            ux,uy=v[0]-u[0],v[1]-u[1]
            length=math.hypot(ux,uy)
            if length<.01 or abs(dx*uy-dy*ux)>.12*size*length:
                continue
            if not p.interiors and length<=1:
                continue  # 开口窄条的短封头不是沿檐的边。
            if max(abs(dx*(q[1]-a[1])-dy*(q[0]-a[0]))/size for q in (u,v))>tolerance:
                continue
            lo,hi=sorted(((q[0]-a[0])*dx+(q[1]-a[1])*dy)/(size*size) for q in (u,v))
            lo,hi=max(0,lo),min(1,hi)
            if hi-lo>.00001:
                spans.append((index,lo,hi))
    return spans


def span_line(a,c,lo,hi):
    lo=0 if abs(lo)<1e-8 else 1 if abs(lo-1)<1e-8 else lo
    hi=0 if abs(hi)<1e-8 else 1 if abs(hi-1)<1e-8 else hi
    return sh.LineString([[a[k] if t==0 else c[k] if t==1 else a[k]+t*(c[k]-a[k]) for k in (0,1)] for t in (lo,hi)])


def projected_cover(roof,p):
    rim=list(segments(roof))
    return sh.union_all([span_line(*rim[i],lo,hi) for i,lo,hi in projected_intervals(roof,p)])


def measure(pack):
    """复用备料截面；沿实体屋面外线投影薄环的覆盖，合并不同高度的饰面带。"""
    if pack.get('roof_edge_version')==2:
        return pack['roof_edges']
    old_rings=pack.get('roof_edges',[])
    rows = sorted(pack.get('outlines', []), key=lambda r: r['z'][0])
    shapes = [list(sh.get_parts(polygons(r))) for r in rows]
    split = [[split_shell(p) for p in ps] for ps in shapes]
    solid = [[q for p, _ in ps for q in sh.get_parts(p) if not q.is_empty] for ps in split]
    support_solids=[[q for p in ps for q in sh.get_parts(split_shell(p, open_ends=True)[0]) if not q.is_empty] for ps in shapes]
    supports = [[(q,q.area,q.area > .55*sh.Polygon(q.exterior).area,q.buffer(.5)) for q in ps] for ps in support_solids]
    section_buffers = {}
    previous_solids = {}
    groups = {}
    uncertain = []
    for i, (row, ps) in enumerate(zip(rows, shapes)):
        lo, hi = row['z']
        for p, attached in [(q, not narrow(original)) for original, (_, scraps) in zip(ps, split[i]) for q in measured_scraps(original, sh.union_all([q for later,ss in zip(rows[i+1:],support_solids[i+1:]) if later['z'][0]<=hi+.3 for q in ss]))]:
            if hi-lo < .01:
                continue
            # 支承必须是实心楼面；宽环的低矮压顶仍属于围屏，不能当新屋面。
            support = None
            for j in range(i-1, -1, -1):
                candidates = [(q,p.intersection(buffer).area) for q,area,filled,buffer in supports[j]
                              if area > 2*p.area and filled and p.intersects(buffer)]
                candidates = [(q,area) for q,area in candidates if area > .7*p.area]
                if j and rows[j]['z'][1]-rows[j]['z'][0]<.5:
                    # 空架上端的横梁、广告牌横架不能因截面偶然闭合而充当屋面。
                    if j not in previous_solids:previous_solids[j]=sh.union_all(solid[j-1])
                    previous=previous_solids[j]
                    candidates=[(q,area) for q,area in candidates if q.intersection(previous).area>.3*q.area]
                if candidates:
                    support = j, max(candidates, key=lambda item:item[1])[0]
                    break
            if support is None:
                continue
            j, roof = support
            z = rows[j]['z'][1]
            internal=any(q.area>roof.area/.15 and q.covers(roof)
                         and sh.LineString(q.exterior.coords).distance(roof)>2.5
                         for ps in solid[:j] for q in ps)
            if internal:
                uncertain.append(dict(z=z,top=hi,reason='大屋面内侧的小设备或机房上缘'))
                continue
            # 中间任何断层都不能借下方楼板来支承悬空广告牌。
            def continuous(k):
                if k not in section_buffers:
                    section_buffers[k] = sh.union_all(shapes[k]).buffer(.3)
                return p.intersects(section_buffers[k])
            if lo-z > .3 and any(not continuous(k) for k in range(j+1,i)):
                uncertain.append(dict(z=z, top=hi, reason='窄条与屋面之间断开'))
                continue
            rim = sh.LineString(roof.exterior.coords)
            near = rim.intersection(p.buffer(2.5, join_style=2))
            # 冷却塔内圈和零星设备围板不能仅因靠近一角就成为屋面栏杆。
            trace = sh.LineString(p.exterior.coords)
            fraction = trace.intersection(rim.buffer(2.5)).length / max(trace.length, .001)
            # 小退台角无需占整圈三成；至少两条实测沿檐边，且上方已退开。
            intervals=projected_intervals(roof,p)
            indices={k for k,a,c in intervals if (c-a)*math.dist(*list(segments(roof))[k])>1}
            above=sh.union_all([q for later,ss in zip(rows[i+1:],solid[i+1:])
                                if later['z'][0]<=hi+.3 for q in ss])
            exposed=p.difference(above.buffer(.05)).area>.7*p.area
            along=trace.difference(rim.buffer(.5)).length<.1*trace.length
            local=along and exposed and hi-z<=2.5 and projected_cover(roof,p).length>max(3,.35*trace.length)
            corner=fraction>=.8 and len(indices)>=2 and exposed and hi-z<=1.5 or local
            if fraction < .7 or near.length < (.3 if attached else .15)*rim.length and not corner:
                if hi-z >= .3:
                    uncertain.append(dict(z=z, top=hi, reason='内侧或局部窄环，非连续屋面外边'))
                continue
            # 取薄环与外线的实际重叠；2.5 米只用于判别，不扩张端头或填补断口。
            intervals=projected_intervals(roof,p)
            rim_edges=list(segments(roof))
            cover=sh.union_all([span_line(*rim_edges[k],a,c) for k,a,c in intervals])
            if cover.length < .5*near.length:
                uncertain.append(dict(z=z, top=hi, reason='离外边较远的内圈'))
                continue
            if attached and cover.length < .3*rim.length and not corner:
                uncertain.append(dict(z=z, top=hi, reason='实体相连的局部窄条'))
                continue
            key = (round(z, 3), roof.wkb)
            group = groups.setdefault(key, dict(z=z, top=hi, roof=roof, spans=[], sources=[]))
            group['sources'].append(p)
            group['top'] = max(group['top'], hi)
            group['spans'].extend((k,a,c,hi) for k,a,c in intervals)
    result = []
    for g in sorted(groups.values(), key=lambda g: (-g['z'], g['roof'].bounds)):
        if g['top']-g['z'] < .3-1e-6:
            continue
        source=sh.union_all(g['sources'])
        capped=any(p.intersection(source).area>.6*source.area
                   for r,ps in zip(rows,solid) if abs(r['z'][0]-g['top'])<.3 for p in ps)
        if capped:
            uncertain.append(dict(z=g['z'],top=g['top'],reason='窄环上方封顶，疑为房间或设备墙'))
            continue
        # 上层实心楼体贴边的那段不露天。薄环已在 solid 中排除。
        occupied = sh.union_all([p for r, ps in zip(rows, support_solids)
                                 if r['z'][0] <= g['z']+.31 < r['z'][1] for p in ps])
        occupied=occupied.buffer(.01)
        profile_edges=defaultdict(list)
        for index,(a,c) in enumerate(segments(g['roof'])):
            spans=[(lo,hi,top) for k,lo,hi,top in g['spans'] if k==index]
            stops=sorted({t for lo,hi,_ in spans for t in (lo,hi)})
            runs=[]
            for lo,hi in zip(stops,stops[1:]):
                top=max((top for x,y,top in spans if x<=(lo+hi)/2<=y),default=None)
                if top is None or hi-lo<1e-8:continue
                if runs and runs[-1][2]==top and abs(runs[-1][1]-lo)<1e-8:runs[-1][1]=hi
                else:runs.append([lo,hi,top])
            for lo,hi,top in runs:
                cut=span_line(a,c,lo,hi).difference(occupied)
                profile_edges[top].extend([[list(u),list(v)] for u,v in lines(cut)])
        profiles=[dict(top=top,edges=es) for top,es in sorted(profile_edges.items(),reverse=True) if es]
        edge=[e for p in profiles for e in p['edges']]
        if not edge:
            continue
        prior=next((r for r in old_rings if abs(r['z']-g['z'])<.01 and sh.Polygon(r['outline']).hausdorff_distance(g['roof'])<.1),None)
        used={r['id'] for r in old_rings+result}
        number=1
        while 'P'+str(number) in used:number+=1
        result.append(dict(id=prior['id'] if prior else 'P'+str(number), z=g['z'], top=g['top'], profiles=profiles,
                           edges=edge, closed=bool(sh.union_all([sh.LineString(e) for e in edge]).boundary.is_empty),
                           outline=list(g['roof'].exterior.coords)[:-1]))
    pack['roof_edge_version']=2
    pack['roof_edges'] = result
    pack['roof_edge_questions'] = list({(q['z'], q['top'], q['reason']): q for q in uncertain}.values())
    return result


def summary(pack):
    rings = measure(pack)
    labels = [f"{p['id']} {'主屋面' if i == 0 else '退台屋面'} {p['z']:.1f} 米，"
              f"{'一圈' if p['closed'] else '沿边（有断口）'}到 {p['top']:.1f} 米" for i, p in enumerate(rings)]
    text = '屋面边：'+('；'.join(labels)+'。已自动落，不用写；drop 可去掉。' if labels else '未量到可自动落的围护。')
    questions = pack.get('roof_edge_questions', [])
    if questions:
        text += ' 待核不落：'+'；'.join(f"{q['z']:.1f}–{q['top']:.1f} 米 {q['reason']}" for q in questions)+'。'
    return text


def side_of(a, c):
    dx, dy = c[0]-a[0], c[1]-a[1]
    # 外环已为逆时针。切角同时朝向两个面，避免遗漏八角形的四条切边。
    return {s for s, v in (('E', dy), ('W', -dy), ('S', dx), ('N', -dx))
            if v > 1e-6*math.hypot(dx, dy)}


def rules(b):
    for side, value in b.data.get('facades', {}).items():
        seen = set()
        while isinstance(value, str) and value not in seen:
            seen.add(value)
            value = b.data['facades'].get(value, [])
        for raw in [value] if isinstance(value, dict) else value if isinstance(value, list) else []:
            yield side.upper(), raw


def rooftop(b, B, regions, levels):
    """从成品露天顶板取外边；房间隔墙的分缝先合并，贴边机房再扣除。"""
    buckets = defaultdict(list)
    for r, f, _, _ in regions.values():
        if f['kind'] != 'ceiling' or r['boundary'] != 'outdoor':
            continue
        vs = r.get('polygon', f['polygon'])
        z = max(p[2] for p in vs['outer'])
        cap = [l for l in levels(f['space']) if abs(l['z']+l['height']-z) < .01]
        if not cap:
            continue
        l = max(cap, key=lambda l: l['z'])
        p = sh.Polygon([v[:2] for v in vs['outer']], [[v[:2] for v in h] for h in vs.get('holes', [])])
        buckets[round(z, 3), l['part']].append((p, l))
    roofs = []
    # 用楼层足迹识别屋檐；避免将机房贴屋面的一边和室内洞口当屋檐。
    for (z, part), values in buckets.items():
        below = sh.union_all([b.plans[l['template']]['out'] for l in b.levels
                              if l['part'] == part and abs(l['z']+l['height']-z) < .01])
        above = sh.union_all([b.plans[l['template']]['out'] for l in b.levels
                              if l['z']-.002 <= z < l['z']+l['height']-.002])
        outdoor = sh.union_all([p for p, _ in values])
        measured=[r for r in measure(getattr(b,'pack',{})) if abs(r['z']-z)<.5
                  and sh.Polygon(r['outline']).intersection(below).area>.5*min(sh.Polygon(r['outline']).area,below.area)]
        if measured:
            below=sh.union_all([sh.Polygon(r['outline']) for r in measured])
            probes=[r['z']+.31 for r in measured]
            upper=[room_shell(polygons(row)) for row in b.pack.get('outlines',[])
                   if any(row['z'][0]<=probe<row['z'][1] for probe in probes)]
            if upper:above=sh.union_all(upper)
            outdoor=below.difference(above)
        for a, c in segments(below):
            edge = sh.LineString([a, c]).intersection(outdoor.buffer(.002)).difference(above.buffer(.002))
            for u, v in lines(edge):
                roofs.append(dict(a=u, c=v, z=z, part=part, levels=[l for _, l in values], sides=side_of(a, c)))
    return roofs


def chosen(b, raw):
    from declare import selected_levels
    return selected_levels(raw.get('levels', '*'), b.levels+getattr(b, 'roof_markers', []), part=raw.get('part'))


def roof_selected(b, raw, roof):
    if raw.get('part', roof['part']) != roof['part']:
        return False
    if 'z' in raw and abs(float(raw['z'])-roof['z']) > .5:
        return False
    selected = chosen(b, raw)
    if 'z' in raw and any(l['id'] in selected for l in roof['levels']):
        return True
    return any(
        l['id'] in selected and ('part' not in raw or l['part']==raw['part']) and abs(l['z']-roof['z']) < .5
        for l in b.levels+getattr(b, 'roof_markers', []))


def nearest(B, regions, a, c, z, part=None, b=None):
    line = sh.LineString([a, c])
    hosts = []
    candidates = getattr(b,'_edge_hosts',None)
    if candidates is None:
        facades = {h['id']:h for h in B['facades']}
        candidates = {}
        for r, f, _, _ in regions.values():
            if f['kind'] != 'wall' or 'facade' not in r:
                continue
            vs = r.get('polygon', f['polygon'])['outer']
            low, high = min(v[2] for v in vs), max(v[2] for v in vs)
            fid = r['facade']
            candidates[fid,low,high] = (sh.LineString([v[:2] for v in facades[fid]['baseline']]),fid,low,high)
        candidates = list(candidates.values())
        if b is not None:b._edge_hosts=candidates
    for baseline, fid, low, high in candidates:
        distance = baseline.distance(line.centroid)
        vertical = max(low-z, z-high, 0)
        hosts.append((vertical > .3, vertical, distance, fid))
    if hosts:
        return min(hosts)[-1]
    if B['floors']:
        return B['floors'][0]['id']
    from syntax import InputError
    raise InputError('遮挡没有可用的楼面或立面宿主')


def emit(b, B, regions, raw, kind, a, c, z, side, exact=False, observed=None):
    from declare import num
    from syntax import InputError
    depth = num(raw.get('depth', .1 if kind in ('rail', 'screen') else .6))
    height = num(raw.get('height', 1.2 if kind == 'rail' else 3))
    if depth <= 0 or height <= 0:
        raise InputError('遮挡 depth、height 须大于零')
    size = math.dist(a, c)
    if size < .001:
        return
    dx, dy = (c[0]-a[0])/size, (c[1]-a[1])/size
    # 写明 wall 的竖向薄片必须就在声明线上，不能额外推出 depth。
    offset = 0 if exact or observed else depth
    def pt(p, h, d=0):
        return [round(p[0]+dy*d, 3), round(p[1]-dx*d, 3), round(h, 3)]
    if kind == 'slab':
        vs = [pt(a,z),pt(c,z),pt(c,z,depth),pt(a,z,depth)]
    elif kind == 'fin':
        vs = [pt(a,z),pt(a,z,depth),pt(a,z+height,depth),pt(a,z+height)]
    else:
        vs = [pt(a,z,offset),pt(c,z,offset),pt(c,z+height,offset),pt(a,z+height,offset)]
    signature = (kind, tuple(map(tuple, vs)))
    if signature in b._edge_emitted:
        return
    b._edge_emitted.add(signature)
    row = dict(id='H'+str(len(B['shades'])+1), kind=kind, polygon={'outer':vs},
               on=nearest(B,regions,a,c,z,b=b))
    for key in ('array', 'open_ratio', 'cavity_depth'):
        if key in raw:
            row[key] = raw[key]
    B['shades'].append(row)
    b.__dict__.setdefault('shade_purposes', {})[row['id']] = raw.get('purpose', '按立面声明的遮挡')
    b.__dict__.setdefault('shade_facades', {})[row['id']] = side
    if observed:
        b.__dict__.setdefault('edge_observed', {})[row['id']] = observed
    return row


def land(b, B, regions):
    from authoring import context
    from declare import num
    from syntax import InputError
    declarations = list(rules(b))
    if not any(any(k in raw for k in ('slab','rail','fin','screen','skin')) for _,raw in declarations) and not measure(getattr(b,'pack',{})):
        return
    floors, _, levels, match = context(b, B, regions)
    roofs = rooftop(b, B, regions, levels)
    b._edge_emitted = set()
    b._edge_hosts = None
    b.edge_observed = {}
    for side, raw in declarations:
        kinds = [k for k in ('slab','rail','fin','screen','skin') if k in raw]
        if not kinds:
            continue
        if len(kinds) != 1:
            raise InputError('每条只写一种遮挡')
        kind = kinds[0]
        start, stop = map(num, raw[kind])
        if start >= stop:
            raise InputError('遮挡范围应递增')
        if 'wall' in raw:
            a, c = raw['wall']
            length = math.dist(a, c)
            if length <= 0:
                raise InputError('遮挡 wall 线段长度须大于零')
            lo, hi = max(0,start), min(length,stop)
            if lo != start or hi != stop:
                b.review.append(f'遮挡 {side} {kind} 范围已截到 wall 线段内（0–{length:.3f} 米）')
            if hi <= lo:
                continue
            selected = chosen(b, raw)
            ls = [l for l in b.levels+getattr(b,'roof_markers',[]) if l['id'] in selected
                  and ('part' not in raw or l['part'] == raw['part'])]
            if not ls:
                continue
            z = num(raw.get('z', min(l['z'] for l in ls)))
            u = [a[k]+(c[k]-a[k])*lo/length for k in (0,1)]
            v = [a[k]+(c[k]-a[k])*hi/length for k in (0,1)]
            emit(b,B,regions,raw,kind,u,v,z,side,exact=True)
            continue
        eligible = [r for r in roofs if side in r['sides'] and roof_selected(b,raw,r)] if kind in ('rail','screen') else []
        for roof in eligible:
            cut = axis_clip(roof['a'],roof['c'],side,start,stop)
            if cut:
                emit(b,B,regions,raw,kind,*cut,roof['z'],side,exact=True)
        selected = chosen(b, raw)
        # 每个层/标高独立决定回退。某层有露天屋檐，范围没碰到它也不能落到内侧墙。
        for rid, (r,f,_,_) in regions.items():
            if f['kind'] != 'wall' or 'facade' not in r or not match(dict(raw,facade=side),rid):
                continue
            host = next(h for h in B['facades'] if h['id'] == r['facade'])
            a,c = host['baseline'][0][:2],host['baseline'][-1][:2]
            cut = axis_clip(a,c,side,start,stop)
            if not cut:
                continue
            for l in levels(f['space']):
                if l['id'] not in selected or raw.get('part',l['part']) != l['part']:
                    continue
                z = num(raw.get('z',l['z']))
                if 'z' in raw and not l['z']-.002 <= z <= l['z']+l['height']+.002:
                    continue
                if any(abs(roof['z']-z)<.5 for roof in eligible):
                    continue
                emit(b,B,regions,raw,kind,*cut,z,side)
    dropped = {v for _,raw in declarations for v in raw.get('drop',[])}
    count = 0
    for ring in measure(b.pack):
        if ring['id'] in dropped:
            continue
        emitted = False
        for profile in ring.get('profiles',[dict(top=ring['top'],edges=ring['edges'])]):
            for a,c in profile['edges']:
                sides = side_of(a,c)
                roof = min(roofs,key=lambda r:abs(r['z']-ring['z'])+sh.LineString([r['a'],r['c']]).distance(sh.LineString([a,c])),default=None)
                if not roof or abs(roof['z']-ring['z']) > .4:
                    continue
                if any(s in sides and ('rail' in raw or 'screen' in raw) and roof_selected(b,raw,roof)
                       for s,raw in declarations):
                    continue
                kind = 'rail' if profile['top']-ring['z'] <= 1.5+1e-6 else 'screen'
                row = emit(b,B,regions,dict(height=profile['top']-ring['z'],purpose=ring['id']+' 网格屋面外边围护'),
                           kind,a,c,ring['z'],next(iter(sorted(sides))),exact=True,observed=ring['id'])
                emitted |= row is not None
        count += emitted
    b.review.append(f'屋面边自动落 {count} 圈（量自三维模型；主笔同屋面同面优先，drop 可去掉）')


def axis_clip(a,c,side,start,stop):
    axis = int(side in 'EW')
    delta = c[axis]-a[axis]
    if abs(delta) < 1e-8:
        return None
    x,y = sorted(((start-a[axis])/delta,(stop-a[axis])/delta))
    lo,hi = max(0,x),min(1,y)
    if hi-lo < 1e-8:
        return None
    return [[a[k]+(c[k]-a[k])*t for k in (0,1)] for t in (lo,hi)]


def finish(b,B,M,ev,regions):
    """默认材料只据贴图明暗猜常见做法；随后仍由主笔 shade 规则覆写。"""
    from pathlib import Path
    import numpy as np
    from PIL import Image
    cache = {}
    pictures = {}
    root = Path(getattr(b,'edge_pack_dir', 'pack'))
    # declare 保存的工作目录在 drawing 的路径之外；贴图也可由 input_dir 定位。
    if not hasattr(b,'edge_pack_dir') and b.pack.get('input_dir'):
        candidate = Path(b.pack['input_dir']).parent
        if (candidate/'South.webp').is_file() or (candidate/'South.jpg').is_file():
            root = candidate
    for h in B['shades']:
        hid = h['id']
        if hid in getattr(b,'edge_observed',{}):
            ev.record(hid,'geometry',basis='observed',support='measured',refs=getattr(b,'mesh',[]),
                      note=b.edge_observed[hid]+' 量自三维模型窄环及支承屋面外边')
        side = getattr(b,'shade_facades',{}).get(hid)
        if side not in ('N','E','S','W'):
            continue
        key = side,tuple(h['polygon']['outer'][0]),tuple(h['polygon']['outer'][2])
        if key not in cache:
            name = dict(N='North',E='East',S='South',W='West')[side]
            path = next((root/(name+ext) for ext in ('.webp','.jpg') if (root/(name+ext)).is_file()),None)
            tone = 'medium'
            if path and b.pack.get('bounds'):
                axis=int(side in 'EW');vs=h['polygon']['outer']
                lo,hi=b.pack['bounds'];width=hi[axis]-lo[axis];height=hi[2]-lo[2]
                if path not in pictures:
                    with Image.open(path) as image:pictures[path]=np.asarray(image.convert('RGB'))
                pixels=pictures[path];h,w=pixels.shape[:2]
                scale=(max(h,w)-88)/max(width,height)
                x=sum(v[axis] for v in vs)/len(vs);z=sum(v[2] for v in vs)/len(vs)
                px=w/2+(1 if side in 'SE' else -1)*scale*(x-(hi[axis]+lo[axis])/2)
                py=h/2-scale*(z-(hi[2]+lo[2])/2)
                left,right=max(0,int(px)-2),min(w,int(px)+3)
                top,bottom=max(0,int(py)-2),min(h,int(py)+3)
                tile=pixels[top:bottom,left:right] if left<right and top<bottom else np.array([])
                value=float(np.median(tile)) if tile.size else 128
                tone='light' if value>175 else 'dark' if value<85 else 'medium'
            cache[key]=tone
        tone=cache[key]
        description=('浅色涂层围护' if tone=='light' else '深色金属围护' if tone=='dark' else '灰色金属围护')+'（按贴图明暗推断）'
        data=dict(category='finish' if tone=='light' else 'metal',tone=tone,description=description)
        found=next((e['id'] for e in M['entries'] if all(e.get(k)==v for k,v in data.items())),None)
        if found is None:
            found='M'+str(len(M['entries'])+1)
            M['entries'].append(dict(data,id=found))
            ev.record(found,'tone',basis='inferred',note='按立面贴图明暗，材料做法低把握')
        M['shades'][hid]=found
        ev.record(hid,'material',basis='inferred',note=description+'，低把握')
