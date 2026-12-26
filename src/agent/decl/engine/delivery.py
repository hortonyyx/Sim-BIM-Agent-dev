"""Sim-BIM/1 打包。旧内核模型仅在进程内部使用。"""
import overlay
from collections import defaultdict,Counter
from pathlib import Path
import json,uuid,os,shutil,sys,math
from topology import surfaces,mm,poly,Plane,parts
import intake,declare,quantities,ledger,re
import shapely as sh

def dump(x):return json.dumps(x,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(',',':'))
def write(p,x):p.write_text(dump(x),encoding='utf8')
def seq(prefix,rows):return prefix+str(len(rows)+1)

class Evidence:
    def __init__(self,E,c):self.E=E;self.rows={};self.warn=c['warn']
    def record(self,target,field,info=None,**kw):
        row={**(info or {}),**kw}
        basis=row.setdefault('basis','inferred')
        grade={'user':5,'observed':5,'derived':4,'inferred':1}[basis]
        grade={'measured':4,'partial':3,'analogy':2}.get(row.pop('support',None),grade)
        if row.setdefault('confidence',grade)!=grade and not row.get('note'):
            self.warn.add('改档缺理由')
            row['confidence']=grade
        self.rows[target,field]=row
    def finish(self,config,B,M):
        objects={'site':B['site']}
        for value in [*B.values(),*M.values()]:
            if isinstance(value,list):
                for x in value:
                    objects[x['id']]=x
                    for r in x.get('regions',[]):
                        if isinstance(r,dict):objects[r['id']]=r
        for key in ('assumptions','conflicts'):
            for row in self.E[key]:
                if 'targets' in row:
                    targets=[t for t in row['targets'] if isinstance(t,str) and t in objects]
                    if targets!=row['targets']:self.warn.add('假定或冲突位置')
                    if targets:row['targets']=targets
                    else:del row['targets']
        for r in config.get('records',[]):
            field=ledger.string(r.get('field'))
            targets=ledger.many(r.get('targets'))
            info=ledger.record(config,{k:v for k,v in r.items() if k not in ('targets','field','id')})
            if not field or not targets or not info:self.warn.add('依据');continue
            for t in targets:
                if ledger.string(t) not in objects or t!=ledger.string(t):self.warn.add('依据位置');continue
                if field in ('stated','motion','operable','operable_share','ceiling_height','year_built','open_ratio','place') and (
                        info['basis']=='inferred' or field=='stated' and info['basis']=='derived'):
                    self.warn.add('写明项缺出处');continue
                self.record(t,field,info)
        for k in ('parts','spaces','openings','shades'):
            for row in B[k]:
                for field in ('uses','mix','year_built','ceiling_height','motion','operable','operable_share','open_ratio'):
                    if field not in row or (row['id'],field) in self.rows:continue
                    if field in ('uses','mix'):self.record(row['id'],field,note='按声明的用途分区')
                    else:self.warn.add(field+' 缺出处');row.pop(field)
        if 'place' in B['site'] and self.rows.get(('site','place'),{}).get('basis')=='inferred':
            place=B['site'].pop('place')
            self.rows.pop(('site','place'),None)
            self.summary('assumptions',text='声明地点待核 '+str(place.get('name',place)),targets=['site'])
            self.warn.add('地址未找到出处，暂记为假定')
        batch={}
        for (t,f),row in self.rows.items():
            key=f,dump(row)
            if key not in batch:batch[key]=dict(id=seq('B',batch),targets=[],field=f,**row)
            batch[key]['targets'].append(t)
        self.E['records']=list(batch.values())
    def summary(self,key,**kw):
        self.E[key].append(dict(kw,id=seq(key[0].upper(),self.E[key])))

