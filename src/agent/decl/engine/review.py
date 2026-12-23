"""Audit the compiled geometry and draw the actual post-snap and post-cut apertures."""
import overlay
import re,math
from pathlib import Path
import numpy as np
from rows import raster
import shapely as sh
from PIL import Image,ImageDraw,ImageFont
import prepare,check
from syntax import total
from declare import ids,lines,role_name
from facade import SIDES

def room_counts(target,roles,must,path='counts.rooms',role=None):
    """An explicit floor or use restricts the comparison to that group."""
    if isinstance(target,dict):
        for key,value in target.items():
            if re.fullmatch(r'(?:G|[FB]?\d+F?)(?:[-,](?:G|[FB]?\d+F?))*',key,re.I):
                selected=list(ids(key))
                for k in selected:
                    room_counts(value,{k:roles.get(k,[])},must,path+'.'+k,role)
            else:
                try: group=role_name(key)
                except ValueError: group=role
                room_counts(value,roles,must,path+'.'+key,group)
        return
    wanted=total(target)
    if wanted is None: return
    by_floor={}
    for k,uses in roles.items():
        rooms=sum(v not in ('stairwell','corridor','shaft','lobby') for v in uses)
        by_floor[k]=(uses.count(role),) if role else (rooms,uses.count('office'))
    numbers=list(zip(*by_floor.values()))
    labels=[role] if role else ['房间','办公单元']
    details=[]
    for label,seq in zip(labels,numbers):
        if wanted==sum(seq) or wanted in seq: return
        groups={}
        for k,n in zip(by_floor,seq): groups.setdefault(n,[]).append(k)
        details.append(f'{label}合计 {sum(seq)}，每层 '+ '、'.join(check.ranges(v)+f' {n}' for n,v in groups.items()))
    must.append(f'{path} 写了 {wanted}，'+'；'.join(details)+'，请核对分区或数量')

