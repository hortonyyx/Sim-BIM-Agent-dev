"""从图注、连续模板和窗距归整标高，保留分部与总高。"""
from collections import defaultdict
from statistics import median
from itertools import groupby
import re,math
import shells,check

def annotations(b,facts):
    from declare import ids
    found=defaultdict(set)
    for item in facts or []:
        # want 是用户要求，留给核数查错，不能拿目标值覆盖不合格声明。
        if not isinstance(item,dict) or item.get('want'):continue
        spec=item.get('check')
        if not isinstance(spec,dict):spec={}
        text=str(item.get('say',''))
        # A structured check can itself be misclassified by a reader.
        if re.search(r'净高|淨高|净空|淨空|樓底高度|楼底高度|clear\s*height|floor.to.ceiling',text,re.I):continue
        height=spec.get('floor_height')
        scope=spec.get('levels')
        if height is None:
            hit=re.search(r'(?:层高|層高|楼高|樓高|floor.to.floor)\s*[为為:：]?\s*([\d.]+)\s*(毫米|mm|米|m|英尺|呎|ft|′|\')\s*(?:(\d+(?:\.\d+)?)\s*(?:英寸|吋|in|″|"))?',text,re.I)
            if not hit and height is None:continue
            if hit:
                try:height=float(hit[1])
                except ValueError:continue
                if hit[2].lower() in ('毫米','mm'):height/=1000
                elif hit[2].lower() not in ('米','m'):height=(12*height+float(hit[3] or 0))*.0254
        if not isinstance(height,(float,int)) or not math.isfinite(height) or height<=0:continue
        if not scope:
            match=re.search(r'F?(\d+)\s*(?:至|[-~–—])\s*F?(\d+)\s*(?:楼|樓|层|層|/F|F)',text,re.I)
            if match:scope=match[1]+'-'+match[2]
            else:
                single=re.search(r'(?<![A-Za-z0-9.])(?:F\s*(\d+)|(\d+)\s*(?:楼|樓|层|層|/F|F))(?=.{0,12}(?:层高|層高|楼高|樓高|floor.to.floor))',text,re.I)
                if single:scope=single[1] or single[2]
                elif re.search(r'(?:首层|首層|地面[层層]|G/F|地下平面).{0,12}(?:层高|層高|楼高|樓高|floor.to.floor)',text,re.I):scope='G'
        if not scope and text.startswith('图上写明：'):continue
        try:names=set(ids(scope)) if scope is not None and scope!='*' else None
        except Exception:continue
        for l in b.levels:
            if 'part' in spec and spec['part']!=l['part']:continue
            if names is not None and l['id'] not in names:continue
            if names is None and (shells.is_roof(l) or not l['id'].startswith('F')):continue
            found[l['id']].add(round(height,6))
    return {i:next(iter(v)) for i,v in found.items() if len(v)==1}

def regularize(b,facts):
    marked=annotations(b,facts)
    bypart=defaultdict(list)
    for l in b.levels:bypart[l['part']].append(l)
    for group in bypart.values():
        segment=[]
        for l in sorted(group,key=lambda v:v['z']):
            if segment and abs(segment[-1]['z']+segment[-1]['height']-l['z'])>.001:
                balance(b,segment,marked)
                segment=[]
            segment.append(l)
        if segment:balance(b,segment,marked)