def documents(ws,b,out,c,header):
    docs=intake.originals(b.pack,ws)
    omit=c.get('omit_originals',b.pack.get('omit_originals',False))
    files=[dict(name=k,path=k+'.json',role='model') for k in ['building','materials','evidence']]
    files.extend([dict(name='viewer',path='Sim-BIM.html',role='viewer'),dict(name='words',path='inputs/user_text.json',role='input',what='用户文字',used=True)])
    repeated=Counter(Path(d['path']).name.lower() for d in docs)
    repeated['user_text.json']+=1
    omitted=[]
    refs=ledger.resolve(b,docs)
    ledger.materials(c)
    b.drawings={key:refs.get(d['image']) for d in b.pack['drawings'] for key in (d['id'],d['image'],d.get('file')) if key}
    b.mesh=[dict(input=d['name']) for d in docs if d['type'] in ('glb','obj')] if b.pack.get('mesh_frame') else []
    valid={f'F{i}' for i in range(1,len(b.levels)+1)}|{f'P{i}' for i in range(1,len({l['part'] for l in b.levels})+1)}
    b.originals=[]
    (out/'inputs').mkdir()
    images=defaultdict(list)
    for i,l in enumerate(b.levels,1):
        import records
        key=records.image(b.plans[l['template']])
        for drawing in b.pack['drawings']:
            if key and key in (drawing['id'],drawing['image'],drawing.get('file')):images[drawing['image']].append('F'+str(i))
    for n,d in enumerate(docs,1):
        p=Path(d['path'])
        name=d['name']

        target=out/'inputs'
        if repeated[p.name.lower()]>1:target=target/str(n)
        target=target/p.name
        raw_detail=c.get('inputs',{}).get(name,c.get('inputs',{}).get(p.name,{}))
        if isinstance(raw_detail,str):raw_detail={'what':raw_detail}
        detail=ledger.keep(raw_detail,'what used covers',c['warn'])
        if 'used' in detail and type(detail['used'])!=bool:c['warn'].add('资料采用');detail.pop('used')
        if 'what' in detail and not ledger.string(detail['what']):c['warn'].add('资料说明');detail.pop('what')
        caption=b.pack.get('captions',{}).get(p.name)
        used_plan=bool(images.get(p.name) or any(k.startswith(name+'-') for k in images))
        from authoring import input_what
        what=input_what(detail.get('what'),p.name,d['type'],b.pack['said'],used_plan)
        entry=dict(name=name,path=target.relative_to(out).as_posix(),role='input',what=what,used=detail.get('used',bool(caption or d['type']=='glb')))
        matching=images.get(p.name,[])+[v for k in images if k.startswith(name+'-') for v in images[k]]
        if matching:entry.update(covers=list(dict.fromkeys(matching)),used=True)
        if detail.get('covers') and not matching and d['type'] not in ('glb','obj'):
            covers=[x for x in ledger.many(detail['covers']) if isinstance(x,str) and x in valid]
            if covers!=detail['covers']:c['warn'].add('图纸覆盖层号')
            if covers:entry['covers']=covers
        if d['type'] in ('glb','obj'):entry.update(covers=['F'+str(i) for i in range(1,len(b.levels)+1)],used=True)
        if not matching and d['type'] not in ('glb','obj'):entry.pop('covers',None)
        if omit:
            omitted.append(entry)
            b.originals.append((p,d['sha256'],None))
        else:
            files.append(entry)
            b.originals.append((p,d['sha256'],target))
    P=dict(header,name=header['model'],created=intake.stamp(),resources=files,omitted=omitted)
    T=dict(said=b.pack.get('said',[]),items=c.get('items',[]))
    return P,T,refs,omit

