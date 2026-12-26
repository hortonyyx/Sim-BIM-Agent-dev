"""Measured repetition and podium transitions, independent of floor labels."""
from copy import deepcopy
from statistics import median
import math
import re
from functools import lru_cache


@lru_cache(maxsize=1)
def observation(path):
    from pathlib import Path
    import prepare
    return prepare.MeshObservation(Path(path))


def spacing(pk,z=None):
    values=[]
    for b in pk.get('storeys',[]):
        if z is not None and 'z' in b and not b['z'][0]-.25<=z<=b['z'][1]+.25:continue
        r=b.get('rise')
        if isinstance(r,(int,float)) and 2<r<8 and b.get('bands',0)>=3:
            values.extend([r]*min(30,b['bands']))
    if not values:return None
    m=median(values)
    agree=sum(abs(v-m)<=.05*m for v in values)/len(values)
    return dict(rise=m,agreement=agree,stable=agree>=.8,observations=len(values))


def mesh_evidence(pk):
    import numpy as np
    from pathlib import Path
    if not pk.get('mesh_frame') or not Path(pk.get('mesh_path','')).is_file():
        return dict(roofs=[],decks=[])
    frame=pk['mesh_frame'];mesh=observation(pk['mesh_path'])
    triangles=np.concatenate([v[p.faces]+frame['translation_m'] for p,v,_ in mesh._operation_parts(frame['yaw_degrees'],None)[0]])
    edge=np.cross(triangles[:,1]-triangles[:,0],triangles[:,2]-triangles[:,0]);area=np.linalg.norm(edge,axis=1)/2
    nz=edge[:,2]/np.maximum(2*area,1e-12);z=triangles[:,:,2].mean(1)
    foot=max((o['area'] for o in pk.get('outlines',[])),default=0)
    height=pk['bounds'][1][2]-pk['bounds'][0][2]
    surfaces=[]
    for sign in (1,-1):
        buckets={}
        for zz,a in zip(z[nz*sign>.95],area[nz*sign>.95]):
            key=round(float(zz)*4)/4;buckets[key]=buckets.get(key,0)+float(a)
        surfaces.append([(h,a) for h,a in sorted(buckets.items()) if a>.08*foot and 1.5<h<.45*height])
    roofs=[dict(z=h,area_m2=round(a,2)) for h,a in surfaces[0]]
    decks=[]
    for roof in roofs:
        lo=roof['z']
        for hi in sorted({o['z'][0] for o in pk.get('outlines',[]) if o['area']>.15*foot}):
            if hi-lo<2 or hi-lo>max(12,.15*height):continue
            tower=next((o for o in pk.get('outlines',[]) if o['z'][0]>=hi-.3 and o['area']>.15*foot),None)
            if tower is None:continue
            own=[o['area'] for o in pk['outlines'] if o['z'][0]<hi-.2 and o['z'][1]>lo+.2]
            samples=[next((o['area'] for o in pk['outlines'] if o['z'][0]<=h<o['z'][1]),foot) for h in np.linspace(lo+.3,hi-.1,9)]
            ratio=float(np.median(samples))/tower['area']
            if ratio>=.15:continue
            # Project every triangle onto the two vertical viewing planes.
            # An uncovered ray genuinely exposes background; open mesh seams
            # enclosed by walls do not satisfy this test.
            clear=[]
            box=tower['bbox']
            for axis in (0,1):
                xs=np.linspace(box[axis]+.1,box[axis+2]-.1,45)
                zs=np.linspace(lo+.2,hi-.2,13)
                X,Z=np.meshgrid(xs,zs);hit=np.zeros(X.shape,dtype=bool)
                ts=triangles[(triangles[:,:,2].min(1)<hi-.2)&(triangles[:,:,2].max(1)>lo+.2)]
                for t in ts:
                    a,b,c=t[:,[axis,2]];den=(b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
                    if abs(den)<1e-8:continue
                    u=((X-a[0])*(c[1]-a[1])-(Z-a[1])*(c[0]-a[0]))/den
                    v=((b[0]-a[0])*(Z-a[1])-(b[1]-a[1])*(X-a[0]))/den
                    hit|=(u>=0)&(v>=0)&(u+v<=1)
                clear.append(float((~hit).mean()))
            decks.append(dict(z=[lo,hi],section_ratio=ratio,background_fraction=clear,
                              confirmed=min(clear)>=.2,tower_z=sum(tower['z'])/2,
                              uncertain='局部悬空或遮挡' if min(clear)<.2 else None))
    from joint_levels import exposed_roofs
    return dict(roofs=roofs,decks=decks,exposed_roofs=exposed_roofs(pk,triangles,nz))


def rename(rows,ev):
    """Assign labels without altering one millimetre of geometry."""
    from level_evidence import names
    upper=[r for r in rows if re.fullmatch(r'F\d+',r['id'])]
    ranges=[s for s in ev['scopes'].values() if len(s)>1 and all(re.fullmatch(r'F\d+',n) for n in s)]
    maximum=max((int(n[1:]) for s in ev['scopes'].values() for n in s if re.fullmatch(r'F\d+',n)),default=0)
    seq=[n for n in ev['sequence'] if n.startswith('F')]
    if seq and len(seq)==len(upper):labels=seq
    elif maximum>len(upper):
        labels=['F'+str(i) for i in range(1,maximum+1) if 'F'+str(i) not in ev['skipped']]
        if len(labels)!=len(upper):
            # Reserve each explicitly captioned contiguous upper range. Pack
            # it down from the highest storey, leaving unknown gaps below.
            reserved=sorted({int(n[1:]) for s in ranges for n in s})
            labels=sorted(set(reserved+[maximum]))
            if len(labels)>len(upper):return ['图注范围超过物理层数，不能保持全部连续范围']
            for i in range(1,maximum):
                if len(labels)==len(upper):break
                if i not in labels:labels.append(i)
            labels=['F'+str(i) for i in sorted(labels)]
    else:return []
    for r,n in zip(upper,labels):r['id']=n
    missing=['F'+str(i) for i in range(1,maximum+1) if 'F'+str(i) not in labels]
    return ['楼号待核：缺 '+','.join(missing)+'；按连续图注范围保留，未以楼号改变物理层数'] if missing and not ev['skipped'] else []


def constrain(choices,pk,raw,ev):
    from level_evidence import above,mesh_height
    sp=spacing(pk)
    geom=pk.get('storey_geometry') or mesh_evidence(pk)
    if sp is None and not geom['roofs'] and not geom['decks']:return choices
    for c in choices:
        c['evidence']=dict(c.get('evidence',{}),spacing=sp,podium=geom)
    if not any(c.get('automatic') for c in choices):
        base=choices[0]
        for i,row in enumerate(base['levels'][1:-1],1):
            if row['id'] in ev['heights']:continue
            neighbors=[base['levels'][j]['h'] for j in (i-1,i+1)]
            if row['h']>2*max(neighbors):
                alt=deepcopy(base);half=row['h']/2
                alt['levels'][i]['h']=half
                alt['levels'].insert(i+1,dict(id='F0',h=half))
                n=0
                for r in alt['levels']:
                    if r['id'].startswith('F'):n+=1;r['id']='F'+str(n)
                alt['hypothesis']='无标注且高于相邻层两倍的层另给等分对照，需读图选择'
                choices=choices[:3]+[alt] if not choices[-1].get('printed') else choices[:2]+[alt,choices[-1]]
                break
    if not sp or not sp['stable']:
        for i,c in enumerate(choices):c['choice']='ABCD'[i]
        return choices
    rise=sp['rise']; roof=mesh_height(pk,raw)
    ground=next((r.get('z',0) for r in raw if r['id']=='G'),0)
    # Existing measured lines anchor the phase, not the number printed in a
    # caption. A long repeated run fixes both ends; divide that span equally.
    bands=sorted(pk.get('storeys',[]),key=lambda b:b.get('bands',0),reverse=True)
    band=next((b for b in bands if abs(b.get('rise',0)-rise)<=.05*rise),None)
    maximum=max((int(n[1:]) for ns in ev['scopes'].values() for n in ns if re.fullmatch(r'F\d+',n)),default=0)
    from joint_levels import candidate, comparisons
    joint=candidate(choices,pk,raw,ev,geom,rise)
    if joint and not any(c.get('automatic') for c in choices):
        printed=[c for c in choices if c.get('printed')]
        choices=[joint,choices[0],*printed[-2:]] if len(printed)>=2 else [joint,*choices[:2],choices[-1]]
    if not joint and band and roof and (ev['skipped'] or maximum>sum(r['id'].startswith('F') for r in raw) or not ev.get('elevations')):
        bottom=band['z'][0]
        start=min(range(len(raw)),key=lambda i:abs((raw[i].get('z',ground+sum(r['h'] for r in raw[:i])))-bottom))
        # For an explicit skipped sequence the first upper plan starts at the
        # podium transition, before the repeated windows' first visible sill.
        if ev['skipped'] and geom['roofs']:
            p=min(geom['roofs'],key=lambda r:abs(r['z']-bottom))['z']
            start=min(range(len(raw)),key=lambda i:abs(ground+sum(r['h'] for r in raw[:i])-p))
        z=ground+sum(r['h'] for r in raw[:start]);top=ground+roof
        count=max(1,round((top-z)/rise));h=(top-z)/count
        if abs(h/rise-1)<=.05:
            low=deepcopy(raw[:start])
            printed_upper=[n for n in ev['sequence'] if n.startswith('F')]
            needed=len(printed_upper)+1-count if printed_upper else len(low)
            while len(low)<needed:
                i=max(range(len(low)),key=lambda i:low[i]['h'])
                half=low[i]['h']/2
                low[i]['h']=half;low.insert(i+1,dict(id='F0',h=half))
            seq=low+[dict(id='F'+str(i+1),h=round(h,6)) for i in range(count)]
            number=0
            for r in seq:
                if r['id'].startswith('F'):number+=1;r['id']='F'+str(number)
                r.pop('plan',None)
            seq += deepcopy([r for r in raw if not above(r)])
            notes=rename(seq,ev)
            fitted=dict(choice='',levels=seq,hypothesis='按稳定窗排间距与网格重复段两端等分；楼号独立映射',
                        provenance={r['id']:'窗排与总高等分' for r in seq},numbering_uncertain=notes,evidence=dict(spacing=sp,podium=geom,standard_interval=[z,top]))
            if not any(c.get('automatic') for c in choices):
                printed=[c for c in choices if c.get('printed')]
                choices=[fitted,choices[0],*printed[-2:]] if len(printed)>=2 else [fitted,*choices[:2],choices[-1]]
    for c in choices:
        z=ground;diffs=[];near=[]
        for r in c['levels']:
            z=r.get('z',z)
            repeated_printed=sum(abs(v-r['h'])<.01 for v in ev['heights'].values())>=2
            standard_ids=c.get('evidence',{}).get('standard_ids')
            standard=(r['id'] in standard_ids) if standard_ids is not None else (band and above(r) and z>=c.get('evidence',{}).get('standard_interval',[band['z'][0]-.5*rise])[0]-.01 and (r['id'] not in ev['heights'] or repeated_printed))
            if standard:
                diffs.append(dict(id=r['id'],height_m=r['h'],delta_percent=round(100*(r['h']/rise-1),3)))
            near.append((r['id'],z));z+=r['h']
        evidence=c.setdefault('evidence',{})
        evidence.setdefault('window_rows',[dict(z=b.get('z'),count=b.get('bands'),kind=b.get('kind'),sides=b.get('sides')) for b in pk.get('storeys',[])])
        main=[r for r in c['levels'] if above(r)]
        scoped=[n for ns in ev.get('scopes',{}).values() if len(ns)>1 for n in ns if re.fullmatch(r'F\d+',n)]
        lowest=min(scoped,key=lambda n:int(n[1:]),default=None)
        position=dict(near).get(lowest)
        evidence.update(standard_caption_lowest=lowest,standard_candidate_z=position,
                        regular_band_start_z=band['z'][0] if band else None,
                        standard_band_delta_m=position-band['z'][0] if position is not None and band else None,
                        skipped_ids=c.get('skipped_ids',ev.get('skipped',[])))
        c.setdefault('basement_note',dict(printed_ids=[n for n in ev.get('sequence',[]) if n.startswith('B')],confidence='低；独立记录，不参与地上层高分配'))
        evidence.update(floor_count=len(main),upper_count=sum(r['id'].startswith('F') for r in main),
                        printed_height_count=sum(not n.startswith('B') for n in ev['heights']),
                        printed_height_matches=sum(r['id'] in ev['heights'] and abs(r['h']/ev['heights'][r['id']]-1)<=.03 for r in main),
                        above_height_m=sum(r['h'] for r in main),mesh_main_roof_height_m=roof,
                        mesh_delta_m=sum(r['h'] for r in main)-roof if roof else None)
        evidence['terrace_captions']=[dict(t,lowest_candidate_floor=next(((n,h) for n,h in near if n in t['scope']),None)) for t in ev.get('terraces',[])]
        evidence.update(spacing=sp,standard_height_differences=diffs,podium_roofs=[dict(r,nearest_floor=min(near,key=lambda p:abs(p[1]-r['z'])),floor_delta_m=round(min(near,key=lambda p:abs(p[1]-r['z']))[1]-r['z'],6)) for r in geom['roofs']])
        evidence['clear_height_violations']=sum(r['id'] in ev.get('clear_heights',{}) and r['h']<=ev['clear_heights'][r['id']]+.01 for r in main)
        if evidence['clear_height_violations']:c.pop('automatic',None)
        c['spacing_compatible']=all(abs(r['delta_percent'])<=5 for r in diffs)
        # Printed heights/spans are hard evidence; windows only corroborate.
        has_printed=bool(ev.get('heights') or len(ev.get('elevations',{}))>=2)
        if not c['spacing_compatible'] and not has_printed:c.pop('automatic',None)
        checks=comparisons(c,ev,geom,rise)
        evidence['joint_checks']=checks
        if c is joint and not c.get('podium_uncertain') and all(checks[k] for k in ('elevation_matches','exposed_roof_matches','window_matches','section_matches')):
            c['automatic']=True
            c['decision_reason']='标高差、露出平屋面和标准窗排间距同时吻合；试物理层数得到唯一简单层高关系，楼号单独映射（推测跳号待核）'
    choices.sort(key=lambda c:(not c.get('automatic',False),
                               not c['evidence']['joint_checks']['elevation_matches'] if len(ev.get('elevations',{}))>=2 else False,
                               -c['evidence']['printed_height_matches'],c['evidence']['clear_height_violations'],not c['spacing_compatible'],
                               -sum(bool(c['evidence']['joint_checks'][k]) for k in ('elevation_matches','exposed_roof_matches','window_matches'))))
    for i,c in enumerate(choices):c['choice']='ABCD'[i]
    return choices


def apply_decks(data,pk,uncertainties):
    geom=pk.get('storey_geometry') or mesh_evidence(pk)
    z=0
    for r in data['levels']:
        z=r.get('z',z)
        for deck in geom['decks']:
            if not (deck['z'][0]-.5<=z<deck['z'][1]):continue
            if not deck['confirmed']:
                uncertainties.append(dict(path='levels/'+r['id'],reason='局部悬空或遮挡，未判架空层',evidence=deck))
                continue
            old=data['plans'][r['plan']];key=r['plan']+'__open_'+r['id']
            data['plans'][key]=dict(old,outline='mesh@'+str(deck['tower_z'])+'+*',
                                    rooms={'架空层':['circulation.open_deck','rest']})
            data['plans'][key].pop('draft',None);data['plans'][key].pop('use',None)
            r['plan']=key
            for side in 'NSEW':
                axis=0 if side in 'NS' else 1
                lo,hi=pk['bounds'][0][axis],pk['bounds'][1][axis]
                data.setdefault('facades',{}).setdefault(side,[]).append(dict(open=[lo,hi],levels=[r['id']]))
        z+=r['h']
