"""定稿核对补项。只读成品，和编译器不共享几何数据。"""
import overlay
from pathlib import Path,PurePosixPath
from datetime import datetime
from collections import defaultdict,Counter
import json,math,re
import shapely as sh
from quantities import verify
from identical import identical

def require(ok,message):
    if not ok:raise ValueError(message)

def walk(x):
    if isinstance(x,dict):
        for v in x.values():walk(v)
    elif isinstance(x,list):
        for v in x:walk(v)
    else:require(x is not None and (not isinstance(x,float) or math.isfinite(x)),'空值或非有限数字')

def fields(x,allowed):
    extra=x.keys()-set(allowed.split())
    require(not extra,f"{x.get('id','')} 非定稿字段 {extra}")

def checks(B,M,E,P,T):
    for x in (B,M,E,P,T):walk(x)
    head='format file model revision package '
    require(B['format']=='sim-bim/1' and all(isinstance(B[k],str) and B[k].strip() for k in head.split()),'文件头')
    schema=dict(parts='name uses year_built',levels='z',floors='part level label height outline identical_group',
        spaces='name floors function mix sections ceiling_height semi_outdoor',groups='name kind spaces',
        escalators='ends',faces='space kind polygon regions',openings='kind regions polygon operable motion operable_share origin',
        facades='name baseline ground_line',shades='kind polygon on array open_ratio cavity_depth',roof_areas='regions use polygon')
    fields(B,head+'name site '+' '.join(schema))
    fields(M,head+'entries regions patches openings shades')
    fields(E,head+'records assumptions conflicts')
    fields(T,'said items')
    for k in ('parts','levels','floors','spaces','faces'):require(B[k],'空表 '+k)
    ids={'site'}
    for key,allowed in schema.items():
        for x in B[key]:
            fields(x,'id '+allowed)
            ids.add(x['id'])
    for x in [*M['entries'],*M['patches'],*E['records'],*E['assumptions'],*E['conflicts']]:ids.add(x['id'])
    fields(B['site'],'y_axis_azimuth zero_level place georef')
    require(0<=B['site']['y_axis_azimuth']<360,'北向范围')
    place=B['site'].get('place',{})
    fields(place,'name lat lon')
    require(abs(place.get('lat',0))<=90 and abs(place.get('lon',0))<=180,'经纬度')
    if 'georef' in B['site']:
        g=B['site']['georef']
        fields(g,'origin grid_azimuth crs height_datum')
        require(len(g['origin'])==2+int('height_datum' in g) and g['crs'] and 0<=g['grid_azimuth']<360,'地理参照')
    R={r['id']:(f,r) for f in B['faces'] for r in f['regions']}
    ids.update(R)
    semi={s['id'] for s in B['spaces'] if s.get('semi_outdoor')}
    for k in ('title','name','description','created'):require(P[k].strip(),'清单 '+k)
    datetime.fromisoformat(P['created'])
    sources={r['name']:r for r in P['resources']+P.get('omitted',[]) if r['role']=='input'}
    for d in sources.values():
        require(d['what'] and isinstance(d['used'],bool),'资料说明')
        require(set(d.get('covers',[]))<={x['id'] for x in B['floors']+B['parts']},'资料范围')
    for f,r in R.values():
        fields(r,'id boundary adjacent polygon open facade')
        require(('polygon' in r)==(len(f['regions'])>1),'单区不写 polygon '+r['id'])
        if 'open' in r:require(r['open'] is True,'open 仅写 true')
        if 'adjacent' in r:require(R[r['adjacent']][0]['space']!=f['space'],'空间自连')
        if 'facade' in r:
            peer=R.get(r.get('adjacent'))
            require(f['kind']=='wall' and (r['boundary']=='outdoor' or peer and peer[0]['space'] in semi),'非外墙立面')
    origins=Counter()
    for o in B['openings']:
        if 'origin' in o:origins[o['origin']]+=1
        if 'operable' in o:require(type(o['operable'])==bool,'operable 只接受布尔值')
        if 'motion' in o:require(o.get('operable') is not False,'开启状态冲突')
        isopen=R[o['regions'][0]][1].get('open')
        require(not isopen or o['kind']=='door','虚边界开口 '+o['id'])
        require((o['id'] in M['openings'])==(not isopen and o['kind']!='void'),'开口材料 '+o['id'])
    require(all(v>1 for v in origins.values()),'未切开口有 origin')
    for x in B['facades']:
        line=x['ground_line']
        require(len(x['baseline'])>=2 and len(line)>=2 and all(a[0]<=b[0] for a,b in zip(line,line[1:])),'地面线 '+x['id'])
    for h in B['shades']:
        require(h['id'] in M['shades'] and 0<=h.get('open_ratio',0)<=1,'遮挡材料或开孔率')
        if 'array' in h:
            a=h['array']
            require(a['direction'] in ('horizontal','vertical') and a['spacing']>0 and a['depth']>0 and abs(a['tilt'])<=90 and a.get('thickness',1)>0,'成排遮挡')
        if 'cavity_depth' in h:require(h['kind']=='skin' and h['cavity_depth']>0,'腔深')
    for s in B['spaces']:
        require(s.get('ceiling_height',1)>0 and s.get('semi_outdoor',True) is True,'空间属性')
        for sec in s['sections']:fields(sec,'z height outline')
        for x in s.get('mix',[]):
            fields(x,'function share')
            require(0<=x.get('share',0)<=1,'混用占比')
    for r in M['regions'].values():fields(r,'body exterior')
    for m in M['entries']:
        fields(m,'id category description tone thickness stated')
        require(m.get('thickness',1)>0 and m.get('tone','medium') in ('light','medium','dark'),'厚度或色调')
        if m['category']=='unknown':require(not {'tone','thickness'}&m.keys(),'未知材料不能给厚度或色调')
    for group in B['groups']:
        require(group.get('name') and group['spaces'],'分组缺名称或空间')
    for e in M['patches']:
        require(e['slot'] in M['regions'].get(e['region'],{}),'局部换料无实体或无外表')
        require(any(e['id'] in r['targets'] for r in E['records']),'局部换料缺依据')
    for x in T['said']+T['items']:
        require(x['id'] not in ids and x['text'].strip(),'文字重复 ID 或空话')
        ids.add(x['id'])
    for q in T['said']:
        fields(q,'id time text asked about revision excerpt')
        datetime.fromisoformat(q['time'])
        if set(q.get('about',[]))-sources.keys():require(q.get('revision'),'构件批注缺版本号')
    prior=set()
    for x in T['items']:
        fields(x,'id text nature from refs replaces check')
        require(set(x.get('replaces',[]))<=prior,'取代关系倒置或循环')
        prior.add(x['id'])
        if 'check' in x:
            c=x['check']
            fields(c,'what value where')
            require(type(c['value']) in (float,int) and c['value']>=0,'核对值须为数字')
    for a in E['assumptions']+E['conflicts']:
        require(a['text'].strip() and set(a.get('targets',[]))<=ids,'假定或冲突未定位')
    for r in E['records']+E['assumptions']+E['conflicts']+T['items']:
        for x in r.get('refs',[])+[x for y in r.get('rejected',[]) for x in y['refs']]:
            fields(x,'input where page')
            require(x['input'] in sources and sources[x['input']]['used'],'出处缺失或标成未用 '+str(x))
            if sources[x['input']].get('path')=='inputs/user_text.json':require(x.get('where'),'原话缺位置')
            if 'page' in x:require(type(x['page'])==int and x['page']>0,'页码')
    for e in E['records']:
        fields(e,'id targets field basis confidence refs note rejected')
        require(type(e['confidence'])==int,'置信度须为整数')
        if e['field'] in ('stated','motion','operable','operable_share','ceiling_height','year_built','open_ratio','place'):
            require(e['basis'] in ('observed','user','derived') and e.get('refs'),'写明才有的字段缺出处 '+e['field'])
    groups=defaultdict(set)
    for f in B['floors']:
        if 'identical_group' in f:groups[f['identical_group']].add(f['id'])
    require({frozenset(x) for x in groups.values()}=={frozenset(f['id'] for f in g) for g in identical(B,M)},'相同楼层组与几何、材质、遮挡不符')
    for i in B['shades']:
        if 'open_ratio' in i:require(any(i['id'] in x['targets'] and x['field']=='open_ratio' for x in E['records']),'缺开孔率依据')
    return verify(B,T,E)