def building(ws,b,m,c,B,ev,refs):
    site=B['site']
    site.update(zero_level=mm(c.get('zero_level',next((l['z'] for l in b.levels if l['id']=='G'),b.levels[0]['z']))))
    ev.record('site','zero_level',note='按声明基准或入口层楼面')
    north=b.pack.get('bearings',{})
    cs=c.get('coordinate_system')
    geographic_refs=[]
    if cs:
        geographic_refs=c['resolve'](cs.get('from'))
        geographic_refs += [dict(input='words',where=q['id']) for q in b.pack.get('said',[]) if str(cs.get('crs','')).upper() in q['text'].upper()]
    actual=(north.get('true_deg') or {}).get('N')
    grid=north.get('grid')
    user=c.get('north')
    import authoring
    stated=user
    user,conflict=authoring.north_override(actual,user,bool(grid and north.get('crs')))
    if conflict:ev.summary('conflicts',text=f'声明北向 {stated}°，坐标系推得 {actual}°，按坐标系建',refs=b.mesh,targets=['site'])
    site['y_axis_azimuth']=user if user is not None else actual or 0
    mesh=b.mesh
    if actual is not None and user is None:
        ev.record('site','y_axis_azimuth',basis='derived',refs=mesh+geographic_refs,note=north['source'])
        if grid and north.get('crs'):
            frame=b.pack['mesh_frame']
            a=math.radians(frame['yaw_degrees'])
            x,y,z=frame['translation_m']
            e,n,h=grid['local_origin_m']
            origin=[mm(e-x*math.cos(a)-y*math.sin(a)),mm(n+x*math.sin(a)-y*math.cos(a))]
            site['georef']=dict(crs=north['crs'],origin=origin,grid_azimuth=frame['yaw_degrees']%360)
            if cs and ledger.string(cs.get('height_datum')):
                site['georef']['height_datum']=cs['height_datum']
                origin.append(mm(h-z))
            ev.record('site','georef',basis='derived',refs=mesh+geographic_refs,note='网格原点按配准逆变换')
    else:
        ev.record('site','y_axis_azimuth',note='按模型轴向暂定' if user is None else '按声明的方向')
        if actual is not None and abs((user-actual+180)%360-180)>.001:
            ev.summary('conflicts',text=f'保留手定 {user}°，网格推得 {actual}°',refs=mesh,targets=['site'])
        elif not any(x['field']=='y_axis_azimuth' and x['basis']!='inferred' for x in c.get('records',[])):
            ev.summary('assumptions',text=f"北向缺少配准依据，模型 Y 轴暂按 {site['y_axis_azimuth']}°",targets=['site'])
    if c.get('place'):
        site['place']=c['place']
        address=c['place'].get('name')
        match=[dict(input='words',where=q['id']) for q in b.pack['said'] if address and address in q['text']]
        ev.record('site','place',**(dict(basis='observed',refs=match) if match else dict(note='按声明地点，未核实')))
    sections=[]
    for name,ref in refs.items():
        caption=b.pack.get('captions',{}).get(name,'')
        if re.search('剖面|section',name+' '+str(caption),re.I) and ref not in sections:sections.append(ref)
    section_used=any(re.search(r'(?:据|按|由|取自).*(?:剖面|section)|(?:剖面|section).*(?:推得|推导|量得|得出)',s,re.I) for s in b.notes)

    labels,levels,part_ids,blocks={},{},{},{}
    membership=defaultdict(list)
    cells={}
    if set(c.get('parts',{}))-{l['part'] for l in b.levels}:c['warn'].add('分部名称')
    if set(c.get('spaces',{}))-{s['id'] for s in m['spaces']}:c['warn'].add('空间名称')
    for l in b.levels:
        name=l['part']
        if name not in part_ids:
            pid=part_ids[name]=seq('P',part_ids)
            extra=ledger.keep(c.get('parts',{}).get(name,{}),'uses year_built',c['warn'])
            if 'uses' in extra:
                uses=[v for v in ledger.many(extra['uses']) if ledger.string(v) in {k.split('.')[0] for k in declare.TYPES}]
                if uses!=extra['uses']:c['warn'].add('分部用途')
                extra['uses']=uses
            B['parts'].append(dict(id=pid,name=name,**extra))
            ev.record(pid,'floors',note='按楼层声明综合分段',**({'support':'analogy','refs':mesh} if mesh else {}))
        z=mm(l['z'])
        if z not in levels:
            levels[z]=seq('L',levels)
            B['levels'].append(dict(id=levels[z],z=z))
        fid=seq('F',B['floors'])
        label=l.get('label') or l['id']
        labels[fid]=label
        floor=dict(id=fid,part=part_ids[name],level=levels[z],label=label,height=mm(l['height']),outline=[])
        for bid,block in b.blocks(l):
            blocks[bid]=fid
            q=block['footprint']
            floor['outline'].append(poly(sh.Polygon(q['vertices'],q.get('holes',[]))))
        for k,cell in l['layout']['cells'].items():cells[l['owners'][k]+':'+k]=cell
        B['floors'].append(floor)
        raw=b.plans[l['template']]['raw']
        if mesh and isinstance(raw.get('outline'),str):
            ev.record(fid,'outline',basis='observed',refs=mesh,note='网格截面 '+raw['outline'])
        elif b.drawings.get(raw.get('image')):
            ev.record(fid,'outline',basis='observed',support='measured',refs=[b.drawings[raw['image']]],note='按图量取外框')
        else:ev.record(fid,'outline',note='按声明外框推断')
        bands=[g for g in b.stats.get('bands',[]) if l['id'] in g['levels'] and abs(g['rise']-l['height'])<=.06*l['height']]
        if bands and mesh:
            ev.record(fid,'height',basis='derived',refs=mesh,note='按窗带间距推导 '+','.join(bands[0]['rows']))
        elif sections and section_used:
            ev.record(fid,'height',basis='derived',refs=sections,note='按声明所引剖面推导')
        else:ev.record(fid,'height',note='按声明推断层高')
    for f in m['floors']:
        if f['id'] in blocks:
            for s in f.get('spanning_space_ids',[]):membership[s].append(blocks[f['id']])
    ids={}
    names=Counter()
    drawings=b.drawings
    extensions=[]
    b.rest_ids=set()
    b.open_stacks={}
    for s in m['spaces']:
        name=s['id']
        target=cells.get(name,{}).get('over')
        if target:
            target=getattr(b,'spanning',{}).get(target,target)
            if not getattr(b,'separate_stacks',False):
                extensions.append((s,target))
                continue
            b.open_stacks[name]=target
        sid=ids[name]=seq('S',ids)
        floors=membership[name] or [blocks[s['floor_id']]]
        floors.sort(key=lambda v:int(v[1:]))
        cell=cells.get(name) or next((v for k,v in cells.items() if k.endswith(':'+name.split(':')[-1]) and blocks[k.split(':')[0]] in floors),{})
        role=cell.get('role','')
        role=declare.canonical(role)
        code=role if role in declare.TYPES else declare.CAT['old_codes'][s['role']]
        if role in ('lift','elevator'):code='shaft.lift'
        if role=='pantry':code='service.general'
        extra=ledger.keep(c.get('spaces',{}).get(name,{}),'function mix ceiling_height',c['warn'])
        if 'function' in extra and ledger.string(extra['function']) not in declare.TYPES:
            c['warn'].add('空间用途');extra.pop('function')
        if 'ceiling_height' in extra and not (ledger.number(extra['ceiling_height']) and extra['ceiling_height']>0):
            c['warn'].add('净高');extra.pop('ceiling_height')
        code=extra.get('function',code)
        if 'mix' in extra:
            mix=extra['mix']
            if not (isinstance(mix,list) and all(isinstance(v,dict) and v.keys()<={'function','share'} and
                    ledger.string(v.get('function')) in declare.TYPES and ledger.number(v.get('share',0)) and 0<=v.get('share',0)<=1 for v in mix)
                    and code in [v['function'] for v in mix] and sum(v.get('share',0) for v in mix)<=1.001):
                c['warn'].add('混合用途');extra.pop('mix')
        title=labels[floors[0]]+' '+declare.TYPES[code]['zh']
        names[title]+=1
        section=dict(z=mm(s['z_floor']),height=mm(s['height']),outline=poly(sh.Polygon(s['polygon'],s.get('holes',[]))))
        space=dict(id=sid,name=title+' '+str(names[title]),floors=floors,sections=[section],function=code)
        import reading_units
        space['name']=reading_units.published_name(name,space['name'])
        if cell.get('rest'):b.__dict__.setdefault('rest_ids',set()).add(sid)
        space.update(extra)
        B['spaces'].append(space)
        import records
        records.space_evidence(b,cell,floors,sid,ev)
    if extensions:
        spaces={s['id']:s for s in B['spaces']}
        for s,target in extensions:
            if target not in ids:raise ValueError('通高房间缺下层 '+target)
            sid=ids[s['id']]=ids[target]
            space=spaces[sid]
            fid=blocks[s['floor_id']]
            if fid not in space['floors']:space['floors'].append(fid)
            space['sections'].append(dict(z=mm(s['z_floor']),height=mm(s['height']),
                outline=poly(sh.Polygon(s['polygon'],s.get('holes',[])))))
            space['sections'].sort(key=lambda v:v['z'])
    if not mesh and not c.get('scale_known') and not b.data.get('frame',{}).get('scale'):
        ev.summary('assumptions',text='缺少可靠尺度，尺寸按建筑常识估计',targets=list(part_ids.values()))
    return ids,mesh

