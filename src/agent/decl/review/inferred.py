"""Evidence for floors without a registered source plan; no inferred corrections."""
from collections import defaultdict
import math
import numpy as np
import shapely as sh
from PIL import Image, ImageDraw
from . import draw
import check
import prepare


def places(lines):
    """一条里可能并了几处：三部电梯同缺一扇门算三处。"""
    return sum(max(1,line.partition('；定位：')[2].count('横向')) for line in lines)


def grouped(floors):
    rows={}
    for f in floors:
        key=tuple(sorted((r.code,sh.normalize(sh.set_precision(r.p,.05)).wkb_hex) for r in f.rooms))
        if key not in rows:rows[key]=[f,[]]
        rows[key][1].extend(f.names)
    return list(rows.values())


def selected(groups):
    if len(groups)<=3:return groups
    chosen=[min(groups,key=lambda g:abs(g[0].z))]
    while len(chosen)<3:
        candidates=[g for g in groups if all(g is not c for c in chosen)]
        chosen.append(max(candidates,key=lambda g:min(abs(len(g[0].rooms)-len(c[0].rooms))+abs(g[0].z-c[0].z)*.01 for c in chosen)))
    return chosen

def render(groups,data,folder,pack,out,save):
    for page,(f,names) in enumerate(selected(groups),1):
        board=Image.new('RGB',(1800,1500),'white');pen=ImageDraw.Draw(board)
        bounds=sh.union_all([r.p for r in f.rooms]).bounds
        x,y,X,Y=bounds;swap=Y-y>X-x
        rect=(65,85,1735,1035)
        base=draw.project((y,x,Y,X) if swap else bounds,rect)
        def proj(pts):
            p=np.asarray(pts);return base(p[...,::-1] if swap else p)
        draw.txt(pen,(25,25),'没图的层 '+check.ranges(names)+'；长边横放，坐标为世界米数',22)
        draw.layout(board,f,proj,rect)
        for axis,lo,hi in [(0,x,X),(1,y,Y)]:
            for v in range(math.ceil(lo),math.floor(hi)+1):
                a=[x,y];b=[X,Y];a[axis]=b[axis]=v;pts=draw.points(proj([a,b]));pen.line(pts,'#c6dddf',1)
                if v%5==0:draw.txt(pen,pts[0],str(v),12,stroke=1)
        draw.boundaries(pen,f,proj);draw.plan_links(pen,f,proj)
        draw.txt(pen,(25,1080),draw.LEGEND,15)
        # A ground facade along the plan's horizontal world axis shares its scale.
        sides=('East','West') if swap else ('South','North')
        for row,side in enumerate(sides):
            path=__import__('rows').raster(folder,side)
            if not path.exists():continue
            with Image.open(path) as src:pic=src.convert('RGB')
            _,axis,_,scale,pixel=prepare.camera(pack['bounds'],side,max(pic.size))
            lo,hi=(y,Y) if swap else (x,X);left,right=sorted((pixel(lo,0)[0],pixel(hi,0)[0]));top,bottom=sorted((pixel(0,f.z+f.h)[1],pixel(0,f.z)[1]))
            crop=pic.crop((int(left),int(top),int(right),int(bottom)))
            width=abs(proj([[x,y],[X,Y]])[1][0]-proj([[x,y],[X,Y]])[0][0]);height=max(1,round(crop.height*width/max(1,crop.width)))
            crop=crop.resize((max(1,round(width)),height))
            if side in ('West','North'):crop=crop.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            board.paste(crop,(65,1130+row*160));draw.txt(pen,(25,1115+row*160),side+' 原图（同尺）',14)
        save(board,f'unpictured-{page}.jpg')


