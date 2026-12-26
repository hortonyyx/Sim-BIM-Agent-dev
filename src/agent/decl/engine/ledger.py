"""把工作声明的简记整理成定稿字段，保留每次变化的原始抄录。"""
import json,math,re
from datetime import datetime
from pathlib import Path
import intake,syntax,quantities

def string(v):
    return v.strip() if isinstance(v,str) else ''

def number(v):
    return type(v) in (int,float) and math.isfinite(v)

def many(v):
    return v if isinstance(v,list) else [] if v is None else [v]

def obj(v):
    return v if isinstance(v,dict) else {}

def keep(v,fields,warn):
    if not isinstance(v,dict) or obj(v).keys()-set(fields.split()):warn.add('未知字段')
    return {k:x for k,x in obj(v).items() if k in fields.split()}

def words(ws,pack,warn):
    path=ws/'pack/intake.json'
    said=pack.get('said',[])
    if path.is_file():
        original=json.loads(path.read_bytes()).get('said',said)
        if original!=said:warn.add('原话已按备料恢复')
        said=original
    rows=[]
    for n,x in enumerate(many(said),1):
        q=keep(x,'id time text asked about revision excerpt',warn) if isinstance(x,dict) else dict(text=x)
        if not string(q.get('text')):
            warn.add('原话空行')
            continue
        if not string(q.get('id')) or any(r['id']==q['id'] for r in rows):
            q['id']='Q'+str(n)
            while any(r['id']==q['id'] for r in rows):q['id']+='_'
        try:datetime.fromisoformat(q.get('time'))
        except (ValueError,TypeError):q['time']=intake.stamp()
        rows.append(q)
    pack['said']=rows

def prepare(ws,pack,data):
    warn=set()
    words(ws,pack,warn)
    extra={k:data.pop(k) for k in ('facts','guesses','conflicts','about','delivery','inputs') if k in data}
    log=ws/'audit/reading.jsonl'
    snapshot=dict(said=pack['said'],declaration=extra)
    previous=None
    if log.exists():
        with log.open(encoding='utf-8-sig') as f:
            for line in f:
                if line.strip():previous=line
    try:last=json.loads(previous) if previous else {}
    except ValueError:last={};warn.add('旧抄录末行有误')
    if last.get('declaration')!=extra or last.get('said')!=pack['said']:
        with log.open('a',encoding='utf8') as f:
            f.write(json.dumps(dict(snapshot,time=intake.stamp()),ensure_ascii=False)+'\n')
    fields='name title description revision items reports unparsed omit_originals inputs north zero_level coordinate_system place scale_known parts spaces groups shades roof_areas escalators records assumptions conflicts apertures ground materials material_rules patches'
    c=keep(extra.get('delivery',{}),fields,warn)
    if 'inputs' in extra:c['inputs']={**c.get('inputs',{}),**obj(extra['inputs'])}
    about=keep(extra.get('about',{}),'name address zero crs',warn)
    for key,dest in [('name','name'),('zero','zero_level')]:
        if key in about:c[dest]=about[key]
    if 'address' in about:c['place']={'name':about['address']}
    if 'crs' in about:c['coordinate_system']=dict(crs=about['crs'])
    text=' '.join([q['text'] for q in pack['said']]+[str(f.get('say','')) for f in extra.get('facts',[]) if isinstance(f,dict)])
    if not re.search(r'±\s*0|正负零|正負零|水平基准|高程基准|标高基准|datum',text,re.I):c.pop('zero_level',None)
    for k in ('reports','inputs','parts','spaces','materials','ground','place','coordinate_system'):
        if k in c and not isinstance(c[k],dict):warn.add(k);c.pop(k)
    for k in ('groups','shades','roof_areas','escalators','apertures','material_rules','patches','records','items'):
        if k not in c:continue
        rows=[v for v in many(c[k]) if isinstance(v,dict)]
        if rows!=c[k]:warn.add(k)
        c[k]=rows
    for k in ('name','title','description','revision','north','zero_level','scale_known','omit_originals'):
        if k not in c:continue
        if k in ('north','zero_level'):ok=number(c[k])
        elif k in ('scale_known','omit_originals'):ok=isinstance(c[k],bool)
        elif k=='revision':ok=re.fullmatch(r'\d+(\.\d+)*',string(c[k]))
        else:ok=string(c[k])
        if not ok:warn.add(k);c.pop(k)
    if 'north' in c:c['north']%=360
    if 'coordinate_system' in c:
        c['coordinate_system']=keep(c['coordinate_system'],'crs from height_datum',warn)
    place=keep(c.get('place',{}),'name lat lon',warn)
    for k,v in list(place.items()):
        if not (string(v) if k=='name' else number(v) and abs(v)<=(90 if k=='lat' else 180)):
            warn.add('地点');del place[k]
    c['place']=place
    c['facts']=many(extra.get('facts'))
    c['assumptions']=many(c.get('assumptions'))+many(extra.get('guesses'))
    c['conflicts']=many(c.get('conflicts'))+many(extra.get('conflicts'))
    c['cars']={}
    for plan in obj(data.get('plans')).values():
        for name,core in obj(obj(plan).get('core')).items():
            if 'cars' not in obj(core):continue
            n=core.pop('cars')
            if type(n)==int and n>0:c['cars'][name]=n
            else:warn.add('轿厢数按一台')
    if 'counts' in data:
        issues=[]
        data['counts']=syntax.normalize_counts(data['counts'],issues,issues)
        if issues:warn.add('counts')
    if 'notes' in data and (not isinstance(data['notes'],(list,str)) or not all(string(x) for x in many(data['notes']))):
        data['notes']=[x for x in many(data['notes']) if string(x)]
        warn.add('notes')
    for key in ('facts','guesses','conflicts'):
        if key in extra and not isinstance(extra[key],list):warn.add(key)
    for key in ('items','reports','records','inputs'):
        if key in c and not c[key] and obj(extra.get('delivery')).get(key):warn.add(key)
    c['warn']=warn
    return c