def balance(b,floors,marked):
    old=[l['height'] for l in floors]
    new=old.copy()
    # 屋顶设备的平台和围护高度由截面决定，不作为连续标准层。
    def window_zone(i):
        z=floors[i]['z']+floors[i]['height']/2
        choices=[g for g in b.pack.get('storeys',[]) if g.get('rise') and 'z' in g and g['z'][0]<=z<=g['z'][1]]
        zone=max(choices,key=lambda g:(g.get('kind')=='窗带',g.get('bands',0)),default=None)
        return (floors[i]['template'],round(zone['rise'],2) if zone else None)
    runs=[list(g) for _,g in groupby(range(len(floors)),lambda i:i if shells.is_roof(floors[i]) else window_zone(i))]
    default_grid=(b.pack.get('level_hints') or {}).get('rise')
    anchors=set()
    for run in runs:
        import storey_physics
        local=storey_physics.spacing(b.pack,median(floors[k]['z']+floors[k]['height']/2 for k in run))
        grid=local['rise'] if local and local['stable'] else None if b.pack.get('storeys') else default_grid
        i,j=run[0],run[-1]
        values=[old[k] for k in run]
        measured={marked[floors[k]['id']] for k in run if floors[k]['id'] in marked}
        if measured:
            for k in run:
                new[k]=marked.get(floors[k]['id'],next(iter(measured)) if len(measured)==1 else old[k])
                anchors.add(k)
            continue
        if len(run)==1:
            # 顶层虽换了平面，若窗带仍与下方连续，不能把剩余高度全压在末层。
            if (grid and i>=3 and (i==len(floors)-1 or shells.is_roof(floors[i+1]))
                    and not shells.is_roof(floors[i]) and len({floors[t]['template'] for t in range(i-3,i)})==1
                    and abs(new[i-1]-grid)<.06*grid and .65*grid<old[i]<.9*grid):
                new[i]=new[i-1]
                anchors.add(i)
            continue
        if max(values)-min(values)<1e-5:continue
        mean=sum(values)/len(run)
        h=median(values)
        if grid and abs(grid-h)<.06*h and len(run)>=3 and max(values)-min(values)>.25*h:
            h=grid
        elif not grid or abs(grid-h)>.08*h or abs(mean-h)<.02*h:h=mean
        for k in run:new[k]=round(h,6)
    if new==old:return
    # 先把不规则层与图注层分开。屋面可消化有余的高度，过薄时回到裙房。
    delta=round(sum(old)-sum(new),6)
    if abs(delta)>.0001:
        choices=[r[0] for r in runs if len(r)==1 and r[0] not in anchors and
                 (shells.is_roof(floors[r[0]]) or r[0]<next((g[0] for g in runs if len(g)>1),len(old)))]
        repeated=any(len(r)>1 for r in runs)
        choices.sort(key=lambda i:(not shells.is_roof(floors[i]),not repeated and floors[i]['id']!='G',-i))
        for i in choices:
            limit=.4 if shells.is_roof(floors[i]) else min(old[i],2.4)
            if new[i]+delta>=limit:
                new[i]=round(new[i]+delta,6)
                delta=0
                break
        if delta:
            # 没有可调首层或屋面时，将余量均摊在无图注的同模板段，图注仍优先。
            for run in sorted(runs,key=len,reverse=True):
                if len(run)<2 or anchors.intersection(run):continue
                h=round(new[run[0]]+delta/len(run),6)
                if h<=0:continue
                for i in run:new[i]=h
                delta=0
                break
            if delta:b.review.append(f'图注层高优先，总高变化 {-delta:+.3f}m，请核首层、裙楼或屋面')
    fit_runs(floors,runs,anchors,old,new,b.pack.get('_bands'))
    z=floors[0]['z']
    for run in runs:
        changed=[i for i in run if abs(old[i]-new[i])>.00001]
        if changed:
            names=check.ranges(floors[i]['id'] for i in run)
            why='图注' if anchors.intersection(run) and any(floors[i]['id'] in marked for i in run) else '窗距和连续模板'
            desc='、'.join(f'{v:g}' for v in sorted({round(new[i],4) for i in run}))
            b.review.append(f'{names} 按{why}归整层高至 {desc}m，请核层表')
        for i in run:
            l=floors[i]
            if abs(old[i]-new[i])>.00001:
                b.stats.setdefault('height_changes',[]).append([l['id'],old[i],new[i]])
            l.update(z=z,height=new[i])
            z=round(z+new[i],6)

def fit_runs(floors,runs,anchors,old,new,bands):
    """在相邻两段内一起选等距楼面。保持两端、总高和图注，只接受少切窗的解。"""
    if not bands:return
    import numpy as np
    # 先合并重叠窗带，每个楼面仅计一次。边界退 1 厘米，避免取整后又切窗。
    intervals=[]
    for a,b,*_ in sorted(bands):
        if intervals and intervals[-1][1]>=a:intervals[-1][1]=max(intervals[-1][1],b)
        else:intervals.append([a,b])
    starts,ends=np.array(intervals).T
    def cuts(z):
        return np.searchsorted(starts,z,side='left')-np.searchsorted(ends,z,side='right')
    free=[r for r in runs if not anchors.intersection(r) and floors[r[0]]['z']>=0]
    # 只移动等高处理后受影响的段。首层、裙楼过渡层和屋面可以多承担余量。
    pairs=list(zip(free,free[1:]))
    # 中间是连续标准层，前后有过渡层时可以整体升降，不改标准层层高。
    singles=[r for r in free if len(r)==1]
    pairs.extend((p,q) for p,q in zip(singles,singles[1:]) if q[0]>p[-1]+1)
    for left,right in pairs:
        i,j=left[0],right[-1]
        if all(abs(new[t]-old[t])<.05 for t in range(i,j+1)):continue
        start=floors[0]['z']+sum(new[:i])
        z=start+np.cumsum(new[i:j])
        n=cuts(z).sum()
        if not n:continue
        def room(run):
            h=new[run[0]]
            if len(run)>1:return h*.035*len(run)
            # 极矮的过渡层可恢复至正常窗距，再由屋面承接余量。
            return max(.4*h,median(new)-h)
        delta=np.arange(.01,min(room(left),room(right)),.01)
        choices=np.r_[-delta,delta]
        if not len(choices):continue
        coef=np.minimum(1,np.arange(1,j-i+1)/len(left))*np.minimum(1,np.arange(j-i,0,-1)/len(right))
        positions=z+choices[:,None]*coef
        # 已经偏低的过渡层不可再压缩。
        valid=np.ones(len(choices),dtype=bool)
        for run,sign in ((left,1),(right,-1)):
            h=new[run[0]]
            if not shells.is_roof(floors[run[0]]):valid&=h+sign*choices/len(run)>=min(h,2.4)
        count=cuts(positions).sum(1)
        ok=valid&(count<n)
        if not ok.any():continue
        margin=cuts(positions-.01).sum(1)+cuts(positions+.01).sum(1)
        error=np.abs(positions-[l['z'] for l in floors[i+1:j+1]]).mean(1)
        best=np.argmin(np.where(ok,count+.08*margin+.15*error+.16*abs(choices),np.inf))
        for run,sign in ((left,1),(right,-1)):
            for t in run:new[t]=round(new[t]+sign*float(choices[best])/len(run),6)

