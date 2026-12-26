"""Localized diagnostic questions and field-level repair merging."""
from collections import defaultdict
from copy import deepcopy
import json
import re
import time

import numpy as np
from PIL import Image, ImageDraw
import shapely as sh

import readers as R
import merge as M
import paper
import prepare
import reading_common as C
import reading_assets as I
import reading_records as E


def rest_role(entry):
    return entry[0] if isinstance(entry,list) and len(entry)==2 and entry[1]=='rest' else None


def own_image(plans, key):
    """The drawing of a plan or of the plan it refers to; a borrowed core is not a drawing of this floor."""
    seen=set()
    while key in plans and key not in seen:
        if plans[key].get('image'):return plans[key]['image']
        seen.add(key);key=plans[key].get('$ref')
    return None


def holder(plans, key):
    """Where a gap is mended once: floors that only repeat a drawn plan share that plan's gaps, and floors
    that repeat it with the same change share one answer."""
    while set(plans.get(key) or {})<={'$ref','outline','inferred'} and (plans.get(key) or {}).get('$ref') in plans:key=plans[key]['$ref']
    if (plans.get(key) or {}).get('$ref'):key=next(k for k in plans if plans[k]==plans[key])
    return key


def issue_plan(data, issue):
    """The plan template that an audit message or an undescribed block belongs to."""
    names=sorted(data['plans'],key=len,reverse=True)
    key=next((k for k in names if 'plans.'+k+'：' in issue or 'plans.'+k+'.' in issue),None)
    if key is None:key=next((k for k in names if re.search(r'(?<![\w])'+re.escape(k)+r'(?=[.:：\s])',issue)),None)
    if key is None and issue.startswith('用途未定大块 '):
        level=floor_at_height(data['levels'],json.loads(issue.split(' ',1)[1])['section']['z'])
        key=level['plan'] if level else None
    return key and holder(data['plans'],key)


def one_question_per_gap(data, issues):
    """The audit names a floor's undescribed area and the published model names its blocks; ask about it once."""
    whole={};blocks=defaultdict(dict)
    for issue in issues:
        key=issue_plan(data,issue)
        if key is None:continue
        if issue.startswith('用途未定大块 '):
            blocks[key].setdefault(json.dumps(json.loads(issue.split(' ',1)[1])['section']['outline'],sort_keys=True),issue)
        elif '没写用途' in issue:whole.setdefault(key,issue)
    skip=set()
    for key,issue in whole.items():
        found=list(blocks[key].values())
        if len(found)==1 and own_image(data['plans'],key):skip.update(found)
        elif found:skip.add(issue)
    return [issue for issue in issues if issue not in skip]


def shaded(ws, out, drawing, frame, issue, box):
    """The remainder an audit message talks about, tinted on its own drawing; None when it cannot be located."""
    match=re.search(r'X\s*(-?\d+)[–~-](-?\d+)、Y\s*(-?\d+)[–~-](-?\d+)',issue)
    kinds=('circulation.',) if '余区写成了走廊' in issue else ('unknown.general',) if '没写用途' in issue else ()
    if not match or not kinds:return None
    x,X,y,Y=map(int,match.groups())
    for space in out.get('spaces',[]):
        if not str(space.get('function')).startswith(kinds):continue
        for section in space['sections']:
            region=sh.Polygon(section['outline']['outer'],section['outline'].get('holes',[]))
            if max(abs(a-b)for a,b in zip(region.bounds,(x,y,X,Y)))>.6:continue
            inverse=np.linalg.inv(paper.matrix(frame))
            with Image.open(ws/'pack'/drawing['file'])as im:
                im=im.convert('RGB');tint=Image.new('L',im.size,0);draw=ImageDraw.Draw(tint)
                draw.polygon([tuple(v)for v in paper.project(inverse,region.exterior.coords)],fill=70)
                for ring in region.interiors:draw.polygon([tuple(v)for v in paper.project(inverse,ring.coords)],fill=0)
                im.paste(Image.new('RGB',im.size,(230,0,0)),mask=tint)
                return prepare.plot(im,paper.frame(drawing),box,limit=1500)
    return None


