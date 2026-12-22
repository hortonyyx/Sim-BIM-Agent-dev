"""把绝对标高的立面底稿投到本次声明，显式编辑优先。"""
import json
from collections import defaultdict
import holes, check
from declare import selected_levels


def floors(box,levels):
    a,c=box['z']
    center=(a+c)/2
    if box['kind']=='opening':
        ground=min((l for l in levels if check.numbered(l['id'])),key=lambda l:l['z'],default=levels[0])['id']
    for l in levels:
        z,h=l['z'],l['height']
        lo,hi=max(a-z,0),min(c-z,h)
        if hi-lo<.08:continue
        if box['kind']=='opening':
            if abs(a-z)>.95 or l['id']!=ground:continue
            lo=0
        elif box['kind']!='curtain' and not z<=center<z+h and hi-lo<max(.45,.25*(c-a)):
            continue
        yield l,round(lo,6),round(hi,6)


def snap(b,boxes):
    if not boxes:return
    changes=[]
    for side,rows in b.rows.items():
        for row in rows:
            if row['kind'] not in ('window','door') or row.get('exact') or 'wall' in row or 'candidate' in row:continue
            levels=[dict(id=l['id'],z=l['z'],h=l['height']) for l in b.levels if l['id'] in row['selected']]
            if not levels:continue
            a={k:row[k] for k in ('door','height','window','from','to','width','pitch') if k in row}
            a['levels']='*'
            item=dict(levels=levels,facades={side:[a]})
            _,diff=holes.snap(item,boxes)
            for d in diff:
                row.update({k:v for k,v in d['after'].items() if k!='levels'})
                changes.append(dict(d,key=row['key']))
    if changes:
        b.stats['facade_snap']=changes
        b.review.append('按贴图吸附 '+ '、'.join(d['key'] for d in changes)+'，详见 audit/result.json，保留原位加 "exact":true')


def masks(rows):
    cuts=defaultdict(list)
    for row in rows:
        if 'wall' in row:continue
        if row['kind']=='door':ranges=[row['door']]
        elif row['kind']=='window':ranges=[(row['from'],row['to'])]
        else:ranges=[(row.get('from',-1e8),row.get('to',1e8))]
        for k in row['selected']:
            cuts[k].extend(ranges)
    return cuts


def subtract(interval,cuts):
    segments=[interval]
    for u,v in cuts:
        segments=[(x,X) for a,c in segments for x,X in ((a,min(u,c)),(max(v,a),c)) if X-x>.08]
    return segments


def expand(b,root):
    from prepare import read
    if b.pack.get('version') not in (6,7):
        if b.directives:b.errors.append('use、drop 需要用新版重新备料')
        return
    records=read(root/'rows.json') if (root/'rows.json').exists() else []
    pending=read(root/'pending.json') if (root/'pending.json').exists() and b.pack.get('mesh_frame') else []
    index={r['id']:r for r in records if 'boxes' in r}
    boxes=[x for r in index.values() for x in r['boxes']]
    snap(b,boxes+pending)
    review=[]
    audit=list(pending)
    for side in holes.NAMES:
        source=b.copy_faces.get(side,side)
        edits={}
        for key,r in b.directives.get(side,[]):
            names=r['drop'] if 'drop' in r else r['use']
            names=names if isinstance(names,list) else [names]
            action='none' if 'drop' in r else r.get('as')
            if action not in ('door','open','loading','louver','window','curtain','none'):
                b.errors.append(key+' as 填 door、open、loading、louver、window、curtain 或 none')
                continue
            if 'purpose' in r and (not isinstance(r['purpose'],str) or not r['purpose'].strip()):
                b.errors.append(key+' purpose 请填用途文字')
                continue
            for name in names:
                if not isinstance(name,str) or name not in index or index[name]['side']!=source:
                    b.errors.append(key+' 请核对 '+source+' 面的底稿编号 '+str(name))
                    continue
                for k in selected_levels(r.get('levels','*'),b.levels,b.review,key,r.get('part')):
                    edits[name,k]=(action,r.get('purpose'))
        manual=b.rows[side]
        cuts=masks(manual)
        for name,r in index.items():
            if r['side']!=source:continue
            for box in r['boxes']:
                for l,lo,hi in floors(box,b.levels):
                    k=l['id']
                    token,purpose=edits.get((name,k),(box.get('default',box['kind']),None))
                    if token=='none':continue
                    if token=='band':token='window'
                    spans=subtract(box['x'],cuts[k])
                    if spans and 'default' in box and (name,k) not in edits:
                        review.append(name+'→'+token)
                    if token=='待认':continue
                    for x,X in spans:
                        if X-x<.22:continue
                        kind={'louver':'window','loading':'door','open':'door'}.get(token,token)
                        use=purpose or {'open':'开放口','loading':'装卸','louver':'通风'}.get(token)
                        row=dict(side=side,selected={k},key=name,kind=kind,auto=True,confidence=box['confidence'],
                                 aperture='open' if token=='loading' else token,purpose=use)
                        if kind=='door':row.update(door=[x,X],height=hi)
                        else:
                            row.update({'from':x,'to':X})
                            if kind=='window':
                                row.update(window=[lo,hi],pitch=X-x,width=X-x,fit=False)
                            elif not (name,k) in edits:
                                row['glass_z']=[lo,hi]
                        manual.append(row)
                        audit.append(dict(box,side=side,x=[x,X],z=[l['z']+lo,l['z']+hi]))
        gray=[]
        for l in b.levels:
            if any(min(c,l['z']+l['height'])-max(a,l['z'])>.48*l['height'] for a,c in b.pack.get('grey',{}).get(side,[])):
                gray.append(l['id'])
        if gray:b.review.append(f'{side} {check.ranges(gray)} 灰面无贴图底稿，请看相邻面核窗')
    if review:b.review.append('首层开口暂定 '+ '、'.join(review)+'，请核车道、门和店面')
    return audit


def audit(b,boxes):
    from facade import SIDES
    # 用宿主裁切、消重后的洞口，不拿声明的意向范围充作已覆盖面积。
    data=dict(levels=[],facades={s:[] for s in SIDES})
    for l in b.levels:
        data['levels'].append(dict(id=l['id'],z=l['z'],h=l['height']))
        for o in l['opens']:
            if o['other_space'] is not None:continue
            for s,name in SIDES.items():
                if not any(name+' ' in r for r in o['source_refs']):continue
                j=int(s in 'EW')
                data['facades'][s].append(dict(x=sorted([o['p1'][j],o['p2'][j]]),z=[l['z']+v for v in o['z']]))
    # 显式清墙是有意为之，不反复建议补回。
    for s,rows in b.rows.items():
        for r in rows:
            if r['kind']!='blank':continue
            for l in b.levels:
                if l['id'] in r['selected']:
                    data['facades'][s].append(dict(x=[r.get('from',-1e8),r.get('to',1e8)],z=[l['z'],l['z']+l['height']]))
    gaps=holes.missed(data,boxes)
    b.stats['missed']=gaps
    for d in gaps:
        item=json.dumps(d['item'],ensure_ascii=False,separators=(',',':'))
        b.review.append(f"未盖洞口 {d['area']:g}㎡，核图后可在 {d['side']} 加 "+item)
