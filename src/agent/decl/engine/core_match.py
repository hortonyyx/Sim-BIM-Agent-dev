"""备料用井梯符号和密集墙线估计相对朝向，落地用声明的实际井梯复核。"""
from collections import defaultdict
from itertools import combinations
import numpy as np
from PIL import Image
from scipy import ndimage as nd
from scipy.optimize import linear_sum_assignment
from scipy.signal import fftconvolve
import paper,check,shells,overlay
from declare import core_use

def signature(d,root):
    # 图幅尺寸各异，统一到米网格后比较；抑制贯穿整个图幅的外框线。
    sheet=paper.frame(d)
    _,_,w,h=sheet['box']
    if min(w,h)<5:return
    path=root/d['file']
    if not path.exists():return
    with Image.open(path) as im:
        a=np.asarray(im.crop(d['bbox_px']).convert('L').resize((round(w*6),round(h*6)),Image.Resampling.BOX),float)
    ink=np.clip((np.percentile(a,90)-a)/125,0,1)
    density=nd.gaussian_filter(ink,5)
    if not density.max():return
    feature=(ink-nd.gaussian_filter(ink,2))*np.sqrt(density)
    marks=np.zeros_like(ink)
    for t in d.get('blocks',[]):
        if t.get('hint') and t.get('center'):
            x,y=paper.project(paper.matrix(sheet),t['center'])
            j,i=round((h-y)*6),round(x*6)
            if 0<=j<len(a) and 0<=i<a.shape[1]:marks[j,i]=1
    feature*=1+nd.gaussian_filter(marks,12)*2000
    feature=nd.gaussian_filter(feature,.85)
    return (feature/max(1e-9,np.sqrt(np.sum(feature**2)))).astype('float32')

def relative(pack,root):
    drawings=[d for d in pack['drawings'] if not d.get('provisional') and d.get('candidates')]
    features={d['id']:signature(d,root) for d in drawings}
    hints=[]
    for a,b in combinations(drawings,2):
        x,y=features[a['id']],features[b['id']]
        if x is None or y is None or a['image']==b['image']:continue
        scores=[]
        for turn in range(4):
            q=np.rot90(y,turn)
            corr=fftconvolve(x,q[::-1,::-1],mode='full')
            # 不强制对齐纸张中心，但排除只对上图外零星文字的平移。
            mid=(np.array(corr.shape)-1)/2
            radius=.28*np.minimum(x.shape,q.shape)
            window=tuple(slice(round(p-r),round(p+r)+1) for p,r in zip(mid,radius))
            scores.append(float(corr[window].max()))
        runner,best=sorted(scores)[-2:]
        if best<.095 or best-runner<.025 or best<1.14*runner:continue
        angle=scores.index(best)*90
        hints.append(f"{b['id']} 与 {a['id']} 差 {angle} 度（前图逆时针转 {angle} 度，按核心筒线形推测）")
    return hints

def entries(p):
    return [(core_use(role),*g.centroid.coords[0],g.area) for role,g in p['original_core'].values()
            if core_use(role) in ('stairwell','lift')]

def compare(a,b,t):
    xy=np.asarray([v[1:3] for v in a])
    uv=np.asarray(paper.project(t,[v[1:3] for v in b]))
    distances=xy[:,None,:]-uv[None,:,:]
    weights=np.array([[float(r==s)*min(i,j)/max(i,j) for s,_,_,j in b] for r,_,_,i in a])
    def match(delta):
        ds=np.linalg.norm(distances-delta,axis=2)
        scores=weights*np.exp(-.5*(ds/1.8)**2)
        i,j=linear_sum_assignment(-scores)
        return float(scores[i,j].sum()),int(((ds[i,j]<2.4)&(weights[i,j]>.3)).sum())
    result=match(0)
    # 图幅不同时允许公共的轻微配准偏移，不能各井自行移动。
    for role in ('lift','stairwell'):
        aa=xy[[v[0]==role for v in a]]
        bb=uv[[v[0]==role for v in b]]
        if len(aa)!=len(bb) or len(aa)<2:continue
        shift=aa.mean(0)-bb.mean(0)
        if np.linalg.norm(shift)>4:continue
        score,n=match(shift)
        result=max(result,(score*.9,n))
    return result

