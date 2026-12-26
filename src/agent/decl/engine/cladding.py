"""把绝对标高的立面底稿投到本次声明，显式编辑优先。"""
import json
from collections import defaultdict
import holes, check
from declare import selected_levels


def floors(box,levels,street=None,asked=False):
    a,c=box['z']
    center=(a+c)/2
    if box['kind']=='opening':
        ground=min((l for l in levels if check.numbered(l['id'])),key=lambda l:l['z'],default=levels[0])['id']
    for l in levels:
        z,h=l['z'],l['height']
        lo,hi=max(a-z,0),min(c-z,h)
        if hi-lo<.08:continue
        if box['kind']=='opening':
            # 坡地上各面街面高低不同。门脚贴本层地面或这一面的街面都算首层，声明点了名的只要在下半层。
            near=abs(a-z)<=.95 or a-z<.6*h and (asked or street is not None and abs(a-street)<=.95)
            if l['id']!=ground or not near:continue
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
        if 'wall' in row or row.get('mask')=='opening':continue
        if row['kind']=='door':ranges=[row['door']]
        elif row['kind']=='window':ranges=[(row['from'],row['to'])]
        else:ranges=[(row.get('from',-1e8),row.get('to',1e8))]
        for k in row['selected']:
            cuts[k].extend(ranges)
    return cuts


def scoped_pieces(rect, cuts):
    """Subtract x/z rectangles without clearing other rows on this floor."""
    result=[rect]
    for u,v,lo,hi in cuts:
        remaining=[]
        for x,X,z,Z in result:
            a,c,b,d=max(x,u),min(X,v),max(z,lo),min(Z,hi)
            if a>=c or b>=d:
                remaining.append((x,X,z,Z))
            else:
                remaining.extend(((x,a,z,Z),(c,X,z,Z),(a,c,z,b),(a,c,d,Z)))
        result=[r for r in remaining if r[1]-r[0]>.08 and r[3]-r[2]>.08]
    return result


def subtract(interval,cuts):
    segments=[interval]
    for u,v in cuts:
        segments=[(x,X) for a,c in segments for x,X in ((a,min(u,c)),(max(v,a),c)) if X-x>.08]
    return segments


def bind_surfaces(b,l):
    """按实际宿主匹配墙段。并排塔楼的同一横坐标可以有几条不同深度的墙。"""
    result={}
    for side,faces in getattr(b,'surfaces',{}).items():
        j=int(side in 'EW')
        low,high=l['z'],l['z']+l['height']
        mid=(low+high)/2
        active=[f for f in faces if f['z'][0]<high and low<f['z'][1]]
        if not active:continue
        for edge in l['layout']['walls'][side]:
            x,X,_,p,q=edge
            choices=[]
            for f in active:
                a,c=f['wall']
                spans=f.get('pieces',[(f['z'][0],f['z'][1],a[j],c[j])])
                shared=sum(max(0,min(X,v)-max(x,u)) for lo,hi,u,v in spans if lo<=mid<hi)
                # 层中线偶尔正落在檐口空档。只有一部分层高存在的斜墙须有实际窗排佐证。
                partial=shared<.45*(X-x)
                if partial:
                    if not f.get('boxes'):continue
                    area=sum(max(0,min(X,v)-max(x,u))*max(0,min(high,hi)-max(low,lo))
                             for lo,hi,u,v in spans)
                    if area<.24*(X-x)*(high-low) or not any(
                            min(high,p['z'][1])>max(low,p['z'][0]) and min(X,p['x'][1])>max(x,p['x'][0])
                            for p in f['boxes']):continue
                slope=(c[1-j]-a[1-j])/(c[j]-a[j])
                if abs((q[1-j]-p[1-j])/(X-x)-slope)>.09:continue
                distance=max(abs(t[1-j]-a[1-j]-(t[j]-a[j])*slope) for t in (p,q))
                if distance<(.23 if partial else .55):choices.append((partial,distance,-shared,f['id']))
            if choices:result[edge]=min(choices)[-1]
    return result


