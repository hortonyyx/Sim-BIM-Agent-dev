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
    runs=[list(g) for _,g in groupby(range(len(floors)),lambda i:i if shells.is_roof(floors[i]) else floors[i]['template'])]
    grid=(b.pack.get('level_hints') or {}).get('rise')
    anchors=set()
    for run in runs:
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