def resolve(b,docs):
    c=b.data['delivery']
    warn=c['warn']
    said={q['id'] for q in b.pack['said']}
    aliases={}
    for d in docs:
        aliases[d['name']]=dict(input=d['name'])
        aliases[Path(d['path']).name]=dict(input=d['name'])
        for path in d.get('files',[]):
            f=Path(path)
            if f.suffix not in ('.png','.webp'):continue
            if f.name.startswith(d['name']+'-'): f=Path(f.name[len(d['name'])+1:])
            ref=dict(input=d['name'])
            if d['type']=='pdf' and f.stem.isnumeric():ref['page']=int(f.stem)
            else:ref['where']=f.name
            aliases[d['name']+'-'+f.name]=ref
    def refs(values):
        result=[]
        for v in many(values):
            row=obj(v)
            src=string(row.get('input',v))
            if src in said:ref=dict(input='words',where=src)
            elif src=='words' and string(row.get('where')) in said:ref=dict(input=src,where=row['where'])
            else:
                match=re.fullmatch(r'(.+)#(\d+)',src)
                name=match[1] if match else src
                if name not in aliases:warn.add('出处');continue
                ref=aliases[name].copy()
                page=int(match[2]) if match else row.get('page')
                if type(page)==int and page>0:ref['page']=page
                elif page is not None:warn.add('页码')
                if string(row.get('where')):ref['where']=row['where']
            if ref not in result:result.append(ref)
        return result
    if c.get('inputs',{}).keys()-aliases.keys():warn.add('未找到的资料')
    c['resolve']=refs
    return aliases

def record(c,row):
    warn=c['warn']
    v=keep(row,'basis support refs confidence note rejected',warn)
    refs=c['resolve'](v.get('refs'))
    basis=string(v.get('basis')) or ('observed' if refs else 'inferred')
    if basis not in ('user','observed','inferred','derived') or (basis!='inferred' and not refs):
        warn.add('依据');return {}
    result=dict(basis=basis)
    if refs:result['refs']=refs
    if string(v.get('note')):result['note']=v['note']
    if 'support' in v:
        if v['support'] in ('measured','partial','analogy') and basis!='user':result['support']=v['support']
        else:warn.add('依据档位')
    if 'confidence' in v:
        n=v['confidence']
        if type(n)==int and 1<=n<=5 and (basis!='user' or n==5):result['confidence']=n
        else:warn.add('置信度')
    for x in many(v.get('rejected')):
        others=c['resolve'](obj(x).get('refs'))
        if others and (string(obj(x).get('value')) or number(obj(x).get('value'))):
            result.setdefault('rejected',[]).append(dict(value=x['value'],refs=others))
        else:warn.add('未采用的依据')
    return result