def repair_requests(ws,state,round_number,closeout=False):
    from declare import ids
    ws=R.local(ws);record_path=ws/('read/closeout-assets.json' if closeout else f'read/repair{round_number}.json')
    if record_path.exists():
        record=R.read(record_path)
        return dict(jobs=record['items']) if closeout else record
    started=time.time()
    profile=state['profile'];data=R.read(ws/'building.json');result=R.read(ws/'audit/result.json');issues=list(result.get('errors',[]))
    scene=R.read(ws/'audit/scene.json');unknown=[c for c in scene.get('cells',[])if isinstance(c,dict)and c.get('role')=='unknown']if isinstance(scene.get('cells'),list)else[]
    issues += [] if closeout else ['读图结果缺失 '+json.dumps(u,ensure_ascii=False)for u in R.read(ws/'uncertainties.json')if 'JSON'in str(u.get('reason',''))or'HTTP'in str(u.get('reason',''))]
    # Extract unknown regions directly from published floor sections, without a visual self-review.
    out=R.read(ws/'out/building.json')if(ws/'out/building.json').exists()else{}
    found=[]
    for space in out.get('spaces',[]):
        if space.get('function')!='unknown.general':continue
        for section in space['sections']:
            area=sh.Polygon(section['outline']['outer']).area
            if area>=profile['repair']['unknown_min_area']:
                found.append((area,'用途未定大块 '+json.dumps(dict(name=space.get('name'),section=section),ensure_ascii=False)))
                break
    if not closeout:issues+=[text for _,text in sorted(found,key=lambda item:-item[0])]
    jobs=[];pk=R.read(ws/'pack/pack.json');seen_unknown=set();seen_primary=set()
    resolved=R.read(ws/'read/resolved.json')if(ws/'read/resolved.json').exists()else{}
    for n,issue in enumerate(one_question_per_gap(data,dict.fromkeys(issues))):
        key=issue_plan(data,issue)
        if issue.startswith('用途未定大块 '):
            section=json.loads(issue.split(' ',1)[1])['section']
            signature=(key,json.dumps(section['outline'],sort_keys=True))
            if signature in seen_unknown:continue
            seen_unknown.add(signature)
        effective=evidence_plan(data['plans'],key)if key else {}
        unknown_rest=any(isinstance(v,list)and v==['unknown.general','rest']
                         for v in effective.get('rooms',{}).values())if isinstance(effective.get('rooms'),dict)else False
        primary_issue=bool(key and ('没写用途'in issue or issue.startswith('用途未定大块 '))
                           and(effective.get('draft')=='unknown.general' or(not effective.get('draft')and unknown_rest)))
        if primary_issue:
            if key in seen_primary:continue
            seen_primary.add(key)
        did=effective.get('image')
        d=next((d for d in pk['drawings']if d['id']==did),None)
        if not d:
            # For unpictured templates show their referenced core plan and the facade evidence.
            ref=data['plans'].get(key,{}).get('core')if key else None
            did=data['plans'].get(ref,{}).get('image')if isinstance(ref,str)else None
            d=next((d for d in pk['drawings']if d['id']==did),None)
        unpictured=d is None
        comparison=None
        if unpictured:
            # A nearby plan is comparison evidence, never the missing floor's plan.
            target_z=json.loads(issue.split(' ',1)[1])['section']['z']if issue.startswith('用途未定大块 ')else None
            options=[];height=0
            for level in data['levels']:
                height=level.get('z',height)
                neighboring_plan=evidence_plan(data['plans'],level['plan'])
                image=neighboring_plan.get('image')
                drawing=next((v for v in pk['drawings']if v['id']==image),None)
                if drawing:options.append((abs(height-target_z)if target_z is not None else 0,level,drawing))
                height+=level['h']*len(list(ids(level['id'])))
            if options:
                _,neighbor,d=min(options,key=lambda item:item[0])
                comparison=dict(image=d['id'],applies_to=neighbor['id'],target_has_no_plan=True)
                comparison['major_use']=resolved.get('major_uses',{}).get(d['id'])
                rooms=evidence_plan(data['plans'],neighbor['plan']).get('rooms',{})
                if isinstance(rooms,dict):
                    comparison['uses']=sorted({v[0]if isinstance(v,list)else v.get('role')
                                               for v in rooms.values()if isinstance(v,(list,dict))
                                               and(v[0]if isinstance(v,list)and v else v.get('role')if isinstance(v,dict)else None)})
            else:d=C.baseline_drawing(pk)
        images=[ws/'pack'/f"{d['id']}-1.jpg"]
        box=None
        candidate_ids = []
        candidate_match = re.search(r'像[^：\n]+?的\s+([^\n]+?)\s+没有画', issue)
        if candidate_match:
            tokens = re.split(r'[、,，\s]+', candidate_match[1])
            candidate_ids = [str(b['id']) for b in d.get('blocks', []) if str(b['id']) in tokens]
            polygons = [paper.geometry(paper.matrix(paper.frame(d)), sh.Polygon(b['outer']))
                        for b in d.get('blocks', []) if str(b['id']) in tokens]
            if polygons:
                box = list(sh.union_all(polygons).bounds)
        overlaps=[]
        if candidate_ids and box:
            region=sh.box(*box)
            for field in ('core','rooms'):
                entries=data['plans'].get(key,{}).get(field,{})
                for name,row in entries.items()if isinstance(entries,dict)else[]:
                    if isinstance(row,list)and len(row)==5 and all(isinstance(v,(int,float))for v in row[1:]):
                        if region.intersection(sh.box(*row[1:])).area>.1:
                            overlaps.append(dict(label='C'+str(len(overlaps)+1),field=field,name=name,role=row[0],box=row[1:]))
        for field in ('core','rooms'):
            entries=data['plans'].get(key,{}).get(field,{})
            for name,row in (entries.items()if isinstance(entries,dict)else[]):
                if name in issue and isinstance(row,list)and len(row)==5 and all(isinstance(v,(int,float))for v in row[1:]):box=row[1:]
        world=tinted=None
        if issue.startswith('用途未定大块 '):world=json.loads(issue.split(' ',1)[1])['section']['outline']['outer']
        else:
            match=re.search(r'X\s*(-?[\d.]+)[–~-](-?[\d.]+).*?Y\s*(-?[\d.]+)[–~-](-?[\d.]+)',issue)
            if match:
                x,X,y,Y=map(float,match.groups());world=[[x,y],[X,Y]]
        if world and not unpictured:
            up=data['plans'].get(key,{}).get('up',R.read(ws/'read/resolved.json')['ups'].get(d['id']))
            c=next((c for c in d['candidates']if not c.get('mirror')and paper.up(c)==up),d['candidates'][0])
            points=np.array(paper.project(paper.matrix(paper.frame(d))@np.linalg.inv(paper.matrix(c)),world));box=[*points.min(0),*points.max(0)]
        if box and not unpictured:
            bounds=paper.frame(d)['box'];box=np.clip(np.array(box)+[-2,-2,2,2],bounds[:2]*2,bounds[2:]*2)
            if box[2]>box[0]and box[3]>box[1]:
                image=ws/'read/assets'/f'repair-{round_number}-{n}.jpg'
                tinted=shaded(ws,out,d,c,issue,box.tolist())if world else None
                if tinted:tinted.save(image,quality=93)
                else:
                    with Image.open(ws/'pack'/d['file'])as im:prepare.plot(im,paper.frame(d),box.tolist(),limit=1500).save(image,quality=93)
                images=[image,ws/'pack'/f"{d['id']}-1.jpg"]
                if overlaps:
                    annotated=ws/'read/assets'/f'repair-{round_number}-{n}-conflicts.jpg'
                    with Image.open(ws/'pack'/d['file'])as im:
                        im=im.convert('RGB');draw=ImageDraw.Draw(im)
                        inverse=np.linalg.inv(paper.matrix(paper.frame(d)))
                        for item in overlaps:
                            x,y,X,Y=item['box'];pts=paper.project(inverse,[[x,Y],[X,y]])
                            draw.rectangle([*pts[0],*pts[1]],outline='red',width=3)
                            draw.text(pts[0],item['label'],fill='red',font=C.FONT)
                        prepare.plot(im,paper.frame(d),box.tolist(),limit=1500).save(annotated,quality=93)
                    images=[image,annotated]
        level_issue=re.search(r'levels\[(\d+)\]',issue)
        if level_issue and int(level_issue[1])<len(data['levels']):
            z=0
            for i,level in enumerate(data['levels']):
                z=level.get('z',z)
                if i==int(level_issue[1]):
                    lo=max(pk['bounds'][0][2],z-2)
                    hi=min(pk['bounds'][1][2],z+level['h']+2)
                    if hi>lo:
                        images=[I.facade_band(ws,pk,lo,hi,f'repair-level-{round_number}-{n}')]
                        title=R.assets(ws)[2]['titles']
                        if title:images.append(title)
                    break
                z+=level['h']*len(list(ids(level['id'])))
        if unpictured and issue.startswith('用途未定大块 '):
            section=json.loads(issue.split(' ',1)[1])['section']
            lo=max(pk['bounds'][0][2],section['z'])
            hi=min(pk['bounds'][1][2],section['z']+section['height'])
            images=[I.facade_band(ws,pk,lo,hi,f'repair-use-{round_number}-{n}')]
            if comparison:images.append(ws/'pack'/f"{d['id']}-1.jpg")
        if closeout and (key is None or issue.startswith('facades.')) and pk.get('mesh_path') and pk.get('mesh_frame'):
            images=[I.facade_band(ws,pk,pk['bounds'][0][2],pk['bounds'][1][2],f'closeout-facade-{n}')]
        if closeout:
            jobs.append(dict(issue=issue, plan_key=key, drawing=d['id'],
                             images=[p.resolve().relative_to(ws).as_posix() for p in images]))
            continue
        text=profile['prompts'].get('repair','')
        guide=profile['prompts'].get('repair_schema','')
        text+='\n'+profile['prompts'].get('repair_schema',guide)
        if primary_issue:
            text+='\n这是整个模板主要用途未定，不需逐块重读。结合资料、图注、主体与邻层选最可能用途并标推断；单元模板修改draft，开放空间修改rooms的rest，保留显式异类和核心。'
        if tinted:
            text+='\n图一红影就是报错说的那片余区。宽的那几块各是什么，照原图在rooms里用框写出来；余下窄的部分才写走廊。整片确是一种用途，就把rest改成那种用途。'
        if overlaps:
            text+='\n代码发现该候选与已有框重叠，图二红框C编号对应overlapping_declarations；旧框也可能读错。请据原图同时解决用途与边界冲突：只加use可能仍被旧框遮住。错误旧框在其原field/name写null删除或给正确边界，不能删真实相邻房间。'
        roles=[r['code']for r in R.read(R.ENGINE/'room_types.json')['types']]
        final=R.read(ws/'read/final-skeleton.json')if(ws/'read/final-skeleton.json').exists()else R.read(ws/'read/resolved.json')['skeleton']
        local_levels=[level for level in data['levels']if key and holder(data['plans'],level['plan'])==key]
        if not local_levels and level_issue:
            i=int(level_issue[1]);local_levels=data['levels'][max(0,i-1):i+2]
        known_major_use=resolved.get('major_uses',{}).get(effective.get('image'))
        if key:issue=re.sub(r'(?<!\w)plans\.\w+(?=[：.])','plans.'+key,issue)
        text+='\n'+json.dumps(dict(issue=issue,plan_key=key,plan=data['plans'].get(key),levels=local_levels,comparison=comparison,overlapping_declarations=overlaps,building_context=resolved.get('building_use'),known_major_use=known_major_use,allowed_roles=roles),ensure_ascii=False)
        if key is None:text+='\n现有模板：'+json.dumps(data['plans'],ensure_ascii=False)
        q=dict(kind='repair',target=str(n),text=text,images=[p.resolve().relative_to(ws).as_posix() for p in images],variant=0,
               issue=issue,drawing=d['id'],plan_key=key,candidate_ids=candidate_ids,overlapping=bool(overlaps),primary_use_missing=primary_issue,
               primary_uses_draft=primary_issue and effective.get('draft')=='unknown.general',level_ids=[l['id']for l in data['levels']])
        jobs.append(R.emit(ws,q,profile['transport']['max_tokens'],f'fix{round_number}'))
    if not closeout:
        import reading_photos
        jobs.extend(reading_photos.entry_questions(ws,state,round_number))
        import reading_units
        jobs.extend(reading_units.questions(ws,state,round_number))
    record=dict(created=started,jobs=jobs,round=round_number)
    R.write(record_path,dict(created=started,items=jobs) if closeout else record)
    return record