def materials(b,c,B,M,ev,regions,outer,filled,source,mesh):
    cache={}
    rules=c.get('material_rules',[])
    matched=set()
    def choose(key,target,slot):
        candidates=[(0,key)]
        if target in regions:
            r=regions[target][0]
            ids=[target]+([r['adjacent']] if slot=='body' and 'adjacent' in r else [])
            for idx,rule in enumerate(rules):
                if rule['slot']!=slot:continue
                for i in ids:
                    area,face,_,_=regions[i]
                    if i in rule.get('regions',[]) or face['id'] in rule.get('faces',[]):rank=2
                    elif area.get('facade') in rule.get('facades',[]):rank=1
                    else:continue
                    candidates.append((rank,rule['entry']))
                    matched.add(idx)
        def evidence(k):return c.get('materials',{}).get(k,{}).get('evidence',{})
        def priority(t):
            basis=evidence(t[1]).get('basis','inferred')
            return (2 if basis=='user' else int(basis!='inferred'),t[0])
        ordered=sorted(candidates,key=priority,reverse=True)
        winner=ordered[0][1]
        rejected=[dict(value=k,refs=evidence(k)['refs']) for n,k in ordered[1:] if k!=winner and evidence(k).get('refs') and priority((n,k))[0]]
        return winner,rejected
    def material(key,default,target,field):
        key,rejected=choose(key,target,field)
        raw=c.get('materials',{}).get(key,{})
        data={**default,**{k:v for k,v in raw.items() if k!='evidence'}}
        if data['category']=='unknown':
            for k in ('tone','thickness'):data.pop(k,None)
        signature=dump(data)
        if signature not in cache:
            mid=cache[signature]=seq('M',cache)
            M['entries'].append(dict(id=mid,**data))
            for k in ('thickness','tone','stated'):
                if k in data:
                    ev.record(mid,k,raw['evidence'] if k in raw and 'evidence' in raw else dict(note='按常见构造或饰面估计'))
        mid=cache[signature]
        if data['category']!='unknown':
            ev.record(target,field,raw.get('evidence',dict(note='按构件用途及常规做法估计')),**({'rejected':rejected} if rejected else {}))
        return mid
    defaults={'wall':('finish','外墙饰面'),'floor':('finish','板底饰面'),'roof':('finish','屋面防水层'),
              'door':('metal','金属门'),'window':('glass_clear','透明玻璃'),'louver':('metal','通风百叶'),'shade':('metal','遮挡板')}
    def by_role(k,target,field):
        cat,desc=defaults[k]
        info=b.data.get('materials',{}).get(k)
        data=dict(category=cat,description=info if isinstance(info,str) and info.lower() not in ('unknown','未知') else desc)
        if field=='exterior':data['tone']='medium'
        return material(k,data,target,field)
    for rid,(r,f,pl,q) in regions.items():
        if r.get('open'):
            ev.record(rid,'open',note='按开敞范围补齐相邻侧')
            continue
        slots={}
        if not filled[rid] or q.area-filled[rid]>max(.01,q.area*.001):
            wall=f['kind']=='wall'
            inside=wall and r['boundary']=='space'
            key='partition' if inside else 'body' if wall else 'slab'
            data=dict(category='light_partition' if inside else 'concrete',description='轻质隔墙' if inside else '混凝土墙' if wall else '混凝土板',thickness=.1 if inside else .2 if wall else .15)
            slots['body']=material(key,data,rid,'body')
        if rid in outer:
            slots['exterior']=by_role('roof' if f['kind']=='ceiling' else f['kind'],rid,'exterior')
        if slots:M['regions'][rid]=slots
    if len(matched)!=len(rules):c['warn'].add('材料规则未命中')
    for o in B['openings']:
        i=o['id']
        old=source[i]
        origin=next(iter(old.get('source_refs',[])),'')
        drawing=b.drawings.get(origin.removeprefix('drawing: ').split(' / ')[0])
        face=re.match(r'mesh: (South|East|North|West) (.+)',origin)
        transom_note=next((s for s in old.get('assumptions',[]) if '按横梃量得' in s or '推断：按 spandrel' in s),None)
        if transom_note:
            ev.record(i,'geometry',**(dict(basis='observed',support='measured',refs=mesh) if transom_note.startswith('按横梃量得') else {}),note=transom_note)
        elif drawing:
            import records
            ev.record(i,'geometry',**(records.opening_evidence(b,old,o,regions) or dict(note='按声明推断洞口')))
        elif face and mesh and ('/' in face[2] or face[1] in b.textured):
            ev.record(i,'geometry',basis='observed',support='measured',refs=mesh,note=face[1]+(' 候选窗排量取' if '/' in face[2] else ' 立面贴图量取'))
        else:ev.record(i,'geometry',note='按声明或相邻空间推定洞口')
        if o['kind']!='void' and not regions[o['regions'][0]][0].get('open'):
            M['openings'][i]=by_role(o['kind'],i,'material')
    for h in B['shades']:
        M['shades'][h['id']]=by_role('shade',h['id'],'material')
        ev.record(h['id'],'geometry',note=getattr(b,'shade_purposes',{}).get(h['id'],'按遮挡声明和支承位置'))
    for x in B['facades']:ev.record(x['id'],'ground_line',**(dict(basis='derived',refs=mesh,note='按网格墙脚最低边取折线，0.15米内简化') if b.wall_ground else dict(note='无网格，按入口楼面暂定室外地面线')))
    patches=defaultdict(list)
    for j,p in enumerate(c.get('patches',[])):
        nid=seq('N',M['patches'])
        rid,slot=p.get('region'),p.get('slot')
        try:
            if slot not in ('body','exterior') or slot not in M['regions'].get(rid,{}):
                raise ValueError('没有对应的实体或饰面')
            if not c['materials'].get(p.get('entry'),{}).get('category'):
                raise ValueError('没有可用材料')
            _,_,pl,region=regions[rid]
            cut=local_polygon(p['polygon'],pl,region)
            if any(overlay.intersection(cut,q).area>1e-8 for q in patches[rid,slot]):
                raise ValueError('同一面上的换料区域重叠')
            patches[rid,slot].append(cut)
        except (KeyError,ValueError,TypeError,IndexError,sh.errors.GEOSException) as exc:
            import rescue
            rescue.drop(b,'局部换料',f'delivery.patches[{j}] {rid}',str(exc))
            continue
        mid=material(p['entry'],{},nid,'material')
        M['patches'].append(dict(p,id=nid,entry=mid))
    for key in ('groups','roof_areas','escalators'):
        for x in B[key]:ev.record(x['id'],dict(groups='spaces',roof_areas='use',escalators='ends')[key],note='按声明关联')