def expand(ws,b,B,T,ids):
    c=b.data['delivery']
    warn=c['warn']
    refs=c['resolve']
    labels={f['id']:l['id'] for l,f in zip(b.levels,B['floors'])}
    known=set(labels)|set(ids)|{p['id'] for p in B['parts']}
    used={'site'}|known|{q['id'] for q in T['said']}
    reports={}
    aliases={}
    facts=[]
    hidden=set()
    items=T['items']=[]
    seq=0
    def add(raw,index=None):
        nonlocal seq
        new=index is not None
        if new:
            raw=keep(raw,'say from want check',warn)
            facts.append([])
        else:raw=keep(raw,'id text nature from refs replaces check',warn)
        text=string(raw.get('say' if new else 'text'))
        if 'want' in raw and not isinstance(raw['want'],bool):warn.add('要求标记')
        if not text:
            warn.add('空条目')
            if not obj(raw.get('check')):return
            text='核对 '+json.dumps(raw['check'],ensure_ascii=False)
        nature=('request' if raw.get('want') is True else 'fact') if new else raw.get('nature','fact')
        if nature not in ('fact','request','guess'):nature='fact';warn.add('条目类别')
        base=dict(text=text,nature=nature)
        links=refs(many(raw.get('from'))+many(raw.get('refs')))
        for ref in links:
            if ref['input']=='words':base.setdefault('from',[]).append(ref['where'])
            else:base.setdefault('refs',[]).append(ref)
        if not links:
            match=[q['id'] for q in T['said'] if text in q['text']]
            if len(match)==1:base['from']=match;links=refs(match);warn.add('按原话补出处')
            else:warn.add('缺出处的条目只留底核数')
        key=string(raw.get('id'))
        prior=obj(c.get('reports',{}).get(key))
        if key in c.get('reports',{}) and not prior:warn.add('报数')
        if prior.keys()-{'value','where','capacity','note'}:warn.add('报数字段')
        if 'value' in prior and not number(prior['value']):warn.add('报数');prior={}
        for old in many(raw.get('replaces')):
            if string(old) in aliases and aliases[old] not in hidden:base.setdefault('replaces',[]).append(aliases[old])
            else:warn.add('取代关系')
        checks=[]
        spec=raw.get('check')
        if new:
            if isinstance(spec,dict) and 'floor_height' in spec and not {'part','levels','role'}.intersection(spec):
                # 紧接明确标注的标准层范围时，沿用同段，绝不按目标值挑层。
                prev=obj(c['facts'][index-1]) if index else {}
                scope=obj(prev.get('check')).get('levels')
                if scope and '标准层' in string(prev.get('say')) and not re.search('整栋|全楼|所有层',text):
                    spec=dict(spec,levels=scope)
                    b.review.append(f"facts[{index}] 层高沿用上一条标准层 {scope}，如涉及全楼请明确范围")
            checks=list(quantities.expand(b,B,spec,units='单元' in text))
        elif spec is not None and nature!='guess':
            test=keep(spec,'what value where',warn)
            what=quantities.KEYS.get(string(test.get('what')))
            value=test.get('value')
            where=many(test.get('where'))
            if what and number(value) and value>=0 and all(string(i) in known for i in where):
                checks=[(dict(what=what,value=value,**({'where':where} if where else {})),[],None)]
            else:warn.add('核对值或范围')
        for check,group,empty in checks or [(None,[],None)]:
            i=key
            if not i or i in used or re.fullmatch(r'(?:[ABCEFGHKLMNOPRSUVD]\d+)(?:\.\d+)?',i):
                if key:warn.add('条目编号')
                seq+=1
                while 'I'+str(seq) in used:seq+=1
                i='I'+str(seq)
            used.add(i)
            if key:aliases[key]=i
            if new:facts[index].append(i)
            if not links:hidden.add(i)
            item=dict(base,id=i)
            items.append(item)
            r=reports[i]=dict(note=string(prior.get('note')) or text)
            if check:
                item['check']=check
                r['where']=check.get('where',[])
                if new:
                    r['levels']=[labels[x] for x in group]
                    if 'role' in spec:
                        import declare
                        role=string(spec['role'])
                        r['role']=declare.TYPES.get(role,declare.TYPES.get(role+'.general',{})).get('zh',role)
                    r['fact']=index
                if empty is not None:r.update(empty_scope=True,value=empty)
                else:
                    actual=quantities.report(b,B,check,ids,prior)
                    if actual is not None:r['value']=actual
                    else:warn.add('未核的旧式其他数量')
    for x in c.get('items',[]):add(x)
    for n,x in enumerate(c['facts']):add(x,n)
    for k in ('assumptions','conflicts'):
        out=[]
        for x in c[k]:
            v=keep(x,'say facts text targets items refs from id',warn) if isinstance(x,dict) else dict(text=x)
            text=string(v.get('say',v.get('text')))
            if not text:warn.add('空假定或冲突');continue
            row=dict(text=text)
            if v.get('targets'):row['targets']=many(v['targets'])
            links=refs(many(v.get('refs'))+many(v.get('from')))
            if k=='conflicts':
                targets=[]
                for i in many(v.get('facts')):
                    if type(i)==int and 0<=i<len(facts):targets.extend(facts[i])
                    else:warn.add('冲突序号')
                for i in many(v.get('items')):
                    if string(i) in aliases:targets.append(aliases[i])
                    else:warn.add('冲突条目')
                if targets:
                    row['items']=list(dict.fromkeys(targets))
                    for item in items:
                        if item['id'] in targets:
                            for link in refs(item.get('from',[])+item.get('refs',[])):
                                if link not in links:links.append(link)
            if links:row['refs']=links
            out.append(row)
        c[k]=out
    if c.get('reports',{}).keys()-aliases.keys():warn.add('多余报数')
    c['reports']=reports
    (ws/'audit/reports.json').write_text(json.dumps(reports,ensure_ascii=False,allow_nan=False),encoding='utf8')
    import rescue
    rescue.observations(b,B,items,c,reports,labels)
    try:quantities.verify(B,T,c,reports,labels,b)
    except ValueError as exc:
        b.errors.extend(str(exc).splitlines())
        return
    for row in c['conflicts']:
        if 'items' in row:row['items']=[i for i in row['items'] if i not in hidden]
    T['items']=[v for v in items if v['id'] not in hidden]
    for v in T['items']:
        if reports[v['id']].get('empty_scope'):
            v.pop('check',None)
            warn.add('空范围已在内部核数')