def in_place(value, data, vocabulary):
    """Core holds stairs, lifts and shafts only; anything else answered there is a room. One shaft drawn around
    several of them is no shaft, and would wipe out what was already read."""
    from declare import role_name
    for key,patch in (value.get('plans') or {}).items():
        if not isinstance(patch,dict):continue
        for field in ('core','rooms'):
            if isinstance(patch.get(field),dict) and '房名' in patch[field]:
                spec=patch[field].pop('房名');role=spec[0] if isinstance(spec,list) and spec else ''
                patch[field][f'{vocabulary.get(role,"房间")} 补']=spec
        if not isinstance(patch.get('core'),dict):continue
        read,at=[],key
        while isinstance(data['plans'].get(at),dict):
            read+=[spec[1:] for spec in (data['plans'][at].get('core') or {}).values() if isinstance(spec,list) and len(spec)==5]
            at=data['plans'][at].get('$ref')
        for name,spec in list(patch['core'].items()):
            if not isinstance(spec,list) or not spec or not isinstance(spec[0],str):continue
            try:kind=role_name(spec[0])
            except ValueError:continue
            if kind not in('stairwell','shaft'):
                rooms=patch.get('rooms') if isinstance(patch.get('rooms'),dict) else {}
                patch['rooms']={**rooms,name if name not in rooms else name+' 2':patch['core'].pop(name)}
            elif len(spec)==5 and all(isinstance(v,(int,float)) for v in spec[1:]):
                box=sh.box(*spec[1:])
                if sum((b:=sh.box(*other)).intersection(box).area>.7*b.area for other in read)>1:
                    patch['core'].pop(name)
                    value['uncertain']=[*(value.get('uncertain') or []),'把几处楼梯电梯框成了一口井，未采用：'+name]
    return value