def audit(b,m,root):
    must,review=b.errors,b.review
    if not getattr(b,'verified_model',False) and m['source_model_sha256']!=check._digest({k:v for k,v in m.items() if k!='source_model_sha256'}):
        must.append('源模型摘要不匹配，请重新构建')
    starts={(name,l['z']) for name,scope in b.scope.items() for i,l in enumerate(b.levels)
            if l['id'] in scope and (not i or b.levels[i-1]['id'] not in scope)}
    extensions={l['owners'][s]+':'+s for l in b.levels for s,r in l['layout']['cells'].items() if r.get('over')}
    levels=check.level_data(m,must,review,{sid for l in b.levels for sid in l.get('isolated',[])},starts,extensions)
    import vertical
    vertical.inspect(b,m)
    if b.pack['mesh_frame']:
        height=b.pack['bounds'][1][2]
        top=max(s['z_floor']+s['height'] for s in m['spaces'])
        if abs(height-top)>max(3,height*.06): review.append(f'楼顶 {top:.2f}m，网格 {height:.2f}m，请核层高和屋顶')
        ground=next((l for l in b.levels if l['id']=='G'),None)
        street=b.pack.get('street',{})
        if ground:
            for side,obs in street.items():
                if abs(ground['z']-obs['z_m'])>.5:
                    review.append(f"{side} 面街面候选 {obs['z_m']:g}m，首层 {ground['z']:g}m，请核门槛、坡道和底座")
        hits=check.compare(levels,[(*r['z'],prepare.polygon(r)) for r in b.pack['outlines']],must)
        for h in hits:
            if h['width']<1.5 or h['part'].area<5: continue
            if sum(v['side']==h['side'] and v['ids']==h['ids'] and abs(v['depth']-h['depth'])<.35 for v in hits)>=3: continue
            review.append(f"{check.ranges(h['ids'])} {check.SIDE[h['side']]}{h['label']} {check.point(h['part'])} 深{h['depth']:.1f}m")
    floors=[l for l in b.levels if check.numbered(l['id'])]
    counts=b.counts
    # 旧 counts 是模型自报，只有独立资料中的数才作为硬约束。

    facts=b.pack.get('facts',{})
    roles={l['id']:[s['role'] for s in l['layout']['template']['spaces']] for l in floors}
    for key,value in counts.items():
        if key.startswith('units '):
            room_counts({key.split()[1]:value},roles,review,'counts.units','office')
    b.legacy_quantities=[]
    def verify(key,a,z,what,scope=None):
        if z is None or a==z:return
        # 发布前统一与已展开、已核过的条目比对，避免同一资料重复报错。
        where=check.ranges(scope or roles) or '全楼'
        b.legacy_quantities.append((what,z,f'{where} {key}，材料读到 {z}，现在 {a}。调整模型，或把该数写入 facts 并在 conflicts 说明取舍'))
    for key in ('floors','rooms'):
        n=sum(sum(r not in ('stairwell','corridor','shaft','lobby') for r in v) for v in roles.values())
        for src in (facts,counts):
            target=src.get(key,src.get('room_count') if key=='rooms' else None)
            if key=='rooms' and src is counts:
                room_counts(target,roles,review)
                continue
            if src is counts:
                if total(target) is not None and total(target)!=len(floors):review.append(f'counts 层数 {total(target)}，实际编号层 {len(floors)}')
                continue
            if total(target) is not None: verify('地上层数' if key=='floors' else '房间数',len(floors) if key=='floors' else n,total(target),key)
    verify('办公层数',sum('office' in v for v in roles.values()),facts.get('office_floors'),'floors')
    for label,n in facts.items():
        if label.startswith('units '):
            by_number={}
            for k in ids(label.split()[1]):
                by_number.setdefault(roles.get(k,[]).count('office'),[]).append(k)
            for actual,group in by_number.items():verify('每层办公单元',actual,n,'rooms',group)
    parking=facts.get('parking',facts.get('parking_spaces'))
    value=counts.get('parking')
    per=sum(total(l['parking']) or 0 for l in b.levels)
    if parking is not None:
        if isinstance(parking,dict) and isinstance(value,dict):
            def amounts(v,key):
                if isinstance(v,list): return sum(amounts(x,key) for x in v)
                if not isinstance(v,dict): return 0
                if key in v: return total(v[key]) or 0
                return sum(amounts(x,key) for x in v.values())
            if any(amounts(value,key) for key in parking):
                for key,v in parking.items(): verify('车位 '+key,amounts(value,key),total(v),'parking')
        verify('车位数',total(value) if total(value) is not None else per,total(parking),'parking',[l['id'] for l in b.levels])
    if per and total(value) is not None and per!=total(value):review.append(f'各层车位合计 {per}，counts 为 {total(value)}')
    if (per or total(value)) and not any(role_name(cell['role'])=='interior parking' or cell['role'].startswith('parking.') for l in b.levels for cell in l['layout']['cells'].values()):
        review.append('有车位数但没有停车区，请核对 parking 用途')
    if not floors: return
    g=floors[0]
    def kind(l,o):
        oid=l['owners'][o['space']]+':door:'+o['id']
        return b.aperture_details.get(oid,{}).get('kind',o['kind'])
    external=[o for o in g['opens'] if kind(g,o) in ('door','open') and o['other_space'] is None]
    if not external:
        review.append('首层没有对外门，请按入口位置在 facades 加 door 和 height')
    import orientation
    orientation.audit(b)
    report=[]
    for s,name in SIDES.items():
        mark='mesh: '+name+' '
        def matches(o): return any(mark in v or 'inference: '+name+' ' in v for v in o['source_refs'])
        report.append(check.SIDE[name]+str(sum(matches(o) for o in external)))
        absent=[l['id'] for l in floors if not any(kind(l,o) in ('window','louver') and matches(o) for o in l['opens'])
                and not any(r['kind']=='blank' and l['id'] in r['selected'] for r in b.rows[s])]
        absent=[k for k in absent if k!='G']
        if absent: review.append(f'{s} {check.ranges(absent)} 未交代窗，请看贴图，确认无窗可写 blank')
    review.insert(0,'首层对外门或开敞段 '+' '.join(report)+'，请核对入口和车道')
    samples={}
    for k,p in b.plans.items():
        if not p['c']: continue
        v=next((l['layout'] for l in b.levels if l['template']==k),None)
        if not v: continue
        edges=[seg for r in v['cells'].values() for seg in lines(r['p'])]
        errors=[]

        strokes=p['c'].get('strokes',p['c']['walls'])
        for d,x,a,z in strokes:
            offsets=[abs(u-x) for axis,u,i,j in edges if d==axis and min(z,j)-max(a,i)>=.5*(z-a)]
            dist=min(offsets,default=999)
            if dist<.55: errors.append(round(dist,4))
        import hints
        key=p['c']['file'],tuple(np.array(p['c']['affine']).flat)
        if key not in samples:samples[key]=hints.ink_sampler(root/p['c']['file'],p['c']['affine'])
        sample=samples[key]
        details=[r['p'] for r in v['cells'].values() if r['role'] in ('stair','stairwell','stairs','toilet','restroom')]
        # Scans with faint ink or larger registration error often have a
        # second exterior line. Do not rank it as an interior partition.
        margin=1.1 if 'strokes' in p['c'] or p['c'].get('residual_m',[0,0])[1]>.6 else .65
        missing,extra=hints.compare(strokes,edges,p['out'],sample,details,margin)
        if p.get('transform') is not None:
            import paper
            inv=np.linalg.inv(p['transform'])
            for item in [*missing,*extra]:
                a,z=paper.project(inv,np.reshape(item['box'],(2,2)))
                item['box']=np.round([*np.minimum(a,z),*np.maximum(a,z)],1).tolist()
        b.stats['walls'][k]=dict(offsets=errors,strokes=len(strokes),missing=missing,extra=extra)
        for label,items in [('图上疑有墙','missing'),('模型墙少图线','extra')]:
            if b.stats['walls'][k][items]:
                review.insert(0,k+' '+label+' '+'，'.join(map(hints.describe,b.stats['walls'][k][items])))


