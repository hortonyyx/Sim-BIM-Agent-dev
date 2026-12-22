"""从成品重算；轿厢、车位等定稿不存的数由声明和空间表核对。"""
from collections import defaultdict
import re
from shapely.geometry import Polygon

NAMES=dict(floors_above='地上层数',floors_below='地下层数',height='总高',floor_height='层高',
           area='面积',rooms='房间数',lifts='轿厢数',parking='车位数',other='数量')
KEYS={**{k:k for k in NAMES},'floors':'floors_above','basements':'floors_below'}

def selection(B,c):
    scope=set(c.get('where',[]))
    spaces=[s for s in B['spaces'] if s['id'] in scope]
    allowed={i for s in spaces for i in s['floors']}
    return [f for f in B['floors'] if not scope or {f['id'],f['part']} & scope or f['id'] in allowed],spaces

def quantity(B,c):
    floors,spaces=selection(B,c)
    z={l['id']:l['z'] for l in B['levels']}
    zero=B['site']['zero_level']
    what=c['what']
    if what in ('floors_above','floors_below'):
        return len({z[f['level']] for f in floors if (z[f['level']]+f['height']/2>zero)==(what=='floors_above')})
    if what=='height' and floors:
        return round(max(z[f['level']]+f['height'] for f in floors)-min(z[f['level']] for f in floors),3)
    if what=='area':
        return sum(Polygon(p['outer'],p.get('holes',[])).area for f in floors for p in f['outline'])
    if what=='floor_height':return sorted({f['height'] for f in floors})
    if what=='rooms':
        if spaces:return len(spaces)
        ids={f['id'] for f in floors}
        return sum(1 for s in B['spaces'] if ids.intersection(s['floors']) and
                   s['function'].split('.')[0] not in ('shaft','stair','circulation','void'))

def levels(b,B,spec):
    import declare
    pairs=list(zip(b.levels,B['floors']))
    part=spec.get('part')
    if part is not None:pairs=[(l,f) for l,f in pairs if part in (l['part'],f['part'])]
    expr=spec.get('levels','*')
    if expr!='*':
        names=set()
        for v in expr if isinstance(expr,list) else [expr]:
            for group in re.split('[,，、]',str(v)):
                ends=re.split('[-~至–—]',group)
                if len(ends)==1:names.add(declare.fid(group));continue
                a,z=map(declare.fid,ends)
                # 在已有层上选，保留跳号、地库和多塔的前缀。
                x,y=[re.fullmatch(r'(.*?)(\d+)',i) for i in (a,z)]
                if x and y and x[1]==y[1]:
                    lo,hi=sorted((int(x[2]),int(y[2])))
                    for l,_ in pairs:
                        m=re.fullmatch(r'(.*?)(\d+)',l['id'])
                        if m and m[1]==x[1] and lo<=int(m[2])<=hi:names.add(l['id'])
                else:
                    ids=[l['id'] for l,_ in pairs]
                    i,j=sorted((ids.index(a),ids.index(z)))
                    names.update(ids[i:j+1])
        pairs=[(l,f) for l,f in pairs if l['id'] in names or f['label'] in names]
    if not pairs:raise ValueError('核数范围')
    return [f['id'] for _,f in pairs]