def confirmed_cores(value, job, data, pk):
    """A stair or lift the model confirms where an older box is in the way gets a box of its own."""
    key=job.get('plan_key');patch=(value.get('plans') or {}).get(key)
    drawing=next((d for d in pk['drawings']if d['id']==data['plans'].get(key,{}).get('image')),None)
    if not job.get('overlapping') or not drawing or not isinstance(patch,dict) or not isinstance(patch.get('core',{}),dict):return value
    for token in job.get('candidate_ids',[]):
        role=patch.get('use',{}).get(token);block=next((b for b in drawing.get('blocks',[])if str(b['id'])==token),None)
        if role not in('stair.general','shaft.lift') or not block:continue
        region=paper.geometry(paper.matrix(paper.frame(drawing)),sh.Polygon(block['outer']))
        patch.setdefault('core',{}).setdefault(('楼梯'if role=='stair.general'else'电梯')+token,[role,*(round(v,2)for v in region.bounds)])
    return value


def apply_repairs(ws,number,rows=None):
    manifest=R.read(ws/f'read/repair{number}.json')
    if rows is None:rows,missing=R.collect(ws,manifest)
    else:missing=[]
    if missing:raise ValueError('局部修补答案未齐')
    before=R.read(ws/'building.json')
    pk=R.read(ws/'pack/pack.json')
    vocabulary=R.read(ws/'read/state.json')['profile'].get('vocabulary',{}) if (ws/'read/state.json').exists() else {}
    values=[confirmed_cores(in_place(M.acknowledge_candidate_uses(r['value'],r['job']),before,vocabulary),r['job'],before,pk)for r in rows if isinstance(r.get('value'),dict)]
    for value in values:
        for key,patch in list((value.get('plans') or {}).items()):
            if before['plans'].get(key,{}).get('$ref'):
                value['plans'].update({k:deepcopy(patch) for k,plan in before['plans'].items() if plan==before['plans'][key]})
    data,conflicts=merge_repairs(before,values)
    import reading_units
    reading_units.apply(ws,data,rows)
    if reading_units.save_only(ws,before,data,rows,number,conflicts):return conflicts
    import reading_photos
    reading_photos.apply_entry(ws,data,rows,R.read(ws/'read/state.json') if (ws/'read/state.json').exists() else None)
    for key,p in data['plans'].items():
        if not p.get('image'):continue
        d=next(d for d in pk['drawings']if d['id']==p['image'])
        try:p.update(M.plan_answer(dict(plan=p),d)['plan'])
        except ValueError as error:
            conflicts.append(['plans',key,str(error)])
            data['plans'][key]=deepcopy(before['plans'].get(key,p))
    E.repair_conflicts(data,rows)
    if (ws/'read/resolved.json').exists():
        resolved=R.read(ws/'read/resolved.json')
        E.repair_guesses(data,rows,resolved,R.read(ws/'read/state.json')['profile']);R.write(ws/'read/resolved.json',resolved)
    for conflict in conflicts:
        item=dict(say='局部补问意见不同，保留原决定，待进一步核对',facts=[])
        if item not in data.setdefault('conflicts',[]):data['conflicts'].append(item)
    data,unused=C.active_templates(data);R.write(ws/f'read/repair{number}-unused-templates.json',unused)
    R.write(ws/f'read/repair{number}-conflicts.json',conflicts);R.write(ws/'building.json',data)
    if conflicts:
        path=ws/'uncertainties.json';doubts=R.read(path) if path.exists() else []
        for conflict in conflicts:
            entry=dict(path=f'repair{number}',reason='补问意见冲突，保留原决定',detail=conflict)
            if entry not in doubts:doubts.append(entry)
        R.write(path,doubts)
    return conflicts