def audit(b):
    bypart=defaultdict(list)
    for l in sorted(b.levels,key=lambda v:v['z']):bypart[l['part']].append(l)
    for floors in bypart.values():
        refs={}
        seen=set()
        for l in floors:
            k=l['template']
            p=b.plans[k]
            c=p.get('c')
            if not c or not c.get('local') or 'drawing' not in c or 'anchors' in p['raw']:continue
            key=c['drawing']
            if key in refs or (key,k.split('@')[0]) in seen:continue
            seen.add((key,k.split('@')[0]))
            items=entries(p)
            if not items:continue
            d=next(d for d in b.pack['drawings'] if d['id']==key)
            ranked=[]
            for src,(name,old) in refs.items():
                n=min(len(old),len(items))
                inv=np.linalg.inv(paper.matrix(c))
                scores={paper.up(opt):compare(old,items,paper.matrix(opt)@inv)
                        for opt in d['candidates'] if not opt.get('mirror')}
                if c['up'] not in scores:continue
                best=max(scores,key=scores.get)
                score,count=scores[best]
                base,now=scores[c['up']]
                if best!=c['up'] and count>=min(2,n) and count>now and score-base>.22*n and score>.31*n:
                    ranked.append((score-base,src,best,count,now))
                elif base>.46*n:ranked.append((base,src,c['up'],now,now))
            suggestion=max(ranked,default=None)
            shifted=False
            if not suggestion:
                # 图框裁掉一角会使整排井同向偏移。先按井排内部关系定转角，再提醒核控制点。
                for src,(name,old) in refs.items():
                    lifts=[x for x in items if x[0]=='lift']
                    peers=[x for x in old if x[0]=='lift']
                    if min(len(lifts),len(peers))<3:continue
                    def fit(option):
                        t=paper.matrix(option)@np.linalg.inv(paper.matrix(c))
                        xy=np.asarray([v[1:3] for v in peers])
                        uv=np.asarray(paper.project(t,[v[1:3] for v in lifts]))
                        best=0
                        w=np.array([[min(a[3],f[3])/max(a[3],f[3]) for f in lifts] for a in peers])
                        for offset in (xy[:,None,:]-uv[None,:,:]).reshape(-1,2):
                            ds=np.linalg.norm(xy[:,None,:]-uv[None,:,:]-offset,axis=2)
                            # 近似同尺寸的井才有可比性；一对一计数。
                            score=w*np.exp(-.5*(ds/.7)**2)
                            ii,jj=linear_sum_assignment(-score)
                            best=max(best,float(score[ii,jj].sum()))
                        return best
                    results={paper.up(opt):fit(opt) for opt in d['candidates'] if not opt.get('mirror')}
                    if c['up'] not in results or len(results)<2:continue
                    best=max(results,key=results.get)
                    ranked=sorted(results.values())
                    if results[best]>=2.15 and results[best]-results[c['up']]>.85:
                        other=' 或 '+next(o for o in results if o!=best and results[o]==ranked[-2]) if ranked[-1]-ranked[-2]<.22 else ''
                        msg=f"{key} 和 {src} 电梯排列方向不合，plans.{k.split('@')[0]} 的井排方向接近 up={best}{other}。单改 up 仍错位，请一起核 outline、图框及 anchors 平移"
                        b.review.append(msg)
                        b.stats.setdefault('orientation',[]).append(msg)
                        shifted=True
                        break
            if suggestion and suggestion[2]!=c['up']:
                _,src,best,count,now=suggestion
                msg=f"{key} 与 {src} 井梯位置不合，plans.{k.split('@')[0]} 建议改 up 为 {best}，可对齐 {now}→{count} 处，请核街向"
                b.review.append(msg)
                b.stats.setdefault('orientation',[]).append(msg)
            elif not shifted:refs[key]=(k,items)
        missing(b,floors)

def missing(b,floors):
    # 逐井向下追踪，不能因下层另有一组梯井就把中断当成正常起点。
    def shafts(l):
        return {s:c['p'] for s,c in l['layout']['cells'].items() if core_use(c['role'])=='lift'}
    wells=[shafts(l) for l in floors]
    lost=defaultdict(list)
    for i,l in enumerate(floors):
        if not i or shells.is_roof(l):continue
        for name,q in wells[i].items():
            below=[]
            for j in reversed(range(i)):
                v=floors[j]
                if abs(v['z']+v['height']-floors[j+1]['z'])>.001:break
                if wells[j].get(name) is q:break
                if not v['layout']['plan']['out'].covers(q.centroid):break
                if any(q.intersects(p) and overlay.intersection(p,q).area>.35*min(p.area,q.area) for p in wells[j].values()):break
                below.append(v['id'])
            if below:lost[l['id'],check.ranges(reversed(below))].append(name)
    for (start,where),names in lost.items():
        b.review.append(f"{where} 疑漏接梯井 {'、'.join(names)}，{start} 上方有井，请核下层 core、levels 和 up")