def routes(f):
    graph=defaultdict(set);names={r.ident:'r'+str(i) for i,r in enumerate(f.rooms,1)}
    for o in f.links:
        if o.kind not in ('door','open'):continue
        if len(o.pair)==2:
            a,b=o.pair;graph[a].add(b);graph[b].add(a)
    for rid,(region,face) in f.data.regions.items():
        if not region.get('open') or region.get('adjacent') not in f.data.regions:continue
        a=face.get('space');b=f.data.regions[region['adjacent']][1].get('space')
        if a in names and b in names:graph[a].add(b);graph[b].add(a)
    starts=[o.pair[0] for o in f.links if o.kind=='door' and len(o.pair)==1]
    targets={r.ident for r in f.rooms if r.code=='shaft.lift' or r.code.startswith('stair.')}
    lines=[];bad=[]
    allowed={r.ident for r in f.rooms if r.code.startswith(('circulation.','stair.','shaft.'))}
    for start in dict.fromkeys(starts):
        todo=[(start,[start])];seen={start};paths=[]
        for at,path in todo:
            if at in targets:paths.append(path)
            for nxt in (graph[at]&allowed)-seen:
                seen.add(nxt);todo.append((nxt,path+[nxt]))
        safe=[p for p in paths if set(p)<=allowed]
        lines.append('大门→'+names.get(start,start)+'；到井梯：'+('；'.join('→'.join(names.get(s,s) for s in p) for p in safe) or '无独立人行路线'))
        if start in allowed and targets and not safe:bad.append(start)
    return lines,bad,graph

def car_trapped(f):
    """停车、装卸房间沿敞边、敞口、卷帘和 2.2 米以上的门，开不到室外的。走廊、大堂不能当车道。"""
    cars={r.ident:r for r in f.rooms if r.code.startswith('parking.')}
    graph=defaultdict(set);reach=set()
    for o in f.links:
        if o.kind not in ('door','open','void','loading','shutter') or sh.LineString(o.line).length<2.2:continue
        if len(o.pair)==1:reach|=set(o.pair)&cars.keys()
        elif len(o.pair)==2:a,b=o.pair;graph[a].add(b);graph[b].add(a)
    for region,face in f.data.regions.values():
        if region.get('open') and region.get('adjacent') in f.data.regions:
            a,b=face.get('space'),f.data.regions[region['adjacent']][1].get('space');graph[a].add(b);graph[b].add(a)
    todo=list(reach)
    while todo:
        for n in (graph[todo.pop()]&cars.keys())-reach:reach.add(n);todo.append(n)
    return [r for i,r in cars.items() if i not in reach]


def lifts_lost(f):
    """从室外沿走廊、大堂、停车装卸走不到的电梯。"""
    way={r.ident for r in f.rooms if r.code.startswith(('circulation.','parking.'))};graph=defaultdict(set);reach=set()
    for o in f.links:
        if o.kind not in ('door','open','void','loading','shutter'):continue
        if len(o.pair)==1:reach|=set(o.pair)&way
        elif len(o.pair)==2:a,b=o.pair;graph[a].add(b);graph[b].add(a)
    for region,face in f.data.regions.values():
        if region.get('open') and region.get('adjacent') in f.data.regions:
            a,b=face.get('space'),f.data.regions[region['adjacent']][1].get('space');graph[a].add(b);graph[b].add(a)
    todo=list(reach)
    while todo:
        for n in (graph[todo.pop()]&way)-reach:reach.add(n);todo.append(n)
    return [r for r in f.rooms if r.code=='shaft.lift' and graph[r.ident] and not graph[r.ident]&reach] if reach else []