def floor_scene(l):
    import paper
    from declare import TYPES,CAT
    p=l['layout']['plan']
    c=p.get('basis') or p['c']
    if c and 'sheet' not in c:c=None
    if c:c={k:c[k] for k in ('sheet','file','to_world','drawing','up')}
    inv=np.linalg.inv(c['to_world']) if c and 'to_world' in c else np.eye(3)
    out=paper.geometry(inv,p['out'])
    data=dict(c=c,box=list(out.bounds),level=l['id'],edges=[],cells=[],template=l['template'])
    if c:
        # 外挑的门廊、首层车道同样留在图幅内。
        data['box']=list(overlay.union(out,sh.box(*c['sheet']['box'])).bounds)
    for name,r in l['layout']['cells'].items():
        g=paper.geometry(inv,r['p'])
        data['edges'].extend(check.segments(g))
        code=r['role']
        t=TYPES.get(code,TYPES.get(CAT['old_codes'].get(role_name(code)),{}))
        title=t.get('zh',name)
        data['cells'].append(dict(label=title,core=r['core'],shape=sh.geometry.mapping(g),name=name))
    data['doors']=[paper.project(inv,[o['p1'],o['p2']]) for o in l['opens'] if o['kind']=='door']
    return data

def scene(b):
    if not b.levels:return {}
    key=lambda l:(bool(l['layout']['plan']['c']),
                  sum(v['template']==l['template'] for v in b.levels)*len(l['layout']['cells']),
                  len(l['layout']['cells']))
    primary=max(b.levels,key=key)
    r=floor_scene(primary)
    r['apertures']={s:[] for s in SIDES}
    if r['c'] and b.pack.get('bounds'):
        # 标准层可能比裙楼短，两端仍要看得到首层车道口。
        import paper
        inv=np.linalg.inv(r['c']['to_world'])
        bounds=b.pack['bounds']
        extra=paper.geometry(inv,sh.box(*bounds[0][:2],*bounds[1][:2]))
        r['box']=list(sh.box(*r['box']).union(extra).bounds)
    r['details']=[]
    seen=set()
    for v in sorted(b.levels,key=key,reverse=True):
        layout=v['layout']
        identity=b.data['levels'][v['index']]['plan']
        if identity not in seen and any(cell['core'] for cell in layout['cells'].values()):
            seen.add(identity)
            r['details'].append(dict(floor_scene(v),own=bool(layout['plan']['c'])))
        for o in v['opens']:
            if o['other_space'] is not None:continue
            side=o['source_refs'][0].split()[1][0]
            j=int(side in 'EW')
            detail=b.aperture_details.get(v['owners'][o['space']]+':door:'+o['id'],{})
            r['apertures'][side].append([o['p1'][j],o['p2'][j],*[v['z']+z for z in o['z']],detail.get('kind',o['kind'])])
    # 借其他模板坐标的层没有自己的平面原图，避免同一张图反复铺在对照板上。
    drawings=set()
    details=[]
    for item in r['details']:
        key=(item['c'] or {}).get('drawing')
        if key and key in drawings and not item['own']:continue
        drawings.add(key)
        details.append(item)
    r['details']=details
    return r