def shape(p,dim=2):
    fields(p,'outer holes')
    for ring in [p['outer'],*p.get('holes',[])]:
        require(len(ring)>=3 and all(len(v)==dim and all(round(c,3)==c for c in v) for v in ring),'坐标须为毫米精度')
    if dim==2:return sh.Polygon(p['outer'],p.get('holes',[]))

def projection():
    from functools import cache
    @cache
    def projected(outer,holes):
        poly=sh.Polygon(outer,holes)
        if not poly.is_valid or poly.area<=0:raise ValueError('自交或退化 '+str(outer[:4]))
        return poly
    def plane(p):
        v=p['outer']
        n=[sum(a[i]*b[j]-a[j]*b[i] for a,b in zip(v,v[1:]+v[:1])) for i,j in ((1,2),(2,0),(0,1))]
        k=max(range(3),key=lambda a:abs(n[a]))
        length=math.hypot(*n)
        require(length>0,'零面积')
        def project(q):
            shape(q,3)
            def ring(r):
                for a in r:
                    require(abs(sum((x-y)*t for x,y,t in zip(a,v[0],n)))<=.002*length,'异面')
                return tuple(tuple(a[:k]+a[k+1:]) for a in r)
            return projected(ring(q['outer']),tuple(ring(h) for h in q.get('holes',[])))
        return project
    return plane