def finer(r,index,side):
    """整面底稿在这面墙上分得更细时返回它的框，逐墙复量只补它没看到的窗。"""
    if r.get('angled') or r.get('solid') or not r['boxes']:return
    j=int(side in 'EW')
    x=sorted(p[j] for p in r['wall'])
    def inside(b):
        return all(min(q[1],w[1])-max(q[0],w[0])>.6*(q[1]-q[0]) for q,w in ((b['x'],x),(b['z'],r['z'])))
    own=[b for q in index.values() if 'wall' not in q and q['side']==side for b in q['boxes']
         if b['kind'] in ('band','window','curtain') and inside(b)]
    return own if len(own)>=1.5*len(r['boxes']) else None


def expand(b,root):
    from prepare import read
    if b.pack.get('version') not in (6,7):
        if b.directives:b.errors.append('use、drop 需要用新版重新备料')
        return
    records=read(root/'rows.json') if (root/'rows.json').exists() else []
    pending=read(root/'pending.json') if (root/'pending.json').exists() and b.pack.get('mesh_frame') else []
    index={r['id']:r for r in records if 'boxes' in r}
    boxes=[x for r in index.values() if 'wall' not in r for x in r['boxes']]
    b.surfaces=defaultdict(list)
    for old in b.pack.get('retired_rows',[]):index.setdefault(old['id'],old)
    snap(b,boxes+pending)
    review=[]
    audit=list(pending)
    for side in holes.NAMES:
        source=b.copy_faces.get(side,side)
        edits={}
        scoped=defaultdict(list)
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
                    if 'drop' in r and ('x' in r or 'z' in r):
                        try:
                            from declare import num
                            x,X=sorted(map(num,r['x']))
                            z,Z=sorted(map(num,r['z']))
                            if x>=X or z>=Z:raise ValueError
                            scoped[name,k].append((x,X,z,Z))
                        except (ValueError,TypeError,KeyError):
                            b.errors.append(key+' 局部 drop 请写 x、z 两个米制区间')
                        continue
                    edits[name,k]=(action,r.get('purpose'))
        manual=b.rows[side]
        opening_cuts=defaultdict(list)
        for row in manual:
            if row.get('mask')!='opening':continue
            for l in b.levels:
                if l['id'] not in row['selected']:continue
                lo,hi=row.get('window',row.get('glass_z',[0,l['height']]))
                if row['kind']=='window':
                    from facade import spans as window_spans
                    ranges=window_spans(row)
                else:ranges=[(row['from'],row['to'])]
                opening_cuts[l['id']].extend((x,X,l['z']+lo,l['z']+hi)for x,X in ranges)
        cuts=masks(manual)
        for name,r in index.items():
            if r['side']!=source:continue
            surface='wall' in r
            if surface:
                if source!=side:continue
                # 普通直墙沿用四面底稿。仅局部复量或指定墙号时按深度分派。
                if not (any('parent' not in p for p in r['boxes']) or
                        any(n==name for n,_ in edits) or r.get('solid') or r.get('angled') and r['boxes']):continue
                own=None if any(n==name for n,_ in edits) else finer(r,index,side)
                if own is None:b.surfaces[side].append(r)
                else:
                    surface=False
                    r=dict(r,boxes=[t for t in r['boxes'] if 'parent' not in t and sum(
                        max(0,min(t['x'][1],q['x'][1])-max(t['x'][0],q['x'][0]))
                        for q in own if abs(sum(t['z'])-sum(q['z']))<3.8)<.3*(t['x'][1]-t['x'][0])])
            group=r['boxes']
            if surface and not group:
                # 无贴图的空墙也能由墙号启用。高度沿用所选层，绝不默认在灰面开窗。
                j=int(side in 'EW')
                x,X=[pt[j] for pt in r['wall']]
                group=[holes._box(side,'curtain',x,X,*r['z'],.35)]
                group[0]['default']='none'
            asked=any(n in (name,*(p.get('parent') for p in group)) and v[0]!='none' for (n,_),v in edits.items())
            street=(b.pack.get('street',{}).get(source) or {}).get('z_m')
            for box in group:
                spots=list(floors(box,b.levels,street,asked))
                if not spots and asked and box['kind']=='opening':
                    review.append(f"{name} {box['x'][0]:.1f}–{box['x'][1]:.1f} 门脚 {box['z'][0]:.2f}m 对不上首层地面，没落上")
                for l,lo,hi in spots:
                    k=l['id']
                    edit=edits.get((name,k),edits.get((box.get('parent'),k)))
                    token,purpose=edit or (box.get('default',box['kind']),None)
                    if token=='none':continue
                    if token=='band':token='window'
                    spans=subtract(box['x'],cuts[k])
                    if spans and 'default' in box and not edit and not surface:
                        review.append(name+'→'+token)
                    shop=not edit and box.get('shop') and token in ('待认','open')
                    if shop:token='curtain'
                    if token=='待认':continue
                    local=[*scoped.get((name,k),[]),*scoped.get((box.get('parent'),k),[]),*opening_cuts[k]]
                    clipped=[(x,X,lo,hi)for x,X in spans] if not local else [
                        (a,c,z-l['z'],Z-l['z']) for x,X in spans
                        for a,c,z,Z in scoped_pieces((x,X,l['z']+lo,l['z']+hi),local)]
                    for x,X,lo,hi in clipped:
                        if X-x<.22:continue
                        kind={'louver':'window','loading':'door','open':'door'}.get(token,token)
                        use=purpose or {'open':'开放口','loading':'装卸','louver':'通风'}.get(token)
                        row=dict(side=side,selected={k},key=name,kind=kind,auto=True,confidence=box['confidence'],
                                 aperture='open' if token=='loading' else token,purpose=use)
                        if surface:row['surface']=name
                        if edit:row['edited']=True
                        if shop:
                            if box['default']=='open':
                                manual.append(dict(row,kind='door',aperture='open',purpose='开放口',
                                                   nonshop=True,door=[x,X],height=hi))
                            row.update(shop=True,inferred='推断：沿街商铺或大堂的落地开口，待核店面')
                        if box.get('inferred') and not edit:row['inferred']=box['reason']
                        if kind=='door':row.update(door=[x,X],height=hi)
                        else:
                            row.update({'from':x,'to':X})
                            if kind=='window':
                                if surface and not r['boxes']:lo,hi=.23*l['height'],.77*l['height']
                                row.update(window=[lo,hi],pitch=X-x,width=X-x,fit=False)
                            elif not edit:
                                row['glass_z']=[lo,hi]
                        manual.append(row)
                        if not surface:audit.append(dict(box,side=side,x=[x,X],z=[l['z']+lo,l['z']+hi]))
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
                # 斜墙从相邻两个面都看得见，记在一面名下，另一面也算有了。
                dx,dy=[c-a for a,c in zip(o['p1'],o['p2'])]
                if min(abs(dx),abs(dy))<.05:continue
                if s in 'NS':other='E' if (s=='S')==(dx*dy>0) else 'W'
                else:other='S' if (s=='E')==(dx*dy>0) else 'N'
                data['facades'][other].append(dict(x=sorted([o['p1'][1-j],o['p2'][1-j]]),z=[l['z']+v for v in o['z']]))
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
        if d['kind']=='curtain' or d['area']<8 or str(d['item'].get('levels','')).startswith('RF'):continue  # 幕墙与贴图缺口一起在 hints.glass_hints 排序
        item=json.dumps(d['item'],ensure_ascii=False,separators=(',',':'))
        b.review.append(f"未盖洞口 {d['area']:g}㎡，核图后可在 {d['side']} 加 "+item)