from functools import cache

@cache
def chinese(size):
    for name in ('msyh.ttc','simhei.ttf','NotoSansCJK-Regular.ttc','simsun.ttc'):
        try:return ImageFont.truetype(name,size)
        except OSError:pass
    return ImageFont.load_default(size)

def sides(root,im,r,box,scale):
    import paper
    from PIL import ImageOps
    c=r.get('c')
    inv=np.linalg.inv(c['to_world']) if c and 'to_world' in c else np.eye(3)
    x,y,X,Y=box
    pad=64
    im=ImageOps.expand(im,pad,'white')
    w,h=im.size
    pen=ImageDraw.Draw(im)
    names='NESW'
    corners=[(w/2,17),(w-16,h/2),(w/2,h-17),(16,h/2)]
    # 世界法向通过逆矩阵映回纸面。旧稿也始终正读。
    for i,side in enumerate(names):
        normal=inv[:2,:2]@[(0,1),(1,0),(0,-1),(-1,0)][i]
        j=int(np.argmax([normal[1],normal[0],-normal[1],-normal[0]]))
        pen.text(corners[j],side,anchor='mm',font=ImageFont.load_default(25),fill='#154575')
        if not r.get('ground'):continue
        for row in r.get('ground',[]):
            if row['side']!=side:continue
            axis=int(side in 'EW')
            a,b=row['extent']
            pt=np.array([[v,0][::1-2*axis] for v in (a,b)])
            u=paper.project(inv,pt)
            vertical=j%2
            lo,hi=sorted(p[vertical] for p in u)
            lo=max(lo,[x,y][vertical])
            hi=min(hi,[X,Y][vertical])
            if lo>=hi:continue
            line=[35,w-35,h-35,35][j]
            def point(v,offset=0):
                pos=pad+45+((Y-v) if vertical else (v-x))*scale
                return (line+offset,pos) if vertical else (pos,line+offset)
            color='#b94300' if row['default']=='待认' else '#bb1543'
            pen.line([point(lo),point(hi)],fill=color,width=6)
            pen.text(point((lo+hi)/2,[15,-15,-15,15][j]),row['id']+('?' if row['default']=='待认' else ''),anchor='mm',font=ImageFont.load_default(15),fill=color)
    pen.text((8,5),r['level']+' '+(c or {}).get('drawing',''),font=chinese(18),fill='#163852')
    return im

def plan(root,r,box=None):
    box=box or r['box']
    x,y,X,Y=box
    scale=1370/max(X-x,Y-y)
    c=r.get('c')
    if c:
        with Image.open(root/c['file']) as original:
            im=prepare.plot(original,c.get('sheet',c),box)
    else:
        im=Image.new('RGB',(round((X-x)*scale)+90,round((Y-y)*scale)+90),'white')
        prepare.grid(im,box,scale)
    draw=ImageDraw.Draw(im,'RGBA')
    for seg in r['edges']:
        draw.line([(45+(a-x)*scale,45+(Y-z)*scale) for a,z in seg],fill=(0,70,255,160),width=3)
    for seg in r.get('doors',[]):
        draw.line([(45+(a-x)*scale,45+(Y-z)*scale) for a,z in seg],fill='#00ae60',width=6)
    return sides(root,im,r,box,scale)

CORE='core.png'