def draft(lines,rise,bands=()):
    """由连续窗间标高拟合等距序列，街面、实测变化面和屋顶作边界。"""
    if not rise:return lines
    lines=list(lines)
    soft={'窗间','各面有冲突，按宽窗估计','分格推算','窗排外推','避开窄窗','无清晰窗带，暂均分'}
    for floating,group in groupby(range(len(lines)),lambda i:lines[i][1] in soft):
        seq=list(group)
        if not floating or len(seq)<2:continue
        i,j=seq[0]-1,seq[-1]+1
        if i<0 or j==len(lines):continue
        # 明显的转换层将上下两段窗带错开，分两段各取窗间相位。
        diffs=[lines[t][0]-t*rise for t in seq]
        jump=max(range(1,len(seq)),key=lambda t:abs(diffs[t]-diffs[t-1]))
        if 2<=jump<=len(seq)-2 and abs(median(diffs[:jump])-median(diffs[jump:]))>.35*rise:
            m=seq[jump]
            mid=[(lines[m][0],'转换层')]
            left=draft([ (lines[i][0],'固定'),*lines[i+1:m],*mid],rise,bands)
            right=draft([*mid,*lines[m+1:j],(lines[j][0],'固定')],rise,bands)
            lines[i+1:j]=left[1:]+right[1:-1]
            continue
        # 跳动约一层的三分之一，多为交错窗。用整段的中位相位替代局部避让。
        phase=median(lines[t][0]-t*rise for t in seq)
        targets=[phase+t*rise for t in seq]
        if max(abs(v-lines[t][0]) for v,t in zip(targets,seq))>.49*rise:continue
        def cuts(values):return sum(any(a<v<b for a,b,*_ in bands) for v in values)
        if lines[j][1]=='主屋面' and abs(lines[j][0]-targets[-1]-rise)<.45*rise:
            # 优先保留可靠的窗间空档，必要时让主屋面以上的围屏承担余量。
            anchored=[lines[j][0]-(j-t)*rise for t in seq]
            roof=targets[-1]+rise
            if j+1<len(lines) and roof<lines[j+1][0]-.4 and targets[0]-lines[i][0]>=.66*rise and cuts([*targets,roof])<cuts(anchored):
                targets=[*targets,roof]
                seq.append(j)
                j+=1
            else:targets=anchored
        if min(targets[0]-lines[i][0],lines[j][0]-targets[-1])<.66*rise:continue
        if cuts(targets)>cuts(lines[t][0] for t in seq):continue
        for t,v in zip(seq,targets):lines[t]=(v,'主屋面' if lines[t][1]=='主屋面' else '窗距归整')
    return lines


def ground_reference(pack,observations):
    """Choose an observed entrance side, retain different street datums."""
    candidates=[]
    for side,g in pack.get('street',{}).items():
        if not g or g.get('z_m') is None:continue
        z=g['z_m'];lo,hi=g.get('range_m',[z,z])
        spans=[b['x'] for b in observations if b['side']==side and b['kind']=='opening' and abs(b['z'][0]-z)<.45]
        merged=[]
        for a,b in sorted(spans):
            if merged and a<=merged[-1][1]:merged[-1][1]=max(b,merged[-1][1])
            else:merged.append([a,b])
        width=sum(b-a for a,b in merged)
        extent=(pack.get('bounds') or [[0,0,0],[1,1,1]])[1][int(side in 'EW')]
        score=width/max(extent,1)-.3*min(hi-lo,3)
        candidates.append(dict(side=side,z=round(z,3),spread=hi-lo,score=score))
    if not candidates:return dict(side=None,z=0,reason='无入口测量，网格零点仅占位',uncertain=True,alternatives=[])
    preferred=pack.get('ground_reference') or {}
    choice=next((c for c in candidates if c['side']==preferred.get('side')),None)
    if choice is None:choice=max(candidates,key=lambda c:(c['score'],-c['spread']))
    others=[c for c in candidates if abs(c['z']-choice['z'])>.3]
    reason=f"按 {choice['side']} 面墙脚/入口候选 Z={choice['z']:g}；开口支持较多、墙脚离散较小"
    if preferred.get('reason'):reason=preferred['reason']
    return dict(choice,reason=reason,uncertain=bool(others) or choice['score']<=0,
                alternatives=sorted(others,key=lambda c:-c['score']))