def geometry(B,M):
    import records
    require(not records.roof_conflicts(B),'屋面用途重叠')
    from rescue import residual
    def overlaps(shapes,union):
        if sum(q.area for q in shapes)-union.area<=1e-9:return False
        pairs=sh.STRtree(shapes).query(shapes,predicate='intersects').T
        return any(not residual(overlay.intersection(shapes[i],shapes[j])) for i,j in pairs if i<j)
    z={l['id']:l['z'] for l in B['levels']}
    floors={f['id']:f for f in B['floors']}
    floor_shapes=defaultdict(list)
    for s in B['spaces']:
        for section in s['sections']:
            p=shape(section['outline'])
            require(p.is_valid and p.area>0 and section['height']>0,'空间截面 '+s['id'])
            start=section['z']
            stop=start+section['height']
            relevant=[]
            for i in s['floors']:
                f=floors[i]
                base=z[f['level']]
                if min(stop,base+f['height'])>max(base,start)+.001:
                    floor_shapes[i].append(p)
                    relevant.append(i)
            require(relevant,'截面与所在层不相交 '+s['id'])
    for f in B['floors']:
        shapes=floor_shapes[f['id']]
        profile=overlay.union_all([shape(p) for p in f['outline']])
        union=overlay.union_all(shapes)
        require(f['height']>0 and not overlaps(shapes,union),'层内重叠 '+f['id'])
        require(profile.equals(union) or residual(overlay.symmetric_difference(profile,union)),'楼层外框 '+f['id'])
    plane=projection()
    regions={r['id']:r.get('polygon',f['polygon']) for f in B['faces'] for r in f['regions']}
    extra=defaultdict(list)
    for o in B['openings']+B['roof_areas']:
        if 'polygon' in o:
            for i in o['regions']:extra[i].append(o)
    for n in M['patches']:extra[n['region']].append(n)
    for h in B['shades']:plane(h['polygon'])(h['polygon'])
    for f in B['faces']:
        try:
            project=plane(f['polygon'])
            face=project(f['polygon'])
            qs=[]
            for r in f['regions']:
                i=r['id']
                q=face if regions[i] is f['polygon'] else project(regions[i])
                qs.append(q)
                if 'adjacent' in r and i<r['adjacent']:
                    peer=project(regions[r['adjacent']])
                    require(q.equals(peer) or residual(overlay.symmetric_difference(q,peer)),'两侧形状 '+i)
                patches=defaultdict(list)
                for o in extra[i]:
                    cut=project(o['polygon'])
                    require(q.covers(cut) or q.buffer(.002).covers(cut),'开口或局部区域越界 '+o['id'])
                    if 'slot' in o:
                        prior=patches[o['slot']]
                        require(all(overlay.intersection(cut,t).area<1e-8 for t in prior),'局部换料重叠')
                        prior.append(cut)
            if len(qs)>1:
                union=overlay.union_all(qs)
                if not (face.equals(union) or residual(overlay.symmetric_difference(face,union))):
                    raise ValueError(f'区域覆盖 多 {overlay.difference(union,face).area:.5f}㎡ 少 {overlay.difference(face,union).area:.5f}㎡')
                require(not overlaps(qs,union),'区域重叠')
        except ValueError as e:raise ValueError(f['id']+' '+str(e)) from e

def package(root,P):
    require(not (root/'uncertainties.json').exists(),'内部清单不能进包')
    rows=P['resources']
    allrows=rows+P.get('omitted',[])
    require(len({r['name'] for r in allrows})==len(allrows),'清单重名')
    require(len({r['path'].casefold() for r in allrows})==len(allrows),'清单路径重名')
    paths={r['path'] for r in rows}
    require(len(paths)==len(rows) and paths=={p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()}-{'datapackage.json'},'清单和实际文件不符')
    for r in allrows:
        path=r['path']
        require(not PurePosixPath(path).is_absolute() and '..' not in PurePosixPath(path).parts and '\\' not in path and ':' not in path,'路径越界')
        if r['role']=='input':require(path.startswith('inputs/'),'原件目录')
        if r in P.get('omitted',[]):require(r['role']=='input' and path not in paths,'遗漏原件标记')
    for k in ('building','materials','evidence','viewer','words'):
        require(any(r['name']==k and r['path']=={'viewer':'Sim-BIM.html','words':'inputs/user_text.json'}.get(k,k+'.json') for r in rows),'清单缺 '+k)
    html=(root/'Sim-BIM.html').read_bytes()
    require(b'window.GEO = ' in html and P['package'].encode() in html and b'THREE.WebGLRenderer' in html,'查看器缺失或版本不符')
    if P.get('omitted'):require(b'"textured_mesh":' not in html,'不带原件时不嵌贴图')

def check(path):
    import validate
    root=Path(path)
    B,M,E,P,T=validate.validate(root)
    package(root,P)
    pending=checks(B,M,E,P,T)
    geometry(B,M)
    return dict(空间=len(B['spaces']),电梯井=sum(s['function']=='shaft.lift' for s in B['spaces']),管井=sum(s['function']=='shaft.general' for s in B['spaces']),面=len(B['faces']),开口=len(B['openings']),依据=len(E['records']),需内部报数=pending)

if __name__=='__main__':
    import sys
    root=Path(sys.argv[1])
    geometry(*(json.loads((root/(key+'.json')).read_bytes()) for key in ('building','materials')))