def core_board(root,records,file):
    # 分离的核心筒分别放大，不把两组之间的整层空白塞进裁框。
    pairs=[]
    pages,centres={},{}
    # 没有原图的层只能看出一片空白，占掉清晰度，有图时只放有图的层。
    for r in [r for r in records if r['c']] or records:
        c=r['c']
        cells=[(sh.geometry.shape(v['shape']),v) for v in r['cells']]
        clusters=overlay.union_all([g.buffer(3,quad_segs=4) for g,v in cells if v['core']])
        src=None
        for cluster in sh.get_parts(clusters):
            x,y,X,Y=cluster.bounds
            box=[x,y,X,Y]
            # 小井组无需放大到整页宽，保持图纸可读的像素密度，原图每层只解码一次。
            span=max(X-x,Y-y)
            size=min(1350,max(600,round(48*span)))
            scale=size/span
            if c:
                if src is None:
                    path=root/c['file']
                    if path not in pages:
                        if len(pages)>1:pages.pop(next(iter(pages)))
                        with Image.open(path) as page:pages[path]=page.convert('RGB')
                    src=pages[path]
                left=prepare.plot(src,c['sheet'],box,limit=size+90)
            else:
                left=Image.new('RGB',(round((X-x)*scale)+90,round((Y-y)*scale)+90),'white')
                prepare.grid(left,box,scale)
            right=left.copy()
            draw=ImageDraw.Draw(right,'RGBA')
            frame=sh.box(*box)
            for g,v in cells:
                if not g.intersects(frame):continue
                q=overlay.intersection(g,frame)
                if q.area<=.02:continue
                color='#b83123' if v['core'] else '#004bad'
                for a,b in check.segments(g):
                    draw.line([(45+(u-x)*scale,45+(Y-z)*scale) for u,z in (a,b)],fill=color,width=3)
                q=max((part for part in sh.get_parts(q) if part.area),key=lambda p:p.area)
                if q.wkb not in centres:centres[q.wkb]=sh.maximum_inscribed_circle(q,tolerance=.05).coords[0]
                a,b=centres[q.wkb]
                label=v['label']
                font=chinese(int(np.clip((q.bounds[2]-q.bounds[0])*scale/(len(label)+1),13,24)))
                draw.text((45+(a-x)*scale,45+(Y-b)*scale),label,font=font,anchor='mm',fill=color,stroke_width=2,stroke_fill='white')
            title=r['template']+' / '+r['level']+'   '+((c or {}).get('drawing','无原图')+'   '+(c or {}).get('up','N')+' ↑')
            pairs.append((left,right,title))
    if not pairs:
        file.unlink(missing_ok=True)
        return
    width=max(a.width for a,b,t in pairs)
    board=Image.new('RGB',(width*2+12,sum(a.height+44 for a,b,t in pairs)),'#edf3f8')
    pen=ImageDraw.Draw(board)
    y=0
    for a,b,title in pairs:
        for i,im in enumerate((a,b)):
            x=i*(width+12)
            pen.text((x+16,y+5),title+('  原图' if not i else '  用途和边界'),font=chinese(23),fill='#163852')
            board.paste(im,(x+(width-im.width)//2,y+40))
        y+=a.height+44
    board.save(file,compress_level=1)

def elevation(root,bounds,r,s,zoom=None):
    name=SIDES[s]
    base=root/(name+'.jpg')

    im=None
    if zoom and (root/'pack.json').exists():
        pack=prepare.read(root/'pack.json')
        path=Path(pack.get('mesh_path') or Path(pack.get('input_dir',root.parent/'run'))/'assets/input.glb')
        frame=pack.get('mesh_frame')
        if frame and path.is_file():
            mesh=prepare.MeshObservation(path)
            if mesh.mesh_sha256!=frame['mesh_sha256']: raise ValueError('GLB 已变，请重新备料')
            # 直接重投局部原贴图。输出与整面图沿用同一坐标变换。
            x,y,X,Y=zoom
            axis=int(s in 'EW')
            bounds=np.array(bounds,float)
            bounds[:,axis]=[x,X]
            bounds[:,2]=[y,Y]
            ppm=min(1500/(X-x),3600/(Y-y))
            im=prepare.render(mesh,frame,bounds,name,root,limit=88+round(ppm*max(X-x,Y-y)))
    if im is None and not zoom and raster(root,name).exists():
        from elevation import reduced
        with Image.open(raster(root,name)) as src:im=prepare.ruler(reduced(src.convert('RGB')),bounds,name)
    if im is None and base.exists(): im=Image.open(raster(root,name) if zoom else base).convert('RGB')
    if im is None:
        size=prepare.camera(bounds,name,1600)[2]
        im=Image.new('RGB',size,'#dedede')
        ImageDraw.Draw(im).text((10,12),name+' - no mesh texture',fill='black',font=ImageFont.load_default(size=19))
    _,axis,size,scale,pixel=prepare.camera(bounds,name,max(im.size))
    draw=ImageDraw.Draw(im)
    for a,b,z,Z,kind in r['apertures'][s]:
        x,y=pixel(a,Z)
        X,Y=pixel(b,z)
        draw.rectangle((min(x,X),y,max(x,X),Y),outline={'window':'#ff1d31','louver':'#b142f5','open':'#00c496'}.get(kind,'#ffc500'),width=2)
    if zoom:
        x,y,X,Y=zoom
        a,t=pixel(x,Y)
        c,u=pixel(X,y)
        factor=min(1500/max(1,abs(a-c)),3600/max(1,u-t))
        width,height=max(1,round(abs(a-c)*factor)),max(1,round((u-t)*factor))
        pic=Image.new('RGB',(width+90,height+90),'white')
        part=im.crop((min(a,c),t,max(a,c),u)).resize((width,height))
        if s in 'NW': part=part.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        pic.paste(part,(45,45))
        prepare.grid(pic,zoom,scale*factor)
        return pic
    return im

def pictures(ws,pack,r):
    root=ws/'pack'
    if (root/'rows.json').is_file():
        r=dict(r,ground=ground_rows(root))
    plan(root,r).save(ws/'plan.png',compress_level=1)
    board=Image.new('RGB',(2000,1800),'white')
    for i,s in enumerate('SNEW'):
        im=elevation(root,pack['bounds'],r,s)
        im.thumbnail((995,895))
        board.paste(im,(i%2*1000+(1000-im.width)//2,i//2*900))
    board.save(ws/'facades.jpg',quality=94,subsampling=0)
    core_board(root,r.get('details',[]),ws/CORE)

def ground_rows(root):
    return [a for a in prepare.read(root/'rows.json') if a.get('default') and 'extent' in a]

def look(ws,s,coords):
    scene=ws/'audit/scene.json'
    root=ws/'pack'
    meta=root/'pack.json'
    pack=prepare.read(meta) if meta.exists() else {}
    current=scene.exists() and (not meta.exists() or scene.stat().st_mtime>=meta.stat().st_mtime)
    r=prepare.read(scene) if current else {}
    if s.lower()=='plan':
        if not r:
            if not pack.get('drawings'): raise ValueError('没有平面图候选')
            d=pack['drawings'][0]
            import paper
            c=dict(d['candidates'][0],file=d['file'])
            paper.bind(d,c)
            r=dict(c=c,edges=[],level=d['id']+' (up?)',ground=ground_rows(root) if (root/'rows.json').exists() else [])
            print('图纸米格',d['id'])
        elif (root/'rows.json').is_file():r['ground']=ground_rows(root)
        pic=plan(root,r,list(map(float,coords.split(','))))
    elif s.upper() in SIDES:
        bounds=pack.get('bounds') or prepare.read(ws/'audit/bounds.json')
        v=list(map(float,coords.split(',') if ',' in coords else coords.split('-')))
        if len(v)==2: v=[v[0],0,v[1],bounds[1][2]]
        if len(v)!=4 or v[0]>=v[2] or v[1]>=v[3]: raise ValueError('请用起点,下沿,终点,上沿')
        pic=elevation(root,bounds,r or dict(apertures={s.upper():[]}),s.upper(),v)
    else:
        name,_,pick=s.partition(':')
        d=next((d for d in pack['drawings'] if d['id']==name),None)
        if not d:raise ValueError('请核对图号')
        import paper
        pic=prepare.plot(Image.open(root/d['file']),paper.frame(d),list(map(float,coords.split(','))))
    pic.save(ws/'look.png')
    print(ws/'look.png','· m，局部图向右为坐标增大方向')