def code_issues(data,pictured):
    import re
    import paper
    import shapely.ops
    from authoring import selected_levels
    buckets=defaultdict(list);shafts={}
    def place(f,r):
        p=paper.geometry(f.review_inverse,r.p) if hasattr(f,'review_inverse') else r.p
        x,y,X,Y=p.bounds
        name=r.name.removeprefix(f.name+' ')
        return f'{f.name} {name} 横向{x:.1f}–{X:.1f}米、纵向{y:.1f}–{Y:.1f}米'
    def roof(f):
        return any(re.match(r'^(RF|ROOF|MR|PH|机房|屋面|屋顶)',n,re.I) for n in f.names) or all(r.code.startswith(('plant.','stair.','shaft.')) for r in f.rooms)
    ground=next((f for f in data.floors if f.z>=0),data.floors[0])
    _,bad,links=routes(ground)
    halls={r.ident for r in ground.rooms if r.code.startswith('circulation.')}
    shops={r.ident for r in ground.rooms if r.code.startswith(('retail.','office.','dining.','kitchen.','plant.','storage.','hotel.','residential.'))}
    for r in ground.rooms:
        if r.ident in bad:buckets['入口'].append(place(ground,r))
        if r.code.startswith('stair.') and links[r.ident]&shops and not links[r.ident]&halls and not any(o.kind in ('door','open') and list(o.pair)==[r.ident] for o in ground.links):
            buckets['楼梯出口'].append(place(ground,r))
    if not set(ground.names)&set(pictured):
        for r in car_trapped(ground):buckets['停车库开不进车'].append(place(ground,r))
        for r in lifts_lost(ground):buckets['大门走不到电梯'].append(place(ground,r))
    b=getattr(data,'building',None)
    if b and hasattr(b,'pack'):
        import streets
        buckets['图纸放反了']+=streets.turned(b)
    for f in data.floors:
        if roof(f):continue
        for r in f.rooms:
            if r.code!='shaft.lift' and not r.code.startswith('stair.'):continue
            if f.z<0 and not any(not v.code.startswith(('shaft.','stair.')) for v in f.rooms):continue
            core_key=None
            if b:
                cores=[(name,q,origin) for name,(role,q,origin) in b.cores.items() if role=='shaft.lift' and q.intersection(r.p).area/max(.01,r.p.area)>.8]
                if cores:
                    name,q,origin=cores[0];core_key='core:'+name;spec=b.plans[origin].get('specs',{}).get(b.aliases.get((origin,name),name),{})
                    level=next((l for l in b.levels if abs(l['z']-f.z)<.05),None)
                    if level:
                        template=level.get('template',origin)
                        spec=dict(spec,**b.plans.get(template,{}).get('specs',{}).get(b.aliases.get((template,name),name),{}))
                    if 'stops' in spec and level and level['id'] not in selected_levels(','.join(spec['stops']),b.levels,part=level['part']):continue
            key=core_key or sh.normalize(sh.set_precision(r.p,.01)).wkb_hex
            rec=shafts.setdefault(key,dict(name=re.sub(r'^\S+\s+','',r.name),missing=[],present=[],place=place(f,r),stair=r.code.startswith('stair.'),hall=''))
            has_door=any(o.kind=='door' and r.ident in o.pair for o in f.links)
            if has_door and 'seat' not in rec:
                rec['seat']=next(sh.LineString(o.line).interpolate(.5,normalized=True) for o in f.links if o.kind=='door' and r.ident in o.pair)
            if not has_door:rec.setdefault('bare',(f,r))
            if f is ground and rec['stair'] and not has_door and not any(o.kind=='open' and r.ident in o.pair for o in f.links):rec['exit']=True
            if not has_door and not rec['missing']:rec['place']=place(f,r)
            if not has_door and not rec['hall']:
                below={u.ident for g in data.floors if g.z<f.z-.1 for u in g.rooms}
                hall=next((v for v in f.rooms if v.ident in below and v.code.startswith(('circulation.','retail.','parking.')) and v.p.boundary.intersection(r.p.boundary).length>.5),None)
                if hall is not None:rec['hall']=f'{f.names[0]} 这里是 {hall.name} 挑空的上半截，井梯口悬空；让挑空范围退到井梯口 2 米以外，留出这层的走道，或不跨这层'
            rec['present' if has_door else 'missing'].extend(f.names)
    partial=defaultdict(list);empty=defaultdict(list)
    for rec in shafts.values():
        if not rec['missing']:continue
        if rec['stair'] and not rec['hall'] and not rec.get('exit'):continue
        if rec['stair'] and not rec['hall']:rec.update(missing=ground.names)
        if 'seat' in rec and not rec['hall']:
            f,r=rec['bare'];pt=rec['seat']
            near=min((v for v in f.rooms if v.ident!=r.ident and not v.code.startswith('shaft.')),key=lambda v:v.p.distance(pt),default=None)
            if near is not None and near.p.distance(pt)<.6:
                at=paper.geometry(f.review_inverse,pt) if hasattr(f,'review_inverse') else pt
                rec['place']+=f'，别层的门在({at.x:.1f},{at.y:.1f})，这层那里是 {near.name.removeprefix(f.name+" ")}'
        target=partial if rec['present'] or rec['stair'] else empty
        target[tuple(rec['missing']),tuple(rec['present'])].append(rec)
    for kind,items in [('电梯局部缺门',partial),('电梯全程无门',empty)]:
        for (missing,present),records in items.items():
            names='、'.join(v['name'] for v in records)
            detail=names+'：'+check.ranges(missing)+('没有门' if any(v['stair'] for v in records) else '没有电梯门')+('；'+next(v['hall'] for v in records if v['hall']) if any(v['hall'] for v in records) else '')+('（'+check.ranges(present)+'有门）' if present else '；是管井或不停靠的井就改用途，要停就补门')
            buckets[kind].append(detail+'；定位：'+'；'.join(v['place'] for v in records))
    for f in data.floors:
        if roof(f):continue
        _,_,graph=routes(f);codes={r.ident:r for r in f.rooms}
        for r in f.rooms:
            near=[codes[v] for v in graph[r.ident] if v in codes and not codes[v].code.startswith('shaft.')]
            if r.code.startswith('stair.') and near and all(v.code.startswith(('service.','plant.','storage.')) for v in near):
                buckets['楼梯门开错'].append(place(f,r)+'，只通到 '+'、'.join(sorted({re.sub(r' \d+$','',v.name.removeprefix(f.name+' ')) for v in near})))
    for f in data.floors:
        if not set(f.names)&pictured:continue
        _,_,graph=routes(f);hall={r.ident for r in f.rooms if r.code.startswith('circulation.')}
        for r in f.rooms:
            if not r.code.startswith(('office.','retail.','residential.','hotel.')):continue
            doors=[o for o in f.links if o.kind=='door' and r.ident in o.pair]
            virtual=any(r.p.boundary.intersection(v).length>.05 for v in f.virtual)
            if not doors and not graph[r.ident]&hall:buckets['单元无入口'].append(place(f,r))
            elif virtual and not doors:buckets['缺示意门'].append(place(f,r))
            elif doors and not graph[r.ident]&hall and not any(len(o.pair)==1 for o in doors):
                units={v.ident for v in f.rooms if v.code.startswith(('office.','retail.','residential.','hotel.'))}
                wrong=[o for o in doors if set(o.pair)-{r.ident} and (set(o.pair)-{r.ident})<=units]
                corridors=[v for v in f.rooms if v.ident in hall]
                if wrong and corridors:
                    o=wrong[0];line=sh.LineString(o.line);point=line.interpolate(.5,normalized=True)
                    corridor=min(corridors,key=lambda v:v.p.boundary.distance(point));near=sh.ops.nearest_points(point,corridor.p.boundary)[1]
                    inv=getattr(f,'review_inverse',None)
                    if inv is not None:point=paper.geometry(inv,point);near=paper.geometry(inv,near)
                    x,y=point.coords[0];u,v=near.coords[0]
                    bare=lambda v:v.name.removeprefix(f.name+' ')
                    neighbors='、'.join(map(bare,(v for v in f.rooms if v.ident in set(o.pair)-{r.ident})))
                    buckets['单元无入口'].append(f'{f.name} {bare(r)} 门在({x:.1f},{y:.1f})，通到{neighbors}，没通公共区；最近{bare(corridor)}边界在({u:.1f},{v:.1f})，差{point.distance(near):.1f}米')

    for kind in ('单元无入口','缺示意门','楼梯门开错'):
        grouped=defaultdict(list)
        for line in buckets[kind]:
            floor,tail=line.split(' ',1)
            grouped[tail].append(floor)
        buckets[kind]=[check.ranges(levels)+' '+tail for tail,levels in grouped.items()]
    issues=[]
    expected={'图纸放反了':'照街名改 up；没有图的楼层，房间跟着井梯重摆。另有更硬的依据就保留，写进 frame.why','大门走不到电梯':'从大门沿大堂、走廊要能走到每部电梯门前，不穿店铺、仓库；同一排电梯的门朝同一边','停车库开不进车':'停车、装卸要能开到室外：和有车口的车库敞开相通，或在外墙开 2.5 米以上的车口；本来就开不进去的，改成仓库、机房等合适用途','楼梯门开错':'楼梯门前的过道单独画成前室或走廊，别并进厕所、机房','入口':'提供避开停车、店铺、机房、仓库的人行井梯路线','楼梯出口':'楼梯首层接大堂、走廊或直接对外，不穿过店铺和机房','电梯局部缺门':'为实际停靠层补电梯门','电梯全程无门':'核对井用途及停靠层，要停靠就补门','单元无入口':'设置门或通走廊的虚边界','缺示意门':'在虚边界标示意门'}
    for kind,details in buckets.items():
        if not details:continue
        unique=list(dict.fromkeys(details));summary=unique[0].split('；定位：')[-1].split('；')[0]+(f'等{len(unique)}处' if len(unique)>1 else '')
        issues.append(dict(在哪=summary,现在=kind+'；明细：'+'；'.join(unique),应该=expected[kind],凭什么='成品门宿主与虚边界连接逐项计数，已排除屋面、机房及不停靠层；共'+str(len(unique))+'组',处数=places(unique),大小='中' if kind in ('缺示意门','楼梯出口') else '大',把握='高'))
    return issues