def local_polygon(p,pl,region):
    from strict import shape
    shape(p,3)
    cut=pl.project(p)
    if (not cut.is_valid or not cut.area or not region.buffer(.002).covers(cut)
        or any(pl.distance(pt)>.002 for ring in [p['outer'],*p.get('holes',[])] for pt in ring)):
        raise ValueError('多边形退化或超出宿主')
    return cut

def extras(b,B,regions):
    """只处理声明附带的遮挡和屋面，不让无效索引误伤对应的房间。"""
    if not B['shades'] and not B['roof_areas']:return
    import rescue,strict
    plane=strict.projection()
    roofs={i for i,(r,f,_,_) in regions.items() if r['boundary']=='outdoor' and f['kind']=='ceiling'}
    hosts=roofs|{x['id'] for x in B['floors']+B['facades']}
    for key,kind in [('shades','遮挡'),('roof_areas','屋面分区')]:
        for j,row in enumerate(B[key].copy()):
            try:
                if key=='shades':
                    strict.fields(row,'id kind polygon on array open_ratio cavity_depth')
                    if row['on'] not in hosts or row['kind'] not in ('slab','fin','rail','screen','skin'):
                        raise ValueError('遮挡类型或宿主无效')
                    plane(row['polygon'])(row['polygon'])
                    if 'array' in row:
                        a=row['array']
                        if not (a['direction'] in ('horizontal','vertical') and a['spacing']>0
                                and a['depth']>0 and abs(a['tilt'])<=90 and a.get('thickness',1)>0):
                            raise ValueError('成排遮挡参数无效')
                    if 'cavity_depth' in row and (row['kind']!='skin' or not row['cavity_depth']>0):
                        raise ValueError('空腔深度无效')
                    if not 0<=row.get('open_ratio',0)<=1:raise ValueError('开孔率无效')
                else:
                    strict.fields(row,'id regions use polygon')
                    if not row['regions'] or set(row['regions'])-roofs:raise ValueError('没有对应的屋面')
                    if row['use'] not in ('equipment','terrace','green','pool','parking','other'):
                        raise ValueError('用途无效')
                    if 'polygon' in row:
                        for i in row['regions']:local_polygon(row['polygon'],*regions[i][2:])
            except (KeyError,ValueError,TypeError,IndexError,AttributeError,sh.errors.GEOSException) as exc:
                rescue.drop(b,kind,f'delivery.{key}[{j}]',str(exc))
                B[key].remove(row)