def expand(b,B,spec,units=False):
    import declare,ledger
    warn=b.data['delivery']['warn']
    if spec is None:return
    if not isinstance(spec,dict):warn.add('核数格式');return
    if spec.keys()-KEYS.keys()-{'levels','part','role'}:warn.add('核数字段')
    try:scope=levels(b,B,spec)
    except (ValueError,TypeError):warn.add('核数范围');return
    role=ledger.string(spec.get('role'))
    if 'role' in spec:
        if not role:warn.add('房间用途');return
        if role not in declare.TYPES and not any(k.startswith(role+'.') for k in declare.TYPES):
            try:role={'lift':'shaft.lift','elevator':'shaft.lift'}.get(role) or declare.CAT['old_codes'][declare.role_name(role)]
            except (ValueError,KeyError):warn.add('房间用途');return
    for key,value in spec.items():
        if key not in KEYS:continue
        what=KEYS[key]
        if not ledger.number(value) or value<0:warn.add('核对值');continue
        selected=scope
        matches=[]
        if role:
            matches=[s for s in B['spaces'] if s['function']==role or s['function'].startswith(role+'.')]
            if units and what=='rooms':
                # 未划分的余区不另计为一个出租单元。
                matches=[s for s in matches if s['id'] not in getattr(b,'rest_ids',())]
            if what!='rooms':
                at={i for s in matches for i in s['floors']}
                selected=[i for i in scope if i in at]
        per_floor=what=='rooms' and 'levels' in spec
        for group in ([[i] for i in selected] if per_floor else [selected]):
            check=dict(what=what,value=value)
            if role and what=='rooms':
                found=[s['id'] for s in matches if set(group).intersection(s['floors'])]
                if found:check['where']=found
                else:
                    # 空集合不能用 where=[] 表示（定稿中它是整栋）。
                    yield check,group,0
                    continue
            elif not group:
                yield check,scope,0
                continue
            elif role or 'levels' in spec or 'part' in spec:check['where']=group
            yield check,group,None

def storeys(B,c,n):
    """屋顶机房层、夹层算不算一层，各家口径不同，扣掉后对得上也算数。"""
    z={l['id']:l['z'] for l in B['levels']}
    rows=[f for f in selection(B,c)[0] if z[f['level']]+f['height']/2>B['site']['zero_level']]
    roof,mezz=[len({z[f['level']] for f in rows if re.match(p,str(f['label']),re.I)}) for p in (
        r'R(?:F.*|P|\d*)?$|ROOF|天台|天面|屋面|屋顶|.*机房',r'M(?:F|\d*)$|MEZZ|COCKLOFT|夹层|閣樓|阁楼')]
    return {n,n-roof,n-mezz,n-roof-mezz}

def report(b,B,c,ids,prior):
    from syntax import total
    what=c['what']
    floors,spaces=selection(B,c)
    scope={f['id'] for f in floors}
    members=spaces or [s for s in B['spaces'] if scope.intersection(s['floors'])]
    if what=='lifts':
        cars=b.data['delivery']['cars']
        lifts={ids[s['id']].split(':')[-1] for s in members if s['function']=='shaft.lift'}
        return sum(cars.get(name,1) for name in lifts)
    if what=='parking':
        if not any(s['function'].startswith('parking.') for s in members):return 0
        rows=[l for l,f in zip(b.levels,B['floors']) if f['id'] in scope]
        counts=b.counts.get('parking')
        per=[total(l.get('parking')) for l in rows]
        if any(v is not None for v in per):
            parking={i for s in members if s['function'].startswith('parking.') for i in s['floors']}
            return sum(total(l.get('parking')) or 0 for l,f in zip(b.levels,B['floors']) if f['id'] in scope & parking)
        if isinstance(counts,dict) and any(l['id'] in counts for l in rows):
            return sum(total(counts.get(l['id'])) or 0 for l in rows)
        if len(scope)==len(B['floors']) and total(counts) is not None:return total(counts)
        return total(prior.get('value')) or 0
    if what=='other':return prior.get('value')
    return quantity(B,c)

def ranges(values):
    runs=[]
    for v in dict.fromkeys(values):
        m=re.fullmatch(r'(.*?)(\d+)',v)
        if runs and m and runs[-1][2]==(m[1],int(m[2])-1):runs[-1][1]=v
        else:runs.append([v,v,None])
        if m:runs[-1][2]=(m[1],int(m[2]))
    return '、'.join(a if a==z else a+'–'+z for a,z,_ in runs)