def fit_segment(marks,indices,rise,observations,pack,anchors=(),image_priority=False):
    """Fit a whole equal-spacing run in the window gaps, never each line alone."""
    import numpy as np
    if len(indices)<3:return marks
    old=np.array([marks[i] for i in indices]);n=np.arange(len(indices))
    step=float(np.median(np.diff(old)))
    if not .8*rise<step<1.2*rise:return marks
    # The measured run is the length reference. The mesh roof/parapet does not
    # fix the phase of ordinary floors or stretch an otherwise equal sequence.
    hs=np.linspace(.98*rise,1.02*rise,25)
    phase=float(np.median(old-n*rise))
    phases=np.arange(phase-.38*rise,phase+.38*rise+.01,.025)
    H,P=np.meshgrid(hs,phases);target=P.ravel()[:,None]+H.ravel()[:,None]*n
    valid=(target[:,0]>marks[indices[0]-1]+1.8)&(target[:,-1]<marks[indices[-1]+1]-1.8)
    zmax=pack['bounds'][1][2];resolution=.025
    grid=np.arange(0,zmax+resolution,resolution);cost=np.zeros(len(grid));support=np.zeros(len(grid))
    for side in 'NESW':
        # Each horizontal ray contributes once, even with overlapping boxes.
        width=pack['bounds'][1][int(side in 'EW')]
        obs=[b for b in observations if b['side']==side and b['kind'] in ('window','band') and not b['inferred']]
        events={}
        for b in obs:
            a,t=b['z'];w=(b['x'][1]-b['x'][0])/max(width,1)
            weight=min(w,.35)*( .25 if b.get('offset') else 1)
            for value,sign in ((a+.04,1),(t-.04,-1)):
                ix=max(0,min(len(grid)-1,round(value/resolution)));events[ix]=events.get(ix,0)+sign*weight
        changes=np.zeros(len(grid))
        for ix,v in events.items():changes[ix]+=v
        s=np.maximum(0,np.cumsum(changes));cost+=np.minimum(s,1)+.15*(s>1e-8);support+=s>.08
    indices_grid=np.clip(np.rint(target/resolution).astype(int),0,len(grid)-1)
    cut=cost[indices_grid].sum(1)
    # Prefer the center of a gap over its edges, then the nearest equal run.
    margin=(cost[np.maximum(indices_grid-4,0)]+cost[np.minimum(indices_grid+4,len(grid)-1)]).sum(1)
    drift=np.abs(target-old).mean(1)
    loss=cut+.12*margin+.12*drift+.25*np.abs(H.ravel()-rise)/rise
    if anchors:
        points=np.array(sorted(anchors));nearest=np.abs(target[:,:,None]-points).min(2).mean(1)
        loss+=(4 if image_priority else .8)*nearest
    best=int(np.argmin(np.where(valid,loss,np.inf)))
    if not valid[best]:return marks
    oldix=np.clip(np.rint(old/resolution).astype(int),0,len(grid)-1)
    if cut[best]>cost[oldix].sum()+1e-6 and not image_priority:return marks
    out=list(marks)
    for i,z in zip(indices,target[best]):out[i]=round(float(z),3)
    return out