def materials(c):
    warn=c['warn']
    palette={}
    for key,entry in c.get('materials',{}).items():
        v=keep(entry,'category description tone thickness stated evidence',warn)
        if 'category' in v and string(v['category']) not in CATEGORIES:
            warn.add('材料类别');v.pop('category')
        if 'description' in v and not string(v['description']):
            warn.add('材料描述');v.pop('description')
        if 'tone' in v and v['tone'] not in ('light','medium','dark'):
            warn.add('材料色调');v.pop('tone')
        if 'thickness' in v and not (number(v['thickness']) and v['thickness']>0):
            warn.add('材料厚度');v.pop('thickness')
        if 'evidence' in v:
            evidence=record(c,v.pop('evidence'))
            if evidence:v['evidence']=evidence
        if 'stated' in v:
            statements=[s for s in many(v['stated']) if string(s)]
            if statements and v.get('evidence',{}).get('basis') in ('user','observed'):v['stated']=statements
            else:warn.add('性能缺原文或出处');v.pop('stated')
        palette[key]=v
    c['materials']=palette
    rules=[]
    for raw in c.get('material_rules',[]):
        rule=keep(raw,'entry slot regions faces facades',warn)
        if string(rule.get('entry')) not in palette or rule.get('slot') not in ('body','exterior'):
            warn.add('材料规则');continue
        for key in ('regions','faces','facades'):rule[key]=many(rule.get(key))
        rules.append(rule)
    c['material_rules']=rules

CATEGORIES=set('concrete masonry light_partition sandwich metal timber finish planting glass_clear glass_tinted glass_reflective glass_opaque translucent other unknown'.split())

def associations(c,B):
    """过滤可选的索引和参数。实际轮廓、开口和遮挡仍交给几何检查。"""
    warn=c['warn']
    spaces={s['id']:s['floors'] for s in B['spaces']}
    groups=[]
    for raw in B['groups']:
        row=keep(raw,'id kind name spaces',warn)
        members=[v for v in many(row.get('spaces')) if string(v) in spaces]
        if members!=row.get('spaces'):warn.add('空间分组')
        if not members or row.get('kind') not in ('suite','fire_compartment') or not string(row.get('name')):
            warn.add('空间分组');continue
        groups.append(dict(row,spaces=members))
    B['groups']=groups
    escalators=[]
    for raw in B['escalators']:
        ends=many(raw.get('ends'))
        if (len(ends)==2 and all(string(obj(e).get('floor')) in spaces.get(string(obj(e).get('space')),[]) for e in ends)
                and ends[0]['floor']!=ends[1]['floor']):
            escalators.append(keep(raw,'id ends',warn))
        else:warn.add('扶梯两端')
    B['escalators']=escalators
    for ap in c.get('apertures',[]):
        if 'operable' in ap and type(ap['operable'])!=bool:warn.add('可开启');ap.pop('operable')
        if 'motion' in ap and (ap.get('operable') is False or ap['motion'] not in ('side_hung','top_hung','bottom_hung','sliding','pivot','other')):
            warn.add('开启方式');ap.pop('motion')
        if 'operable_share' in ap and not (ap.get('operable') and number(ap['operable_share']) and 0<ap['operable_share']<=1):
            warn.add('可开启比例');ap.pop('operable_share')
    for key,line in list(c.get('ground',{}).items()):
        if not (isinstance(line,list) and len(line)>=2 and all(isinstance(p,list) and len(p)==2 and all(map(number,p)) for p in line)
                and all(a[0]<=b[0] for a,b in zip(line,line[1:]))):
            warn.add('地面线');del c['ground'][key]