def build(ws,b,m,out):
    c=b.data.get('delivery',{})
    b.textured={side for side in ('South','East','North','West') if (ws/'pack'/(side+'.jpg')).is_file()
                and side in b.pack.get('textured_sides',['South','North','East','West'])}
    identity=ws/'audit/model-id'
    if not identity.exists():identity.write_text('m-'+uuid.uuid4().hex[:16],encoding='ascii')
    header=dict(model=identity.read_text(encoding='ascii'),package=uuid.uuid4().hex,revision=c.get('revision','1'))
    P,T,refs,omit=documents(ws,b,out,c,header)
    header['format']='sim-bim/1'
    name=c.get('name') or b.pack.get('project',{}).get('name') or '建筑'
    P.update(title=f"{name} {header['revision']} {c.get('title','首版')}",description=c.get('description','依据本次提供的资料建模'))
    B=dict(header,file='building',name=name,site={},parts=[],levels=[],floors=[],spaces=[],faces=[],facades=[],openings=[])
    for key,prefix in [('groups','G'),('shades','H'),('escalators','K'),('roof_areas','R')]:
        B[key]=[dict(r,id=prefix+str(i)) for i,r in enumerate(c.get(key,[]),1)]
    M=dict(header,file='materials',entries=[],regions={},patches=[],openings={},shades={})
    E=dict(header,file='evidence',records=[],assumptions=[],conflicts=[])
    ev=Evidence(E,c)
    ids,mesh=building(ws,b,m,c,B,ev,refs)
    import site_info
    entry=next((l for l in b.levels if l['id']=='G'),b.levels[0])
    b.wall_ground=site_info.wall_ground(b.pack,ws/'audit',entry['z']+entry['height'])
    import authoring
    authoring.short_links(b,B,ids,c)
    authoring.uses(b,B,ev)
    ledger.expand(ws,b,B,T,{v:k for k,v in ids.items()})
    if b.errors:return
    write(ws/'audit/space_ids.json',ids)
    ledger.associations(c,B)
    b.component_refs={v:k for k,v in ids.items()}
    b.component_refs.update({'W'+str(j):wall['space_id'] for j,wall in enumerate(m['boundaries'],1)})
    regions,outer,filled,source=surfaces(b,m,B,ids,c)
    b.component_refs.update({k:v['id'] for k,v in source.items() if 'id' in v})
    write(ws/'audit/hosts.json',{i:dict(space=f['space'],face=f['id'],kind=f['kind'],region=r,
           polygon=r.get('polygon',f['polygon'])) for i,(r,f,_,_) in regions.items()})
    authoring.roof_and_shades(b,B,regions)
    extras(b,B,regions)
    import records
    records.exclusive_roofs(B,regions)
    materials(b,c,B,M,ev,regions,outer,filled,source,mesh)
    b.edge_pack_dir=ws/'pack'
    authoring.apply_materials(b,B,M,ev,regions,source)
    if b.stats.get('small_windows') or b.stats.get('small_doors'):
        lost=[f'{n} {what}' for n,what in ((b.stats.get('small_windows',0),'截被隔墙切出的窄窗'),
                                           (b.stats.get('small_doors',0),'扇墙段不足 0.6 米放不下的门')) if n]
        ev.summary('assumptions',text='没有建 '+'、'.join(lost))
    if b.stats.get('shut_faces'):
        ev.summary('assumptions',text='、'.join(dict(N='北',S='南',E='东',W='西')[s]+'面 '+k for s,k in b.stats['shut_faces'].items())+' 没有贴图，看不出有没有窗，按实墙处理')
    for key in ('assumptions','conflicts'):
        for row in c.get(key,[]):ev.summary(key,**row)
    replaced={i for t in T['items'] for i in t.get('replaces',[])}
    conflicted={i for t in E['conflicts'] for i in t.get('items',[])}
    for item in T['items']:
        test=item.get('check',{})
        if item['id'] in replaced or item['nature']=='guess':continue
        if item['id'] in conflicted and item['nature']!='request':continue
        what=test.get('what')
        where=test.get('where')
        if what not in ('floors_above','floors_below','floor_height'):continue
        refs=item.get('refs') or [dict(input='words',where=q) for q in item['from']]
        basis='user' if item['nature']=='request' else 'observed'
        if what=='floor_height':
            if basis=='observed' and re.search('剖面|窗带|section',item['text'],re.I) and re.search('推|算|估|间距|测',item['text']):
                basis='derived'
            for f in B['floors']:
                if not where or f['id'] in where or f['part'] in where:
                    ev.record(f['id'],'height',basis=basis,refs=refs,note=item['text'])
        else:
            for part in B['parts']:
                scope={f['id'] for f in B['floors'] if f['part']==part['id']}
                if (not where and len(B['parts'])==1) or (where and (part['id'] in where or scope==set(where))):
                    ev.record(part['id'],'floors',basis=basis,refs=refs,note=item['text'])
    ev.finish(c,B,M)
    for doc in P['resources']+P['omitted']:
        if any(x.get('input')==doc['name'] for r in E['records']+E['assumptions']+E['conflicts']+T['items'] for x in r.get('refs',[])+[v for a in r.get('rejected',[]) for v in a['refs']]):doc['used']=True

    from identical import identical
    for i,group in enumerate(identical(B,M),1):
        for floor in group:floor['identical_group']='D'+str(i)
    for data in (B,M,E):write(out/(data['file']+'.json'),data)
    write(out/'datapackage.json',P)
    write(out/'inputs/user_text.json',T)
    import validate,strict
    from concurrent.futures import ThreadPoolExecutor
    def copy_original(row):
        p,digest,target=row
        if intake.digest(p)!=digest:raise ValueError(p.name+' 和备料时不一致')
        if target is None:return
        target.parent.mkdir(exist_ok=True)
        shutil.copyfile(p,target)
    from viewer import render
    texture=None
    compressed=ws/'pack/texture.json.gz'
    if not omit and b.pack['mesh_frame'] and (compressed.exists() or (ws/'pack/texture.json').exists()):
        import gzip
        texture=json.loads(gzip.decompress(compressed.read_bytes()) if compressed.exists() else (ws/'pack/texture.json').read_bytes())
        if any(texture['mesh_frame'][k]!=b.pack['mesh_frame'][k] for k in ('mesh_sha256','yaw_degrees','translation_m')):raise ValueError('原模型配准不符')
    # 成品已写完。几何复核独立读成品，与清单、查看器并行，全部通过才换目录。
    def geometry():
        import sys,subprocess
        try:
            result=subprocess.run([sys.executable,'-B','-X','utf8',strict.__file__,str(out.resolve())],
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if not result.returncode:return
        except OSError:pass
        # 无法起进程或有不合格项，沿用本进程的完整诊断和修复路径。
        strict.geometry(B,M)
    with ThreadPoolExecutor() as pool:
        verify=pool.submit(geometry)
        files=[pool.submit(copy_original,row) for row in b.originals]
        validate.validate(out)
        strict.checks(B,M,E,P,T)
        render(out,texture,(B,M,E))
        for f in files:f.result()
        strict.package(out,P)
        verify.result()

def publish(ws,b,m):
    import rescue,go,review
    from copy import deepcopy
    # 账目扩展会修改引用，每次导出都从同一份未展开配置开始。
    original=deepcopy(b.data['delivery'])
    while True:
        try:return publish_once(ws,b,m)
        except ValueError as exc:
            if b.stats.get('voids') and not getattr(b,'separate_stacks',False) and any(
                    s in str(exc) for s in ('边短于','空间没封闭','面围出的体积','区域覆盖','自交或退化')):
                b.separate_stacks=True
                b.review.append('通高空间截面交界有极短边，改用上下两个空间、接触面全开敞，不设楼板')
                b.data['delivery']=deepcopy(original)
                continue
            if not rescue.delivery_issue(b,str(exc),original):raise
            b.stats.setdefault('rescue',{}).setdefault('delivery_retries',[]).append(str(exc))
            b.data['delivery']=deepcopy(original)
            plan=b.declaration()
            m,rep=rescue.compile_building(b,plan,ws)
            if not rep['source_geometry_ready']:raise
            go.annotate(b,m)
            go.save(ws/'audit/source_model.json',m)
            review.audit(b,m,ws/'pack')
            rescue.advisories(b)
            b.stats['openings_count']=len(m['openings'])

def publish_once(ws,b,m):
    new=ws/('.export-'+uuid.uuid4().hex)
    new.mkdir()
    target=ws/'out'
    old=ws/('.previous-'+uuid.uuid4().hex)
    try:
        build(ws,b,m,new)
        if b.errors:return
        if target.exists():target.rename(old)
        try:new.rename(target)
        except BaseException:
            if old.exists():old.rename(target)
            raise
        if old.exists():shutil.rmtree(old)
    finally:
        if new.exists():shutil.rmtree(new)