def prepare_levels(pack,rows,root=None):
    """Short, source-labelled alternatives for preparation, with no model calls."""
    import json
    import bands,level_evidence as L
    from declare import ids
    old='\n'.join(bands.legacy_draft(pack))
    match=re.search(r'```json\n(.*?)\n```',old,re.S)
    observations=list(bands.openings(rows,pack))
    phase=bands.phase_lines(pack,root) if root is not None else []
    pack['level_phase_lines']=phase
    ground=ground_reference(pack,observations)
    pack['level_ground']=ground
    if not match:
        scopes=L.caption_scopes(pack)
        highest=max((int(n[1:]) for ns in scopes.values() for n in ns if re.fullmatch(r'F\d+',n)),default=0)
        from bands import roof
        top=(roof(pack) or [pack['bounds'][1][2]])[0]
        # A single caption is a minimum, not proof of the highest storey.
        count=max(highest+1,round((top-ground['z'])/3.5))
        prefix_h=top-ground['z']-3.5*highest
        caption_first=highest>0 and 3.5<=prefix_h<=9
        options=(highest+1,count) if caption_first and count!=highest+1 else (count,count+1)
        tables=[]
        for n in options:
            h=(top-ground['z'])/n
            seq=[dict(id='G' if i==0 else 'F'+str(i),h=round(h,6),plan='ground' if i==0 else 'std') for i in range(n)]
            if caption_first and n==highest+1:
                seq[0]['h']=prefix_h
                for r in seq[1:]:r['h']=3.5
            seq[0]['z']=ground['z']
            tables.append(dict(levels=seq,kind='unmeasured',reason=f'无可靠窗距，{n}层均分仅占位；图名最低要求{highest+1}层',cuts=[]))
        pack['level_drafts']=tables
        pack['level_notes']=[ground['reason'],'两案均无实测层高；必须看剖面及入口改，不能直接采信。']
        return
    raw=[];z=0
    for row in json.loads(match[1])['levels']:
        z=row.get('z',z)
        for name in ids(row['id']):
            raw.append(dict(row,id=name,z=z));z+=row['h']
    main=[r for r in raw if L.above(r)];roofs=[r for r in raw if not L.above(r)]
    if not main:return
    marks=[r['z'] for r in main]+[main[-1]['z']+main[-1]['h']]
    original=list(marks);marks[0]=ground['z']
    image_marks=list(marks);image_used=False;image_reliable=False
    # Preserve separately observed podium/window types instead of a global rise.
    groups=sorted(pack.get('storeys',[]),key=lambda g:(g.get('kind')!='窗带',-g.get('bands',0)))
    used=set()
    for g in groups:
        d=g.get('rise',0)
        if not 2<d<8 or g.get('bands',0)<3:continue
        lo,hi=g['z']
        ix=[i for i in range(1,len(marks)-1) if lo<=marks[i]<=hi and i not in used and main[i]['id'].startswith('F')]
        # Split at a change of window phase or a genuine double height.
        runs=[]
        for i in ix:
            if not runs or i!=runs[-1][-1]+1 or not .65*d<marks[i]-marks[runs[-1][-1]]<1.4*d:runs.append([])
            runs[-1].append(i)
        for run in runs:
            ordinary=any(k.get('kind')=='窗带' and abs(k.get('rise',0)/d-1)<.03 for k in groups)
            measured=sum((min(b['z'][1],hi)-max(b['z'][0],lo))*(b['x'][1]-b['x'][0])
                         for b in observations if b['kind'] in ('window','band') and not b['inferred'] and b['z'][1]>lo and b['z'][0]<hi)
            area=(hi-lo)*2*sum(pack['bounds'][1][:2])
            long_zones=[k for k in groups if k.get('bands',0)>=8 and abs(k.get('rise',0)/d-1)<.03]
            multizone=any(min(a['z'][1],b['z'][1])-max(a['z'][0],b['z'][0])<.2*min(a['z'][1]-a['z'][0],b['z'][1]-b['z'][0])
                          for i,a in enumerate(long_zones) for b in long_zones[i+1:])
            anchors=[v for p in phase if ordinary and (measured<.12*area or multizone) and abs(p['rise']/d-1)<.025 and min(p['interval'][1],hi)>max(p['interval'][0],lo)
                     for v in p['z'] if lo-d<v<hi+d]
            revised=fit_segment(marks,run,d,observations,pack,anchors)
            if revised!=marks:marks=revised
            if anchors and multizone:
                image_marks=fit_segment(image_marks,run,d,observations,pack,anchors,image_priority=True)
                image_used=True
                import numpy as np
                votes=[]
                for p in phase:
                    if abs(p['rise']/d-1)>.025 or min(p['interval'][1],hi)<=max(p['interval'][0],lo):continue
                    angle=np.asarray(p['z'])*2*np.pi/d
                    vector=np.mean(np.exp(1j*angle))
                    if abs(vector)>.65:votes.append((p['side'],float(np.angle(vector))*d/(2*np.pi)))
                for _,v in votes:
                    agreeing={side for side,w in votes if abs((v-w+d/2)%d-d/2)<.08*d}
                    if len(agreeing)>=3:image_reliable=True
            if len(run)>=3:used.update(run)
    # A low lintel crossing the ground openings is a shop seam, not a floor.
    first=marks[1] if len(marks)>2 else marks[-1]
    entry=[b for b in observations if b['side']==ground['side'] and b['kind']=='opening' and b['z'][0]<ground['z']+.5]
    crossing=[b for b in entry if b['z'][0]+.1<first<b['z'][1]-.1]
    if crossing and len(marks)>3 and not any(r['id'].startswith('M') for r in main):
        roof_edges=sorted({r['z'][0] for r in pack.get('outlines',[])}|{r['z'][1] for r in pack.get('outlines',[])})
        # Horizontal construction changes and the next window sill bound the
        # shop+sign; do not push a floor into the upstairs windows to clear a
        # single tall door or a small offset stair window.
        d=(pack.get('level_hints') or {}).get('rise') or median(r['h'] for r in main)
        choices=[v for v in roof_edges if first+.3<v<min(marks[2]-2.2,first+.8*d)]
        def penalty(v):
            return sum(min(b['x'][1]-b['x'][0],8) for b in observations
                       if b['side']==ground['side'] and b['z'][0]+.08<v<b['z'][1]-.08 and b['kind']!='curtain')
        if choices:
            best=min(choices,key=lambda v:(penalty(v),abs(v-first)))
            if penalty(best)<penalty(first):marks[1]=best
    geometric=[]
    for i,row in enumerate(main):
        r=dict(id=row['id'],h=round(marks[i+1]-marks[i],6),plan=row.get('plan','std'))
        if i==0:r['z']=marks[0]
        geometric.append(r)
    geometric.extend(dict(id=r['id'],h=r['h'],plan=r.get('plan','roof'),z=r['z']) for r in roofs)
    text=' '.join([*map(str,pack.get('captions',{}).values()),*pack.get('notes',[]),*(q['text'] for q in pack.get('said',[]))])
    notes=[ground['reason']+('；其他街面不同高，须核主要临街面。' if ground['alternatives'] else '。')]
    # The title establishes presence; height stays a labelled hypothesis.
    mezz=bool(re.search(r'cockloft|mezzanine|夹层|夾層|閣樓|阁楼',text,re.I))
    if mezz and not any(r['id'].startswith('M') for r in geometric):
        from storey_physics import spacing
        d=(spacing(pack) or {}).get('rise') or (pack.get('level_hints') or {}).get('rise') or median(r['h'] for r in main[1:])
        tops=[b['z'][1] for b in entry if b['z'][1]<ground['z']+2*d]
        # The top of the entrance, not its median pane head, bounds the
        # ground storey. A short side door must not pull this through glass.
        m=(max(tops) if tops else ground['z']+d)
        upper_start=original[2]-d if len(original)>3 else m+d
        if min(m-ground['z'],upper_start-m)>1.5:
            geometric[0]['h']=round(m-ground['z'],6)
            geometric.insert(1,dict(id='M',h=round(upper_start-m,6),plan='mezzanine'))
            end=marks[-1];upper=geometric[2:len(main)+1]
            zs=[upper_start+i*d for i in range(len(upper))]
            fit=fit_segment([m,*zs,end],list(range(1,len(zs)+1)),d,observations,pack)
            zs=fit[1:-1]
            geometric[1]['h']=round(zs[0]-m,6)
            for i,r in enumerate(upper):r['h']=round((zs[i+1] if i+1<len(zs) else end)-zs[i],6)
            notes.append('图名有夹层；M 按入口上口及上段窗距暂排，须按楼梯核分界。')
        else:
            h=geometric[0]['h']/2
            geometric[0]['h']=round(h,6)
            geometric.insert(1,dict(id='M',h=round(h,6),plan='mezzanine'))
            notes.append('图名有 M，入口上口与楼面候选冲突；G/M 暂均分占位，须看剖面重排。')
    facts=L.pack_facts(pack)
    ev=L.collect(facts)
    ev['terraces']=[dict(source=source,scope=L.names(f.get('scope_ids') or answer.get('scope_ids')),text=f.get('text'))
                    for source,answer in facts.items() for f in answer.get('facts',[])
                    if re.search(r'FLAT ROOF|平台|露台',str(f.get('text','')),re.I)]
    if not ev['scopes']:
        ev['scopes']=L.caption_scopes(pack)
    printed=L.printed_candidate(geometric,ev,(pack.get('level_hints') or {}).get('rise') or 3.5)
    candidates=[dict(levels=geometric,reason='分窗型等距拟合；屋面余高独立',kind='geometry')]
    if printed:
        ground_row=next((r for r in printed['levels'] if r['id']=='G'),None)
        if ground_row and 'G' not in ev['heights'] and 'G' not in ev.get('clear_heights',{}):
            remaining=marks[-1]-ground['z']-sum(r['h'] for r in printed['levels'] if L.above(r) and r['id']!='G')
            d=(pack.get('level_hints') or {}).get('rise') or 3.5
            if d<remaining<2.5*d:
                ground_row['h']=round(remaining,6)
                notes.append('未标 G 高度暂承接主屋面余高；须核店面/裙楼，不是图注尺寸。')
        for r in printed['levels']:r.setdefault('plan','std')
        candidates.insert(0,dict(levels=printed['levels'],reason='图注标高差/层高优先；窗排只核对',kind='printed'))
    if printed and set(ev.get('clear_heights',{}))-set(ev.get('slab_thicknesses',{})):
        companion=L.printed_candidate(geometric,dict(ev,slab_hypothesis=.3),(pack.get('level_hints') or {}).get('rise') or 3.5)
        for r in companion['levels']:r.setdefault('plan','std')
        candidates=[dict(levels=printed['levels'],reason='图注净高加0.20m板厚假设；板厚待核',kind='clear-height'),
                    dict(levels=companion['levels'],reason='图注净高加0.30m板厚假设；与 A 比层高',kind='clear-height')]
    # Where captions supply a different possible physical count, keep that
    # alternative explicitly. Never stretch the upper windows to fit a label.
    highest=max((int(n[1:]) for ns in ev['scopes'].values() for n in ns if re.fullmatch(r'F\d+',n)),default=0)
    wanted=highest+1+int(mezz)
    single_count=sum(len(ns)==1 and ns[0].startswith('F') for ns in ev['scopes'].values())
    if not printed and highest and single_count>=2 and 0<len(main)-wanted<=3:
        revised=[dict(r) for r in geometric if L.above(r)]
        while len(revised)>wanted:
            # Remove a low, weak seam; upper repeated windows keep their count.
            ix=min(range(min(4,len(revised)-1)),key=lambda i:revised[i]['h']+revised[i+1]['h'])
            revised[ix]['h']+=revised[ix+1]['h'];revised.pop(ix+1)
        label=['G']+(['M'] if mezz else [])+['F'+str(n) for n in range(1,highest+1)]
        for r,n in zip(revised,label):r['id']=n
        revised += [dict(r) for r in geometric if not L.above(r)]
        candidates=[dict(levels=revised,kind='caption-count',reason=f'按图名至F{highest}列层，低段合并；是否跳号须看小剖面'),candidates[0]]
    if not printed and pack.get('outlines'):
        sections=pack['outlines']
        stable=max(sections,key=lambda r:r['z'][1]-r['z'][0])
        bottom=stable['z'][0];d=(max(groups,key=lambda g:g.get('bands',0)).get('rise',0) if groups else 0)
        if d and bottom>ground['z']+d:
            changes=[r['z'][1] for r,t in zip(sections,sections[1:])
                     if abs(r['area']-t['area'])>.12*r['area'] and abs(r['z'][1]-bottom)<.8*d]
            if changes:bottom=min(changes)
            upper=max(1,round((marks[-1]-bottom)/d))
            low=max(1,round((bottom-ground['z'])/max(d,4.5)))
            # Reconstruction is offered only when the repeated zone itself
            # accounts for the missing lines; a tiny facade sub-run cannot
            # renumber a whole building.
            supporting=any(g.get('correlated') and g['z'][0]<bottom+d and g['z'][1]>marks[-1]-d for g in groups)
            if supporting and upper+low>=len(main)+2 and bottom<.45*marks[-1]:
                upper_h=(marks[-1]-bottom)/upper
                if abs(upper_h/d-1)<.04:
                    label=['G']+['F'+str(i) for i in range(1,low+upper)]
                    skipped=[]
                    if highest>=len(label):
                        deficit=highest-(len(label)-1)
                        singles={n for ns in ev['scopes'].values() if len(ns)==1 for n in ns}
                        skipped=[n for n in (4,13,14) if 'F'+str(n) not in singles][:deficit]
                        if len(skipped)==deficit:label=['G']+['F'+str(i) for i in range(1,highest+1) if i not in skipped]
                    hh=[(bottom-ground['z'])/low]*low+[upper_h]*upper
                    seq=[dict(id=n,h=round(h,6),plan='ground' if i==0 else 'podium' if i<low else 'std') for i,(n,h) in enumerate(zip(label,hh))]
                    seq[0]['z']=ground['z'];seq += [dict(r) for r in geometric if not L.above(r)]
                    boundaries=[ground['z']]
                    for h in hh:boundaries.append(boundaries[-1]+h)
                    boundaries=fit_segment(boundaries,list(range(low,len(hh))),d,observations,pack)
                    for i,r in enumerate(seq[:len(hh)]):r['h']=round(boundaries[i+1]-boundaries[i],6)
                    reason=f'裙楼/塔楼分开：上段{upper}层等距，下段{low}层暂均分'
                    if skipped:reason+='；暂跳'+','.join(map(str,skipped))+'仅是假设，须核小剖面'
                    candidates=[dict(levels=seq,kind='segmented-count',reason=reason),candidates[0]]
    if len(ev['elevations'])>=2 and ev['terraces']:
        import storey_physics as S
        from joint_levels import candidate
        geom=pack.get('storey_geometry') or S.mesh_evidence(pack)
        d=(pack.get('level_hints') or {}).get('rise') or (S.spacing(pack) or {}).get('rise')
        joint=candidate(candidates,pack,geometric,ev,geom,d) if d else None
        if joint:
            for r in joint['levels']:r.setdefault('plan','std')
            candidates=[dict(levels=joint['levels'],kind='joint',reason='标高差、露出平台及窗距联合约束；推测跳号仍须读图'),candidates[0]]
    if len(candidates)==1:
        fallback=[dict(r) for r in raw]
        for r in fallback:r.pop('z',None)
        fallback[0]['z']=ground['z']
        # Keep the original upper elevations, not shift every line with G.
        fallback[0]['h']=original[1]-ground['z']
        if mezz and not any(r['id'].startswith('M') for r in fallback):
            h=fallback[0]['h']/2;fallback[0]['h']=h;fallback.insert(1,dict(id='M',h=h,plan='mezzanine'))
        if any(abs(a['h']-b['h'])>.05 for a,b in zip(geometric,fallback)) or len(geometric)!=len(fallback):
            candidates.append(dict(levels=fallback,reason='逐排窗间原相位；与 A 的等距假设对照',kind='local'))
        elif ground['alternatives']:
            alternative=[dict(r) for r in geometric];other=ground['alternatives'][0]
            alternative[0]['z']=other['z'];alternative[0]['h']+=ground['z']-other['z']
            candidates.append(dict(levels=alternative,reason=f"改按 {other['side']} 面 Z={other['z']:g}；上层楼面相同",kind='ground'))
    if len(candidates)==1 and not printed:
        pitch=next((g for g in groups if g.get('kind')=='窗带' and g.get('bands',0)>=5 and
                    abs(g.get('rise',0)/((pack.get('level_hints') or {}).get('rise') or g['rise'])-1)>.1),None)
        if pitch:
            stable=max(pack['outlines'],key=lambda r:r['z'][1]-r['z'][0]);bottom=stable['z'][0]
            prefix=[dict(r) for r in main if r['z']<bottom-.1]
            if prefix and prefix[-1]['z']<bottom and marks[-1]>bottom:
                prefix[-1]['h']=bottom-prefix[-1]['z'];n=max(1,round((marks[-1]-bottom)/pitch['rise']))
                seq=prefix+[dict(id='F0',h=(marks[-1]-bottom)/n,plan='std') for _ in range(n)]
                number=0
                for r in seq:
                    if r['id'].startswith('F'):number+=1;r['id']='F'+str(number)
                    r.pop('z',None)
                seq[0]['z']=ground['z'];seq[0]['h']+=original[0]-ground['z']
                seq += [dict(r) for r in geometric if not L.above(r)]
                candidates.append(dict(levels=seq,kind='pitch-conflict',reason=f"另按普通窗距{pitch['rise']:g}m排上段{n}层；与横向分格计层冲突，裙楼待核"))
        if len(candidates)==1 and highest and wanted<len(main):
            seq=[dict(r) for r in geometric if L.above(r)];turn=0
            while len(seq)>wanted and len(seq)>2:
                indices=range(min(4,len(seq)-1)) if turn%2==0 else range(max(0,len(seq)-4),len(seq)-1)
                i=min(indices,key=lambda j:seq[j]['h']+seq[j+1]['h'])
                seq[i]['h']+=seq[i+1]['h'];seq.pop(i+1);turn+=1
            number=0
            for r in seq:
                if r['id'].startswith('F'):number+=1;r['id']='F'+str(number)
            seq += [dict(r) for r in geometric if not L.above(r)]
            candidates.append(dict(levels=seq,kind='caption-minimum',reason=f'另以图名到F{highest}为层数案，合并低/高段弱线；图名不保证是最高层，须核小剖面'))
        if len(candidates)==1:
            seq=[dict(r) for r in geometric]
            body=[r for r in seq if L.above(r)]
            if len(body)>1:
                d=(pack.get('level_hints') or {}).get('rise') or median(r['h'] for r in body)
                delta=min(.05*d,.1*body[-1]['h'])
                body[0]['h']+=delta;body[-1]['h']-=delta
                candidates.append(dict(levels=seq,kind='phase-uncertain',reason=f'上段整体相位另移{delta:.2f}m，主屋面不变；窗框/横格未能唯一定位，须看图'))
    if image_used and not printed and not mezz and len(candidates[0]['levels'])==len(raw):
        image_rows=[]
        for i,row in enumerate(main):
            r=dict(id=row['id'],h=round(image_marks[i+1]-image_marks[i],6),plan=row.get('plan','std'))
            if i==0:r['z']=ground['z']
            image_rows.append(r)
        image_rows += [dict(r) for r in geometric if not L.above(r)]
        alternative=dict(levels=image_rows,reason='多面亮带相位排法；与窗框候选相位冲突，须看原立面选',kind='image-phase')
        candidates=[alternative,candidates[0]] if image_reliable else [candidates[0],alternative]
    basement=bool(re.search(r'basement|地库|地庫|地下室|\bB/F\b',text,re.I) or any(n.startswith('B') for n in ev['sequence'])
                  or any(n.startswith('B') for ns in ev['scopes'].values() for n in ns))
    if basement:
        ns=sorted({n for n in ev['sequence'] if n.startswith('B')}|
                  {n for scope in ev['scopes'].values() for n in scope if n.startswith('B')}) or ['B1']
        notes.append('图示地库 '+','.join(ns)+'；未标高度独立待核，不参与地上拟合。')
        pack['level_basements']=[dict(id=n,h=ev['heights'].get(n),z=None,evidence='图名/图注',status='须读图核底标高') for n in ns]
    for c in candidates:
        if c['kind'] in ('segmented-count','caption-count') and len(c['levels'])>1 and c['levels'][0]['id']=='G' and c['levels'][1]['id']=='F1':
            first=c['levels'][0];second=c['levels'][1];z=first.get('z',ground['z'])+first['h']
            hits=bands.line_hits([z],observations)
            if any('opening' in h['kinds'] for h in hits):
                d=(pack.get('level_hints') or {}).get('rise') or 3.5
                heads=[b['z'][1]+.05 for b in observations if b['kind']=='opening' and b['z'][0]<ground['z']+.5 and abs(b['z'][1]-z)<.4*d]
                possible=[v for v in heads if v-first.get('z',ground['z'])>=2.2 and second['h']-(v-z)>=2.2]
                best=min(possible,key=lambda v:(len(bands.line_hits([v],observations)),abs(v-z)),default=z)
                if len(bands.line_hits([best],observations))<len(hits):
                    first['h']=round(first['h']+best-z,6);second['h']=round(second['h']-best+z,6)
                    c['reason']+='；低段避开入口上口'
        zz=0;lines=[]
        for r in c['levels']:
            zz=r.get('z',zz)
            if L.above(r) and r['id']!='G':lines.append(zz)
            zz+=r['h']
        c['cuts']=bands.line_hits(lines,observations)
        if c['cuts']:c['reason']+=f"；{len(c['cuts'])} 处候选开口冲突待核"
    # A re-fit of the same physical count cannot create extra opening cuts.
    # Keep the old phase as a visible alternative when the evidence is tied.
    original_rows=[dict(r) for r in raw]
    for r in original_rows:r.pop('z',None)
    original_rows[0]['z']=ground['z'];original_rows[0]['h']=original[1]-ground['z']
    original_cuts=bands.line_hits(original[1:-1],observations)
    if (candidates[0]['kind']=='geometry' and not mezz and len(candidates[0]['cuts'])>len(original_cuts)):
        oldchoice=dict(levels=original_rows,kind='preserved',cuts=original_cuts,
                       reason='新拟合新增开口冲突，保留原窗间相位；原冲突仍待核')
        candidates=[oldchoice,candidates[0]]
    pack['level_drafts']=candidates[:2]
    pack['level_notes']=notes+['普通窗、店面和门洞不可被楼板切开；连招牌横披算同层，连续幕墙除外。']
    pack['level_hints']=dict(pack.get('level_hints') or {},z=marks,why=['入口基准']+['分段窗距拟合']*(len(marks)-2)+['主屋面'],
                            opening_conflicts=candidates[0]['cuts'])