def advice(b,B,c,labels):
    what,target=c['what'],c['value']
    actual=quantity(B,c)
    floors=selection(B,c)[0]
    if not floors or not actual:return
    scope={labels[x['id']] for x in floors}
    chosen=[l for l in b.levels if l['id'] in scope]
    if what=='height':
        top=max(chosen,key=lambda l:l['z']+l['height'])
        old=top['height']
        h=round(old+target-actual,3)
        if h>0:
            split='单列末层，' if sum(l['index']==top['index'] for l in b.levels)>1 else ''
            return f"总高 {actual:.2f} m，材料 {target:.2f} m。要对上可{split}把 {top['id']} 的 h 从 {old:.2f} 改成 {h:.2f}"
        return f"总高 {actual:g} m，材料 {target:g} m。各层 h 按比例乘 {target/actual:.5f}"
    if what=='floor_height':
        diff=[l['id'] for l in chosen if abs(l['height']-target)>.002]
        return f'层高 {ranges(diff)}，材料 {target:g} m，可改为 "h":{target:g}'
    if what=='area':
        return f'面积 {actual:.2f} ㎡，材料 {target:g} ㎡，差 {target-actual:+.2f} ㎡。若同口径，各层平面长宽乘 {(target/actual)**.5:.5f}'

def verify(B,T,E,private=None,labels=None,building=None):
    items=T['items']
    replaced={i for v in items for i in v.get('replaces',[])}
    conflicts={i for v in E['conflicts'] if v.get('text') for i in v.get('items',[])}
    pending=[]
    errors=defaultdict(list)
    sources=defaultdict(list)
    for item in items:
        i=item['id']
        c=item.get('check')
        if i in replaced or item['nature']=='guess' or not c:continue
        request=item['nature']=='request'
        if not request and i in conflicts:continue
        r=(private or {}).get(i,{})
        actual=quantity(B,c) if not r.get('empty_scope') else 0
        if actual is None:actual=r.get('value')
        if actual is None:
            pending.append(i)
            continue
        what=c['what']
        target=c['value']
        tolerance=.02*target if what=='area' else .002 if what in ('height','floor_height') else 0
        floors=selection(B,c)[0]
        for value in actual if isinstance(actual,list) else [actual]:
            if abs(value-target)<=tolerance+1e-9:continue
            if what=='floors_above' and target in storeys(B,c,value):continue
            names=[(labels or {}).get(f['id'],f['label']) for f in floors if what!='floor_height' or f['height']==value]
            key=request,what,target,value,r.get('role','')
            errors[key].extend(r.get('levels') if r.get('empty_scope') or what=='rooms' and r.get('levels') else names)
            sources[key].append('facts['+str(r['fact'])+']' if 'fact' in r else i)
    if errors:
        messages=[]
        for (request,what,target,value,role),names in errors.items():
            source='用户要求' if request else '材料读到'
            action='改模型达到要求，或核对原话并更正抄录范围和数值' if request else '改模型与材料一致，或在 conflicts 写明取舍并用 facts 指向该条'
            if building:
                count=int(target)
                delta=int(target-value)
                if what=='rooms':action=f'按图调整 {role} 的分间数 {delta:+d}，整排等分可写 "split":{count}'
                if what=='parking':action=f'按停车层分配 {count} 位，整栋合计写 "counts":{{"parking":{count}}}'
                if what=='lifts':
                    rows=[(n,*building.lift_size(n)) for n in building.car_names if n in building.cores]
                    action=('现在 '+'、'.join(f'{n}（{x:.1f}×{y:.1f} 米）{building.cars.get(n,1)} 部' for n,x,y,_ in rows[:12])
                            +'。一块井里画了几部就写 "cars":几，漏的井按图补' if rows else f'按图列出 {count} 部，单井写 "role":"shaft.lift","cars":1')
                if what in ('floors_above','floors_below'):
                    action=f'层数调整 {delta:+d}，连续层可写 "id":"'+('B1-B'+str(count) if what=='floors_below' else 'G-F'+str(count-1))+'"' if count>1 else '按图收至单层 "id":"G"' if count else '删除该范围内的楼层'
                if what in ('height','floor_height','area'):
                    action=advice(building,B,dict(what=what,value=target,where=[f for f,n in labels.items() if n in names]),labels) or action
                    action=action.replace('材料','要求')
            origin='、'.join(dict.fromkeys(sources[request,what,target,value,role]))
            messages.append(f"{origin} {ranges(names) or '全楼'} {role}{NAMES[what]}，{source} {target:g}，现在 {value:g}。{action}")
        raise ValueError('\n'.join(messages))
    return pending