def merge_repairs(data,values):
    data=deepcopy(data);proposals=defaultdict(list)
    for value in values:
        for field in ('plans','facades'):
            for key,patch in value.get(field,{}).items():
                if field=='plans'and isinstance(patch,dict):
                    current=data['plans'].get(key,{})
                    for sub,v in patch.items():
                        if sub in ('drop_add','drop_remove'):
                            if not isinstance(v,list):v=[v]
                            for token in v:proposals[field,(key,sub,str(token))].append(True)
                        elif sub in ('rooms','core','use')and isinstance(v,dict):
                            original=current.get(sub,{})
                            if not isinstance(original,dict):original={}
                            rests={rest_role(entry) for entry in original.values()}-{None}
                            for name,entry in v.items():
                                role=rest_role(entry) if sub=='rooms' else None
                                if role is not None:
                                    if rests!={role}:proposals[field,(key,'rest','')].append(role)
                                elif original.get(name)!=entry:proposals[field,(key,sub,name)].append(entry)
                        elif current.get(sub)!=v:proposals[field,(key,sub)].append(v)
                else:proposals[field,key].append(patch)
        if 'levels'in value:proposals['levels','all'].append(value['levels'])
        for row in value.get('level_changes', []):
            for field,entry in row.items():
                if field!='id':proposals['level_changes',(row['id'],field)].append(entry)
    conflicts=[];blocked=set()
    for(field,key),values in proposals.items():
        if field=='plans'and isinstance(key,tuple)and len(key)==3 and key[1]=='drop_add':
            other=(field,(key[0],'drop_remove',key[2]))
            if other in proposals:
                blocked.update({(field,key),other})
                conflicts.append([field,key,values,proposals[other]])
    for(field,key),values in proposals.items():
        if(field,key)in blocked:continue
        unique={json.dumps(v,sort_keys=True,ensure_ascii=False)for v in values}
        if len(unique)>1:
            conflicts.append([field,key,values])
            # Nothing is decided yet for an unknown rest, so the largest area's answer stands with a doubt.
            if not(isinstance(key,tuple)and key[1:]==('rest','')):continue
            rooms=data[field].get(key[0],{}).get('rooms')
            if isinstance(rooms,dict)and{rest_role(entry)for entry in rooms.values()}-{None,'unknown.general'}:continue
        if field=='levels':data[field]=values[0]
        elif field=='level_changes':
            targets=[r for r in data['levels'] if r['id']==key[0]]
            if len(targets)!=1:
                conflicts.append([field,key,'层号未唯一对应，未修改'])
                continue
            targets[0][key[1]]=values[0]
        elif isinstance(key,tuple):
            target=data[field].setdefault(key[0],{})
            if len(key)==3:
                if key[1] in ('rooms','rest') and isinstance(target.get('rooms'),str):target['rooms']={'余':[target['rooms'],'rest']}
                if key[1] == 'rest':
                    rooms=target.setdefault('rooms',{})
                    for name in [n for n,entry in rooms.items() if rest_role(entry) is not None]:rooms.pop(name)
                    rooms['余']=[values[0],'rest']
                elif key[1] == 'drop_add':
                    target.setdefault('drop', [])
                    if key[2] not in {str(v) for v in target['drop']}:target['drop'].append(key[2])
                elif key[1]=='drop_remove':
                    target['drop']=[token for token in M.blocks.numbers(target.get('drop',[]))if token!=key[2]]
                else:
                    target.setdefault(key[1],{})
                    if values[0]is None:target[key[1]].pop(key[2],None)
                    else:target[key[1]][key[2]]=values[0]
            else:target[key[1]]=values[0]
        else:data[field][key]=values[0]
    return data,conflicts


def floor_at_height(levels, z):
    """Resolve rounded section bases without attributing them to the floor below."""
    from declare import ids
    expanded=[]
    height=0
    for level in levels:
        height=level.get('z',height)
        for name in ids(level['id']):
            expanded.append(dict(level,id=name,z=height))
            height+=level['h']
    candidates=[r for r in expanded if r['z']-.1<=z<r['z']+r['h']+.1]
    return min(candidates,key=lambda r:abs(r['z']-z))if candidates else None


def evidence_plan(plans, key, seen=None):
    """Read inherited drawing evidence without changing a template's declaration."""
    seen=set()if seen is None else set(seen)
    if key in seen or key not in plans:return {}
    seen.add(key)
    plan=plans[key]
    result={}
    for field in ('$ref','core'):
        if isinstance(plan.get(field),str):result.update(evidence_plan(plans,plan[field],seen))
    for field,value in plan.items():
        if field=='rooms'and isinstance(value,dict):result['rooms']={**(result.get('rooms') if isinstance(result.get('rooms'),dict) else {}),**value}
        else:result[field]=value
    return result