def material_board(data,folder,pack,out,save):
    from PIL import ImageColor
    entries={e['id']:e['description'] for e in data.materials.get('entries',[])}
    import colorsys
    colors={mid:tuple(round(c*255) for c in colorsys.hsv_to_rgb((i*.61803398875)%1,.38,.82)) for i,mid in enumerate(entries)}
    board=Image.new('RGB',(1800,1600),'white');pen=ImageDraw.Draw(board)
    for row,side in enumerate(('South','North','East','West')):
        path=__import__('rows').raster(folder,side)
        if not path.exists():continue
        with Image.open(path) as src:pic=src.convert('RGB')
        _,axis,_,_,pixel=prepare.camera(pack['bounds'],side,max(pic.size));over=Image.new('RGB',pic.size,'white');d=ImageDraw.Draw(over)
        def paint(poly,mid):d.polygon(draw.points([pixel(v[axis],v[2]) for v in poly['outer']]),colors.get(mid,'#eeeeee'))
        facades={v['id']:v for v in data.product['facades']};visible_regions=set()
        for rid,(r,f) in data.regions.items():
            if f['kind']!='wall' or r.get('facade') not in facades:continue
            a,b=np.array(facades[r['facade']]['baseline']);n=np.array([b[1]-a[1],a[0]-b[0]])
            if n@prepare.SIDES[side][:2]<=0:continue
            visible_regions.add(rid)
            assigned=data.materials.get('regions',{}).get(rid,{})
            paint(r.get('polygon',f['polygon']),assigned.get('exterior',assigned.get('body')))
        for p in data.patches:
            if p['region'] in visible_regions:paint(p['polygon'],p['entry'])
        for o in data.ops:
            if o.normal@prepare.SIDES[side][:2]>.2:paint({'outer':o.v},data.materials.get('openings',{}).get(o.ident))
        for col,im in enumerate((pic,over)):
            im.thumbnail((430,640));board.paste(im,((row%2)*900+col*450,(row//2)*700+35))
        draw.txt(pen,((row%2)*900+10,(row//2)*700+15),side+' 原图 / 成品材料',15)
    for i,(mid,name) in enumerate(entries.items()):
        x=(i%4)*450;y=1450+(i//4)*32;pen.rectangle((x,y,x+20,y+20),colors[mid]);draw.txt(pen,(x+25,y+10),mid+' '+name,13)
    save(board,'materials-board.jpg')


def materials(product,materials,entries,source_kinds=None):
    source_kinds=source_kinds or {}
    """Net projected material areas, with openings and patches taking precedence."""
    spaces={s['id']:s for s in product['spaces']};parts={p['id']:p['name'] for p in product.get('parts',[])}
    floors={f['id']:f for f in product['floors'] if 'id' in f};levels={l['id']:l['z'] for l in product['levels']}
    facades={f['id']:f for f in product['facades']};holes=defaultdict(list);patches=defaultdict(list);groups=defaultdict(list)
    for o in product['openings']:
        for rid in o['regions']:holes[rid].append(o)
    for p in materials.get('patches',[]):
        if p.get('slot')=='exterior':patches[p['region']].append(p)
    for face in product['faces']:
        if face['kind']!='wall':continue
        space=spaces.get(face.get('space'),{})
        part='、'.join(dict.fromkeys(parts.get(floors[f].get('part'),'主体') for f in space.get('floors',[]) if f in floors)) or '主体'
        for r in face['regions']:
            if r.get('boundary')!='outdoor' or r.get('facade') not in facades:continue
            a,b=np.array(facades[r['facade']]['baseline']);n=np.array([b[1]-a[1],a[0]-b[0]])
            side=max(prepare.SIDES,key=lambda s:n@prepare.SIDES[s][:2]);axis=int(side[0] in 'EW')
            def poly(row):
                v=np.array(row['outer']);return sh.make_valid(sh.Polygon(v[:,[axis,2]],[np.array(h)[:,[axis,2]] for h in row.get('holes',[])]))
            region=poly(r.get('polygon',face['polygon']))
            if region.area<1e-8:continue
            openings=[(o,poly(o['polygon']).intersection(region)) for o in holes[r['id']]]
            cuts=[(p,poly(p['polygon']).intersection(region)) for p in patches[r['id']]]
            assigned=materials.get('regions',{}).get(r['id'],{});mid=assigned.get('exterior',assigned.get('body'))
            base=region.difference(sh.union_all([p for _,p in openings]+[p for _,p in cuts]))
            groups[part,side,mid].append(base)
            for p,shape in cuts:groups[part,side,p['entry']].append(shape.difference(sh.union_all([q for _,q in openings])))
            for o,shape in openings:
                mid=materials.get('openings',{}).get(o['id'])
                if source_kinds.get(o['id'])=='loading':mid='@loading'
                elif o['kind'] in ('open','void'):mid='@open'
                groups[part,side,mid].append(shape)
    merged={key:sh.union_all(shapes) for key,shapes in groups.items()};totals=defaultdict(float)
    for (part,side,mid),p in merged.items():totals[part,side]+=p.area
    lines=[];small=defaultdict(list)
    for (part,side,mid),p in sorted(merged.items(),key=lambda v:str(v[0])):
        if p.is_empty or p.area<.001:continue
        percent=100*p.area/max(.01,totals[part,side]);name=entries.get(mid,{'@open':'敞口（开着，看到的是里面）','@loading':'装卸口（可带卷帘）'}.get(mid,'未写饰面'))
        if percent<1:small[part,side].append((name,percent));continue
        spans=[]
        for a,b in sorted((g.bounds[0],g.bounds[2]) for g in sh.get_parts(p) if not g.is_empty):
            if spans and a<=spans[-1][1]+.05:spans[-1][1]=max(spans[-1][1],b)
            else:spans.append([a,b])
        labels=[f['label'] for f in product['floors'] if levels[f['level']]<p.bounds[3]-.01 and levels[f['level']]+f['height']>p.bounds[1]+.01 and parts.get(f.get('part'),'主体') in part]
        lines.append(f'{part} {side[0]}面 {name}：'+ '、'.join(f'{a:.1f}–{b:.1f}' for a,b in spans)+'米，'+check.ranges(labels)+f'，占{percent:.1f}%')
    for (part,side),items in sorted(small.items()):lines.append(f'{part} {side[0]}面 零星（各不足1%）：'+ '、'.join(n for n,p in items)+f'，合计{sum(p for n,p in items):.1f}%')
    return ['面积为外立面净投影占比，补片及洞口优先；米数为该材料横向投影范围。']+lines
