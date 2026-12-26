"""Scoped evidence sheets. Only published geometry is drawn; no writer rationale is exported."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import re
from pathlib import Path
import sys
import time
from threading import Lock

from .__main__ import model
from . import draw, iso, inferred
import check
import declare
import paper
import prepare
import rescue
from rows import SIDES, raster
import numpy as np
import shapely as sh
from PIL import Image, ImageDraw


RULE = ('对照同范围原图、成品，按图例和短表核实；只报有原件证据的问题。允许没问题、看不清。同因合一。'
        '标高、位置差0.2米以内不算问题；净高和层高、房间面积和建筑面积不能直接比。只输出JSON：'
        '{"问题":[{"在哪":"","现在":"","应该":"","凭什么":"","大小":"大|中|小","把握":"高|中|低"}],"看不清":""}')



def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


CHECKS={'core':[14,15,16,18,22], 'units':[15,17,18,19],
        'ground':[23,27,28,29,33,34,35,36], 'upper':[27,29,30,31,32,33,36,37],
        'numbers':[2,3,4,7,8,49,50], 'roof':[11,12,35,41,42,43],
        'materials':[30,31,36,37,38], 'unpictured':[14,15,16,17,18,19,22,23]}


def requirements(kind):
    rows=json.loads(Path(__file__).with_name('inspection_checklist.json').read_text('utf8'))
    return '\n'.join(rows[n-1]['项目']+'：'+rows[n-1]['要求'] for n in CHECKS[kind])


def ordinary_groups(ops,material):
    groups=[]
    for o in ops:
        group=next((g for g in groups if g[0].actual_kind==o.actual_kind and material(g[0].ident)==material(o.ident)
                    and (min(g[0].w,g[0].h)<.1)==(min(o.w,o.h)<.1)
                    and max(abs(q.w-o.w) for q in g)<=.15+1e-8 and max(abs(q.h-o.h) for q in g)<=.15+1e-8),None)
        if group is None:groups.append([o])
        else:group.append(o)
    return groups


def opening_groups(ops,material):
    # First join adjacent pieces on each storey, then stack equal complete spans.
    curtains=[o for o in ops if o.actual_kind=='curtain'];levels={}
    for o in curtains:levels.setdefault((o.level_z,o.bottom,o.upper),[]).append(o)
    strips=[]
    for key,items in levels.items():
        runs=[]
        for o in sorted(items,key=lambda o:o.v[:,o.axis].min()):
            lo,hi=o.v[:,o.axis].min(),o.v[:,o.axis].max()
            if runs and lo<=max(v.v[:,v.axis].max() for v in runs[-1])+.08:runs[-1].append(o)
            else:runs.append([o])
        strips.extend(runs)
    grouped={}
    for run in strips:
        o=run[0];v=np.vstack([v.v for v in run]);key=(round(v[:,o.axis].min(),1),round(v[:,o.axis].max(),1),o.bottom,o.upper,round(float(v[:,1-o.axis].mean()),1))
        grouped.setdefault(key,[]).extend(run)
    return list(grouped.values())+ordinary_groups([o for o in ops if o.actual_kind!='curtain'],material)


def scoped_rows(groups,boxes,pixel,axis,floors,material):
    from collections import Counter,defaultdict
    lines=[]
    for i,group in enumerate(groups,1):
        visible=[]
        for o in group:
            uv=np.array([pixel(v[axis],v[2]) for v in o.v]);a,b=uv.min(0);A,B=uv.max(0)
            if any(min(A,x2)>max(a,x1) and min(B,y2)>max(b,y1) for x1,y1,x2,y2 in boxes):visible.append(o)
        if not visible:continue
        if group[0].actual_kind=='curtain':
            o=group[0];v=np.vstack([v.v for v in group]);levels=check.ranges(n for v in sorted(group,key=lambda v:v.level_z) for n in v.level_names)
            kind='落地玻璃' if o.bottom<=.05 and not any(getattr(v,'has_band',True) for v in group) else '幕墙'
            band='，其余是不透明层间带（深色）' if any(getattr(v,'has_band',True) for v in group) else ''
            lines.append((1,f'c{i} {kind} {v[:,axis].min():.1f}–{v[:,axis].max():.1f}米，{levels}，玻璃在层内{o.bottom:.2f}–{o.upper:.2f}米'+band))
            continue
        counts=Counter(next((j for j in reversed(range(len(floors))) if floors[j].z<=o.z+.01),0) for o in visible)
        runs=[]
        for j in sorted(counts):
            if runs and runs[-1][0]==counts[j] and runs[-1][2]==j-1:
                runs[-1][1].extend(floors[j].names);runs[-1][2]=j
            else:runs.append([counts[j],list(floors[j].names),j])
        o=visible[0];ident=draw.PREFIX.get(o.actual_kind,'w')+str(i)
        size=f'碎片，宽{o.w:.6g}米，高{o.h:.6g}米' if min(o.w,o.h)<.1 else f'{o.w:.1f}×{o.h:.1f}'
        kind={'void':'敞口','open':'敞口','glazing':'玻璃','door':'门','loading':'装卸口（可带卷帘）','shutter':'卷帘','louver':'百叶','window':'窗','curtain':'幕墙'}.get(o.actual_kind,o.actual_kind)
        if o.actual_kind=='window' and getattr(o,'bottom',1)<=.05:kind='落地玻璃'
        m=material(o.ident)
        if kind=='门' and ('卷' in m or '及' in m or '或' in m):m=''
        span=np.vstack([v.v for v in visible])[:,axis]
        extent=f' x {span.min():.1f}–{span.max():.1f}米'
        if o.actual_kind=='curtain':
            offsets=[(v.z-floors[next((j for j in reversed(range(len(floors))) if floors[j].z<=v.z+.01),0)].z,v.h) for v in visible]
            extent+=f'，每层玻璃下沿{min(a for a,h in offsets):.2f}–{max(a for a,h in offsets):.2f}，上沿{min(a+h for a,h in offsets):.2f}–{max(a+h for a,h in offsets):.2f}米；其余仅按斜线补片计不透明层间带'
        line=ident+f' {kind}'+extent+f' {size} {m}，'+ '；'.join(check.ranges(v)+f' 每层{n}个' for n,v,_ in runs)
        priority=0 if o.actual_kind in ('door','open','void') else 1 if min(o.w,o.h)<.1 else 2
        lines.append((priority,line))
    return [line for _,line in sorted(lines,key=lambda v:v[0])]


def core_areas(d):
    boxes=[z['box'] for z in d.get('zooms',[]) if len(z.get('box',[]))==4]
    focus=d.get('focus')
    if not boxes and focus:
        boxes=[focus]
    return boxes or [paper.frame(d)['box']]


def initial(run,out):
    """All drawing cores at admission, without needing a declaration or a landed product."""
    out.mkdir(parents=True,exist_ok=True)
    pack=prepare.read(run/'pack/pack.json')
    rows=[]
    def render(pair):
        i,j,d,area=pair
        path=(run/'pack'/d['file']).resolve()
        if not path.is_relative_to(run/'pack'):
            raise ValueError('图纸越界')
        with Image.open(path) as src:
            image=prepare.plot(src.convert('RGB'),paper.frame(d),area,limit=1500)
        dest=out/f'core-{i:04d}-{j:02d}.jpg'
        image.save(dest,quality=93,subsampling=0)
        return dict(path=dest.relative_to(run).as_posix(),caption=d['id']+' 原图核心放大，1米格；框 '+str(area))
    with ThreadPoolExecutor() as pool:
        rows=list(pool.map(render,[(i,j,d,a) for i,d in enumerate(pack.get('drawings',[]),1) for j,a in enumerate(core_areas(d),1)]))
    (out/'initial.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf8')
    return rows


def texture_mask(pic):
    """Only coloured or locally detailed source pixels; flat grey and sky are not evidence."""
    from scipy.ndimage import uniform_filter, binary_opening, binary_closing
    a=np.asarray(pic.convert('RGB'),dtype=float)
    gray=a.mean(2); saturation=np.ptp(a,axis=2)
    variance=np.maximum(0,uniform_filter(gray*gray,9)-uniform_filter(gray,9)**2)
    sky=(a[:,:,2]>a[:,:,0]*1.13)&(a[:,:,2]>a[:,:,1]*1.04)&(gray>155)
    valid=((variance>35)|(saturation>18))&~sky
    valid=binary_opening(valid,iterations=2)
    return binary_closing(valid,iterations=3)


def generate(run,out,code_only=False):
    from collections import Counter,defaultdict
    start=time.perf_counter();run=Path(run).resolve();out=Path(out).resolve()
    out.mkdir(parents=True,exist_ok=True);folder=run/'pack'
    pack=prepare.read(folder/'pack.json');product=prepare.read(run/'out/building.json')
    draft=prepare.read(run/'building.json');data=model(product)
    data.floors=[f for f in data.floors if f.rooms]
    if not data.floors:
        (out/'questions.json').write_text('[]',encoding='utf8')
        (out/'code-findings.json').write_text('[]',encoding='utf8')
        return []
    materials=prepare.read(run/'out/materials.json') if (run/'out/materials.json').exists() else {}
    entries={v['id']:v.get('description',v.get('category','未知')) for v in materials.get('entries',[])}
    def mat(ident):return entries.get(materials.get('openings',{}).get(ident),'未写')
    provenance=prepare.read(run/'audit/source_model.json').get('openings',[]) if (run/'audit/source_model.json').exists() else []
    source_kinds=draw.opening_sources(product,provenance,draft) if provenance else {}
    draw.enrich(data,product,materials,source_kinds)
    data.draft=draft
    qs=[];jobs=[];hidden=[];mapping=[]
    legend=draw.LEGEND
    def save_image(im,name):
        factor=min(1,1800/max(im.size))
        im=im.resize((max(1,round(im.width*factor)),max(1,round(im.height*factor))),Image.Resampling.LANCZOS)
        im.save(out/name,quality=91,subsampling=0)
    def add(ident,title,instruction,lines,images,scope,evidence):
        # Whole rows, not sliced JSON or coordinate arrays. Full evidence stays in geometry/files.
        scope.pop('check','')
        kind=('core' if 'core' in ident else 'units') if ident.startswith('plan-') else ident.split('-')[1] if '-' in ident else ident
        if kind=='detail':kind='upper'
        rule=RULE if kind!='unpictured' else RULE.replace('只报有原件证据的问题。','只报与资料矛盾或明显不合常理的问题。')
        prefix=title+'\n'+instruction+'\n'+rule+'\n核对要求：\n'+'、'.join(line.split('：')[0] for line in requirements(kind).splitlines())+'\n'
        body='\n'.join(lines)
        used=[(mid,name) for mid,name in entries.items() if len(name)>3 and name in body]
        for mid,name in sorted(used,key=lambda v:-len(v[1])):body=body.replace(name,mid)
        if ident.startswith('plan-') and 'units' in ident:prefix+='公共区之间没画墙就不该有门。\n'
        if kind in ('core','units','unpictured'):prefix+='井梯旁的小间逐间核：画着坐便器的是厕所，画着轿厢框的是电梯，按图形认，别只凭缩写猜；没写字的也不能并进走廊。\n'
        text=prefix+('材料：'+'；'.join(mid+'='+name for mid,name in used)+'\n' if used else '')+body+'\n'
        for old,new in [('；走廊门 实','；廊门实'),('/示意','/虚'),('；虚边界无','；虚无'),('平方米','㎡'),('虚边界示意门','虚门'),('circulation.general','走廊'),('每层','/层')]:text=text.replace(old,new)
        if '；虚无' in text or '；廊门实0/虚0' in text:
            text=text.replace('\n','\n表中省略项统一为：虚边界无；通走廊实门0、示意门0。\n',1).replace('；虚无','').replace('；廊门实0/虚0','')
        text=re.sub(r'(?<=\d)\.0(?=\D|$)','',text).replace(' x ',' x').replace('米 ',' ')
        if len(text)>5000:
            text=text.replace(instruction,'对照原图核错。').replace(rule,'允许没问题、看不清；标高、位置差0.2米以内不算问题；净高和层高、房间面积和建筑面积不能直接比。JSON含问题数组和看不清；问题填在哪、现在、应该、凭什么、大小(大中小)、把握(高中低)。')
            text=text.replace('、'.join(line.split('：')[0] for line in requirements(kind).splitlines()),'核范围、类型、材质。')
        qs.append(dict(id=ident,title=title,scope=scope,signature=fingerprint(evidence),text=text,
                       images=[(out/n).relative_to(run).as_posix() for n in images],
                       estimated_chars=len(text),image_count=len(images)))
    def labelled(im,title):
        canvas=Image.new('RGB',(im.width,im.height+55),'white');canvas.paste(im,(0,55))
        draw.txt(ImageDraw.Draw(canvas),(10,16),title,17)
        draw.legend(ImageDraw.Draw(canvas),(10,39),im.width-20,12)
        return canvas
    def facade_source(name):
        path=raster(folder,name)
        if not path.exists():return name,None
        with Image.open(path) as src:pic=src.convert('RGB')
        return name,(pic,texture_mask(pic))
    with ThreadPoolExecutor(max_workers=4) as source_pool:
        source_futures={name:source_pool.submit(facade_source,name) for name in SIDES}
        rescue.defaults(draft,pack);building=declare.Building(draft,pack)
    data.building=building
    by_drawing=defaultdict(list);unpictured=[]
    for level in building.levels:
        c=building.plans[level['template']]['c']
        label=level.get('label') or level['id']
        if not any(label in f.names or abs(f.z-level['z'])<.05 for f in data.floors):continue
        if c:
            f=min([f for f in data.floors if label in f.names] or data.floors,key=lambda f:abs(f.z-level['z']))
            by_drawing[c['drawing']].append((level,c,f))
        else:
            mapping.append(label+'：无该层原平面')
            f=min([f for f in data.floors if label in f.names] or data.floors,key=lambda f:abs(f.z-level['z']))
            if f not in unpictured:unpictured.append(f)
    pictured={n for rows in by_drawing.values() for _,_,f in rows for n in f.names}
    if code_only:
        for rows in by_drawing.values():
            for _,c,f in rows:f.review_inverse=np.linalg.inv(c['to_world'])
        (out/'code-findings.json').write_text(json.dumps(inferred.code_issues(data,pictured),ensure_ascii=False,indent=2),encoding='utf8')
        (out/'questions.json').write_text('[]',encoding='utf8')
        return []
    for index,drawing in enumerate(pack.get('drawings',[]),1):
        rows=by_drawing.get(drawing['id'],[])
        if not rows:continue
        # Representative with most referencing floors; height-only copies are a single place.
        grouped=defaultdict(list)
        for l,c,f in rows:grouped[l['template']].append((l,c,f))
        key=max(grouped,key=lambda k:len(grouped[k]));_,c,f=grouped[key][0]
        inv=np.linalg.inv(c['to_world']);sheet=paper.frame(drawing)
        for _,_,floor in rows:floor.review_inverse=inv
        with Image.open(folder/drawing['file']) as src:source=src.convert('RGB')
        descriptions=[];variants=defaultdict(list)
        for group in grouped.values():
            g=group[0][2]
            shape=fingerprint(sorted((r.code,sh.normalize(sh.set_precision(r.p,.05)).wkb_hex) for r in g.rooms))
            variants[shape].extend(group)
        for group in variants.values():
            g=group[0][2];levels=check.ranges(l.get('label') or l['id'] for l,_,_ in group)
            names=','.join(sorted({l['template'] for l,_,_ in group}))
            area=sum(r.p.area for r in g.rooms)
            descriptions.append(f'{names} {levels}：同形合并，{area:.1f}平方米，{len(g.rooms)}间；比代表层面积差{area-sum(r.p.area for r in f.rooms):.1f}平方米')
        mapping.append(drawing['id']+'：'+ '；'.join(descriptions))
        room_rows=[]
        for i,r in sorted(enumerate(f.rooms,1),key=lambda v:not v[1].code.startswith(('stair.','shaft.','service.','plant.'))):
            x,y,X,Y=r.p.bounds
            room_rows.append(f'r{i} {r.label} {X-x:.1f}×{Y-y:.1f}，'+check.ranges(l.get('label') or l['id'] for l,_,_ in rows))
        room_rows=draw.plan_rows(f)+inferred.routes(f)[0]
        regions={r['id']:face for face in product['faces'] for r in face['regions']}
        # Actual voids/doors are supplied graphically, including interior virtual boundaries.
        openings=[o for o in product['openings'] if min(p[2] for p in o['polygon']['outer'])<=f.z+f.h
                  and max(p[2] for p in o['polygon']['outer'])>=f.z]
        plan_crops={};plan_lock=Lock()
        def render_plan(name,area,cache=plan_crops,lock=plan_lock,source=source,sheet=sheet,inv=inv,f=f,openings=openings,variants=variants):
            sx,sy,sX,sY=sheet['box'];ax,ay,aX,aY=area
            if (aX-ax)>.8*(sX-sx) and (aY-ay)>.8*(sY-sy):area=sheet['box']
            key=tuple(area)
            with lock:
                if key not in cache:cache[key]=prepare.plot(source,sheet,area,limit=1440)
                original=cache[key]
            over=original.copy();pen=ImageDraw.Draw(over)
            x,y,X,Y=area;k=1350/max(X-x,Y-y)
            def px(points):return (np.asarray(paper.project(inv,points))-[x,Y])*[k,-k]+45
            for j,r in enumerate(f.rooms,1):
                pass # Boundaries are drawn once after all room labels.
                at=px(r.p.representative_point().coords)[0]+[20,14]
                if 0<at[0]<over.width and 0<at[1]<over.height:draw.txt(pen,at,f'r{j}',17,'#9c1020',stroke=1)
            draw.boundaries(pen,f,px)
            draw.plan_links(pen,f,px)
            for variant in variants.values():
                g=variant[0][2]
                if g is f:continue
                outline=sh.union_all([r.p for r in g.rooms])
                draw.outline(pen,outline,px,'#218d56',2)
            # Separate original and overlay retain the same frame and scale.
            save_image(labelled(original,name+' 原图'),name+'-source.jpg')
            save_image(labelled(over,name+' 叠图'),name+'-overlay.jpg')
        boxes=core_areas(drawing)
        core=sh.union_all([sh.box(*a) for a in boxes]).bounds
        areas=[('core',list(core),'逐个核井梯、厕所和机房，核漏重及上下贯通。')]
        x,y,X,Y=sheet['box']
        if max(X-x,Y-y)>60:
            axis=0 if X-x>Y-y else 1;middle=(sheet['box'][axis]+sheet['box'][axis+2])/2
            a=list(sheet['box']);b=a.copy();a[axis+2]=middle;b[axis]=middle
            areas.extend([('units-a',a,'核单元编号、虚实边界、门边和走廊到户。'),('units-b',b,'核另一半单元、虚实边界和走廊到户。')])
        else:areas.append(('units',sheet['box'],'核全部单元编号、虚实边界、门边和走廊到户。'))
        for kind,area,instruction in areas:
            ident=f'plan-{index}-{kind}'
            relevant=room_rows
            add(ident,drawing['id']+' '+kind,instruction,descriptions+relevant,
                [ident+'-source.jpg',ident+'-overlay.jpg'],dict(plan=drawing['id'],levels=[l.get('label') or l['id'] for l,_,_ in rows],check='14–19、23、25、44–47'),
                [descriptions,[(r.code,sh.to_geojson(r.p)) for _,_,g in rows for r in g.rooms],openings])
            jobs.append(lambda n=ident,a=area,fn=render_plan:fn(n,a))
    facade_sources={name:future.result()[1] for name,future in source_futures.items()}
    surface=[];ground_images=[];level_views=[]
    for name in SIDES:
        path=raster(folder,name)
        if not path.exists():hidden.append(name+'：看不到');continue
        pic,mask=facade_sources[name]
        _,axis,_,scale,pixel=prepare.camera(pack['bounds'],name,max(pic.size))
        lo,hi=np.array(pack['bounds']);side=name[0]
        ground=next((f for f in data.floors if f.z+f.h>lo[2]),data.floors[0]);top=ground.z+ground.h+1
        ops=[o for o in data.ops if o.normal@prepare.SIDES[name][:2]>.2]
        def source_box(z0,z1,pixel=pixel,mask=mask,pic=pic):
            ys=sorted((int(pixel(0,z0)[1]),int(pixel(0,z1)[1])));t=max(0,ys[0]);b=min(pic.height,ys[1])
            if b<=t:return None
            from scipy.ndimage import uniform_filter1d
            local=mask[t:b].copy()
            columns=uniform_filter1d(local.mean(0),max(3,round(scale*.8)))>.15
            local &= columns[None,:]
            yy,xx=np.where(local)
            if len(xx)<max(80,(b-t)*pic.width*.04) or len(np.unique(xx))<scale*.8:return None
            return [max(0,int(xx.min())-3),max(t,int(yy.min())+t-3),min(pic.width,int(xx.max())+4),min(b,int(yy.max())+t+4)]
        def render_elev(filename,box,pic=pic,ops=ops,pixel=pixel,axis=axis,mask=mask,labels=None,name=name):
            original=pic.crop(box)
            if '-ground' in filename:
                original=original.resize((original.width*2,original.height*2),Image.Resampling.LANCZOS);box=[v*2 for v in box];base_pixel=pixel
                pixel=lambda x,z:np.array(base_pixel(x,z))*2
            over=original.copy();draw.facade_extras(over,data,pixel,axis,box,prepare.SIDES[name][:2]);pen=ImageDraw.Draw(over);marked=set()
            for i,o in enumerate(ops,1):
                pts=draw.points([(pixel(v[axis],v[2])[0]-box[0],pixel(v[axis],v[2])[1]-box[1]) for v in o.v])
                color=draw.COLORS.get(o.kind,'#008b99')
                if o.kind in ('open','void'):draw.dashed(pen,pts+pts[:1],color,2)
                else:pen.line(pts+pts[:1],color,2)
                if pts and o.ident not in marked and 0<=pts[0][0]<over.width and 0<=pts[0][1]<over.height:
                    label=(labels or {}).get(o.ident,('d' if o.kind=='door' else 'w')+str(i))
                    center=np.mean(pts,axis=0)
                    if label not in marked:draw.txt(pen,tuple(center),label,15,color,stroke=1);marked.add(label)
            for f in data.floors:
                y=pixel(0,f.z)[1]-box[1]
                if 0<y<over.height:
                    pen.line((0,y,over.width,y),'#39cd33',1)
            # The camera uses the same world X/Y as facade from/to; W/N are mirrored, not rebased.
            ground_sheet='-ground' in filename
            step=1 if ground_sheet else 5;every=2 if ground_sheet else 5
            for im in (original,over):
                ruler=ImageDraw.Draw(im)
                for value in range(math.ceil(pack['bounds'][0][axis]),math.floor(pack['bounds'][1][axis])+1):
                    x=pixel(value,0)[0]-box[0]
                    if 0<=x<im.width and value%step==0:
                        ruler.line((x,0,x,im.height),'#72b4b9',1)
                        if value%every==0:draw.txt(ruler,(x,im.height-13),str(value),15,'#003745',stroke=1)
                for f in data.floors:
                    for dz in range(math.ceil(f.h)):
                        if not ground_sheet and dz%2:continue
                        if dz and f.h-dz<.35:continue
                        y=pixel(0,f.z+dz)[1]-box[1]
                        if 0<=y<im.height:
                            ruler.line((0,y,9,y),'#168322',2)
                            draw.txt(ruler,(12,y+8),f.name+f'+{dz}m',12,'#168322',stroke=1)
            # Original and overlay in one vertically paired sheet; long narrow strips stay readable.
            if '-upper' in filename:
                w,h=original.size
                board=Image.new('RGB',(w*2+12,h+55),'white')
                board.paste(original,(0,55));board.paste(over,(w+12,55))
                pen=ImageDraw.Draw(board)
                draw.txt(pen,(8,16),filename+' 左原图 / 右叠图',17)
                draw.legend(pen,(8,37),board.width-16,13)
                save_image(board,filename+'.jpg');return
            w,h=original.size
            board=Image.new('RGB',(w,h*2+80),'white');board.paste(original,(0,40));board.paste(over,(0,h+80))
            draw.txt(ImageDraw.Draw(board),(8,18),filename+' 原图 / 下叠图',16)
            draw.legend(ImageDraw.Draw(board),(8,h+55),w-16,13)
            save_image(board,filename+'.jpg')
        full_box=source_box(lo[2],hi[2])
        if full_box:level_views.append((side,pic,full_box,pixel))
        groups=opening_groups(ops,mat)
        labels={o.ident:draw.PREFIX.get(items[0].actual_kind,'w')+str(i) for i,items in enumerate(groups,1) for o in items}
        for tag,z0,z1 in [('ground',lo[2],top),('upper',top,hi[2])]:
            box=source_box(z0,z1)
            if box is None:
                if tag=='ground':hidden.append(side+' 首层：这面看不到')
                continue
            # Split only for physical readability, never create a question per repetitive grid.
            chunks=[]
            if tag=='ground':
                span=35*scale;count=max(1,math.ceil((box[2]-box[0])/span))
                for i in range(count):
                    a=box.copy();a[0]=round(box[0]+i*(box[2]-box[0])/count);a[2]=round(box[0]+(i+1)*(box[2]-box[0])/count)
                    local=mask[a[1]:a[3],a[0]:a[2]]
                    if local.mean()>=.5:chunks.append(a)
            else:
                # About 20px/metre; at most two vertical sections of the whole textured facade.
                count=2 if (box[3]-box[1])/scale*20>1450 else 1
                for i in range(count):
                    a=box.copy();a[1]=round(box[1]+i*(box[3]-box[1])/count);a[3]=round(box[1]+(i+1)*(box[3]-box[1])/count)
                    if mask[a[1]:a[3],a[0]:a[2]].mean()>=.5:chunks.append(a)
            if not chunks and tag=='ground':hidden.append(side+' 首层：这面看不到')
            # More than three ground strips are kept in one readable contact sheet per pair.
            for offset in range(0,len(chunks),3):
                group=chunks[offset:offset+3];ident=f'{side}-{tag}'+(f'-{offset}' if offset else '')
                images=[]
                for j,a in enumerate(group):
                    fn=ident+f'-{j}';images.append(fn+'.jpg');jobs.append(lambda fn=fn,a=a,render=render_elev,labels=labels:render(fn,a,labels=labels))
                add(ident,side+('首层' if tag=='ground' else '上部整面'),
                    '逐排核漏、多、漂移、楼板切窗、幕墙边及换料；只核有贴图处。',scoped_rows(groups,group,pixel,axis,data.floors,mat)+draw.shade_rows(data,side,group,pixel,axis),images,
                    dict(side=side,area=[float(lo[axis]),float(z0),float(hi[axis]),float(z1)],check='27–33、36–39'),
                    [(o.actual_kind,o.v.tolist(),mat(o.ident)) for o in ops if o.z<z1 and o.z+o.h>z0])
                surface.extend(images)
                if tag=='ground':ground_images.extend(images)
        # Rank actual source-edge displacement and slab/window intersections; no tiling of repeated grids.
        gray=np.asarray(pic.convert('L'),dtype=float);candidates=[]
        for o in ops:
            if o.kind not in ('window','glazing') or o.z<top:continue
            uv=np.asarray([pixel(v[axis],v[2]) for v in o.v]);a,b=uv.min(0);A,B=uv.max(0)
            x,y,X,Y=max(0,int(a)),max(0,int(b)),min(pic.width,int(A)+1),min(pic.height,int(B)+1)
            if X-x<5 or Y-y<5 or mask[y:Y,x:X].mean()<.3:continue
            radius=max(4,round(scale*.8));left=max(1,x-radius);right=min(pic.width-1,x+radius)
            profile=np.abs(np.diff(gray[y:Y,left:right],axis=1)).mean(0)
            if not len(profile) or profile.max()<6:continue
            score=abs(left+int(profile.argmax())-x)/radius
            if any(o.z+.2<f.z<o.z+o.h-.2 for f in data.floors):score+=1
            if score<.6:continue
            cx,cy=(x+X)/2,(y+Y)/2;w=min(pic.width,scale*22);h=min(pic.height,scale*12)
            crop=[max(0,int(cx-w/2)),max(0,int(cy-h/2)),min(pic.width,int(cx+w/2)),min(pic.height,int(cy+h/2))]
            if mask[crop[1]:crop[3],crop[0]:crop[2]].mean()>.3:candidates.append((score,crop))
        if candidates:
            crops=[]
            for _,crop in sorted(candidates,reverse=True):
                if all(abs(crop[0]-b[0])+abs(crop[1]-b[1])>scale*10 for b in crops):crops.append(crop)
                if len(crops)==2:break
            ident=side+'-detail';images=[]
            for j,crop in enumerate(crops):
                fn=ident+str(j);images.append(fn+'.jpg');jobs.append(lambda fn=fn,crop=crop,render=render_elev,labels=labels:render(fn,crop,labels=labels))
            add(ident,side+' 面疑点近看','代码按贴图边缘偏差和楼板相交挑图；逐个核实，允许没问题，不把候选当结论。',
                scoped_rows(groups,crops,pixel,axis,data.floors,mat)+draw.shade_rows(data,side,crops,pixel,axis),images,dict(side=side,area=[float(lo[axis]),float(top),float(hi[axis]),float(hi[2])],check='3、27、30、31、36、37'),
                [(o.actual_kind,o.v.tolist(),mat(o.ident)) for o in ops])
    # Three cross-image questions replace the old repeated global prompts.
    iso_available=(folder/'texture.json.gz').exists()
    if iso_available:
        iso.mesh(folder);jobs.append(lambda:iso.render(data,folder,out,size=500));jobs.append(lambda:iso.render(data,folder,out,size=500,roof=True))
    if pack.get('outlines'):jobs.append(lambda:draw.shape(data,pack['outlines'],out))
    # Cross questions use the already scoped images instead of dumping product geometry.
    overview_names=['iso.jpg'] if iso_available else surface[:1]
    if not overview_names and qs:overview_names=qs[0]['images'][:1];overview_names=[Path(n).name for n in overview_names]
    if not overview_names:
        blank=Image.new('RGB',(1500,450),'white');draw.txt(ImageDraw.Draw(blank),(20,30),'未提供可配准图像，仅核文字要求；图像事项回答看不清',24);save_image(blank,'unavailable.jpg');overview_names=['unavailable.jpg']
    level_groups=defaultdict(list)
    for f in data.floors:
        through=sum(r.code.startswith(('shaft.','stair.')) and r.end-r.z>f.h+.01 for r in f.rooms)
        level_groups[round(f.h,3),len(f.rooms),through].append(f.name)
    layer_lines=[check.ranges(v)+f'：层高{h:.3f}米，{n}间，其中{t}个贯通井梯' for (h,n,t),v in level_groups.items()]
    low=min(f.z for f in data.floors);high=max(r.end for r in data.rooms);summed=sum(f.h for f in data.floors)
    layer_lines.insert(0,f'成品总高{high-low:.3f}米（底{low:.3f}至顶{high:.3f}），{len(product["spaces"])}个空间（贯通的只算一次），逐层房间会重复计入贯通井梯。层高按成品原精度合计{summed:.3f}米；逐层只取一位小数再相加会累积舍入误差。')
    for a,b in zip(data.floors,data.floors[1:]):
        gap=b.z-(a.z+a.h)
        if abs(gap)>.01:layer_lines.append(f'{a.name}层顶{a.z+a.h:.2f}至{b.name}层底{b.z:.2f}：间隔{gap:.2f}米（并排分部重叠另计）')
    roof=max(f.z+f.h for f in data.floors)
    if abs(high-roof)>.01:layer_lines.append(f'层表最高顶{roof:.2f}至空间最高顶{high:.2f}：{high-roof:.2f}米')
    said=[r.get('id','')+' '+r.get('text','') for r in pack.get('said',[])]
    add('numbers','层和数','核层数、摆向入口、原话明数、图名适用层；不同高度的重复层合并核。',
        said+hidden+layer_lines+mapping,(['levels-board.jpg'] if level_views else overview_names[:1])+(['titles-board.jpg'] if pack.get('drawings') else [])+(['entries-board.jpg'] if ground_images else []),dict(global_scope=True,kind='numbers',check='2–9、44–51'),[mapping,layer_lines,said,product.get('site')])
    shape_images=(['roof-iso.jpg','iso.jpg'] if iso_available else overview_names[:1])
    if pack.get('outlines'):shape_images=shape_images[:2]+['shape.jpg']
    if iso_available or pack.get('outlines'):
        add('roof','外形和顶部','核切角、退台、梯头、机房、屋面用途；露天设备和围屏是否误当房间。露台、屋面外圈不到一层高的矮墙是女儿墙，楼层外形只按墙内主体算，不因这一截报切角或退台。',
        [f'{r.name} {r.label} 标高{r.z:g}–{r.end:g}米，{r.p.bounds[2]-r.p.bounds[0]:.1f}×{r.p.bounds[3]-r.p.bounds[1]:.1f}米' for r in data.rooms if r.end>=max(f.z for f in data.floors)]+draw.shade_rows(data)+draw.roof_rows(data),
        shape_images,dict(roof=True,check='11–14、21–23、41–43'),[[a,b,sh.to_geojson(p)] for a,b,p in data.bands])
    material_lines=inferred.materials(product,materials,entries,source_kinds)
    if iso_available:
        jobs.append(lambda:inferred.material_board(data,folder,pack,out,save_image))
        add('materials','材质和玻璃','对照四面原图与材料图，核米数、楼层、材质及占比。',
        material_lines,['materials-board.jpg'],dict(global_scope=True,kind='materials',check='30–40'),materials)
    missing_groups=inferred.grouped(unpictured)
    if missing_groups:
        images=[f'unpictured-{i+1}.jpg' for i in range(len(inferred.selected(missing_groups)))]
        instruction=('这些层没有平面，推断可有多解，说得通就不报。只查：大门进来能否走到电梯和楼梯，不穿过停车、店铺、机房；'
                     '楼梯首层能否出去；停车区的车能否开出去，坡道写起止层；标准层井梯管井落点不变；内部有没有毫无依据地细分。'
                     '朝外敞开、其余几面封闭的装卸位是正常做法，里面不通车不算问题。'
                     '开口是玻璃、卷帘还是门由立面那几题判，这里不判。')
        add('unpictured','没图的层',instruction,[line for f,names in missing_groups for line in [check.ranges(names)+f'：{len(f.rooms)}间']+draw.plan_rows(f)+inferred.routes(f)[0]],images,
            dict(levels=[n for _,names in missing_groups for n in names]),
            [[names,[(r.code,sh.to_geojson(r.p)) for r in f.rooms]] for f,names in missing_groups]+[product['openings']])
    # Rare many-sheet archives: keep every original drawing represented, merge adjacent plan tasks first.
    while len(qs)>28:
        index=next((i for i,q in enumerate(qs[:-1]) if q['id'].startswith('plan-') and qs[i+1]['scope'].get('plan')==q['scope'].get('plan')),None)
        if index is None:raise ValueError('题数超过28，需重新组织原图')
        a,b=qs[index:index+2];a['text']=a['text']+'\n'+b['text'];a['images']=(a['images'][:1]+b['images'][-2:])[:3];a['signature']=fingerprint([a['signature'],b['signature']]);qs.pop(index+1)
    with ThreadPoolExecutor(max_workers=8) as pool:list(pool.map(lambda fn:fn(),jobs))
    if missing_groups:inferred.render(missing_groups,data,folder,pack,out,save_image)
    def contact(panels,name):
        cols=2;rows=max(1,math.ceil(len(panels)/cols));board=Image.new('RGB',(1500,rows*320),'white')
        for i,(title,im) in enumerate(panels):
            im=im.copy();im.thumbnail((740,285));x=(i%cols)*750;y=(i//cols)*320
            board.paste(im,(x,y+32));draw.txt(ImageDraw.Draw(board),(x+5,y+16),title,17)
        save_image(board,name)
    if level_views:
        board=Image.new('RGB',(1500,1450),'white');n=len(level_views)
        for i,(side,pic,box,pixel) in enumerate(level_views):
            crop=pic.crop(box);crop.thumbnail((1500//n-15,1350));x=i*(1500//n);board.paste(crop,(x,65));pen=ImageDraw.Draw(board)
            draw.txt(pen,(x+4,25),side,23);k=crop.height/(box[3]-box[1])
            for f in data.floors:
                y=65+(pixel(0,f.z)[1]-box[1])*k
                if 65<=y<65+crop.height:pen.line((x,y,x+crop.width,y),'#31b620',1);draw.txt(pen,(x+2,y+7),f.name,12,'#168322',stroke=1)
        save_image(board,'levels-board.jpg')
    if pack.get('drawings'):
        panels=[]
        for d in pack['drawings']:
            name=pack.get('reading',{}).get(d.get('image'),{}).get('title') or d['file']
            with Image.open(folder/name) as im:panels.append((d['id']+' 图名/原页',im.convert('RGB')))
        contact(panels,'titles-board.jpg')
    if ground_images:
        panels=[]
        for name in ground_images:
            with Image.open(out/name) as im:panels.append((name,im.convert('RGB')))
        contact(panels,'entries-board.jpg')
    # Report declared segment exceptions separately when they have not landed.
    for q in qs:
        side=q['scope'].get('side')
        if not side:continue
        area=q['scope'].get('area',[-1e9,-1e9,1e9,1e9]);axis=int(side in 'EW')
        for row in building.rows.get(side,[]):
            if 'glass_z' not in row:continue
            for f in data.floors:
                if not set(f.names)&set(row.get('selected',[])) or f.z>=area[3] or f.z+f.h<=area[1]:continue
                x,X=row.get('from',-1e9),row.get('to',1e9)
                ops=[o for o in data.ops if o.kind=='curtain' and abs(o.level_z-f.z)<.01 and o.normal@prepare.SIDES[next(n for n in SIDES if n.startswith(side))][:2]>.2 and min(o.v[:,axis].max(),X)>max(o.v[:,axis].min(),x)+.1]
                if not ops:continue
                lo=min(o.bottom for o in ops);hi=max(o.upper for o in ops);a,b=row['glass_z']
                if max(abs(a-lo),abs(b-hi))>.2:
                    q['text']+=f'分段核实：{side} {f.name} {x:g}–{X:g}米，声明玻璃{a:.2f}–{b:.2f}米；成品开口实际{lo:.2f}–{hi:.2f}米，尚不一致；叠图按成品绘制。\n'
    for q in qs:q.update(estimated_chars=len(q['text']),image_count=len(q['images']))
    (out/'code-findings.json').write_text(json.dumps(inferred.code_issues(data,pictured),ensure_ascii=False,indent=2),encoding='utf8')
    (out/'questions.json').write_text(json.dumps(qs,ensure_ascii=False,indent=2),encoding='utf8')
    (out/'timing.json').write_text(json.dumps(dict(seconds=round(time.perf_counter()-start,3),questions=len(qs),total_chars=sum(q['estimated_chars'] for q in qs))),encoding='utf8')
    return qs


if __name__=='__main__':
    if '--initial' in sys.argv:initial(Path.cwd(),Path(sys.argv[1]))
    else:generate(Path.cwd(),Path(sys.argv[1]),code_only='--code' in sys.argv)
