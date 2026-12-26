"""按实际重复标高核对同段层数，只给看图提示。"""
import json
from pathlib import Path
from statistics import median


def compare(rows,levels,faces):
    glass={s:[] for s in faces}
    for s,group in faces.items():
        for r in group:
            if r['kind']=='curtain' and 'wall' not in r:
                glass[s].append((r.get('from',-float('inf')),r.get('to',float('inf')),r['selected']))
    curtains=[r for r in rows if r.get('kind')=='curtain' and 'z' in r]
    groups=[]
    for r in rows:
        if r.get('kind') not in ('window','band') or r['repeat']<2: continue
        rise=r['rise']
        h=r['head']-r['sill']
        # 排除细横缝、近满高的玻璃格、标记为幕墙的整段。
        if rise<=0 or not .25*rise<h<.88*rise: continue
        s=r['side']
        x,X=r['start'],r['stop']
        z=(r['sill']+r['head'])/2
        for i in range(r['repeat']):
            center=z+i*rise
            if any(c['side']==s and c['z'][0]<=center<=c['z'][1] and
                   min(X,c['stop'])-max(x,c['start'])>.7*(X-x) for c in curtains): continue
            hosts=[l['id'] for l in levels if l['z']<=center<l['z']+l['height']]
            if any(min(X,b)-max(x,a)>.7*(X-x) and any(k in use for k in hosts)
                   for a,b,use in glass.get(s,())): continue
            # 相近排距、同相位的多列窗只计一次。
            for g in groups:
                if g['side']!=s or abs(g['rise']-rise)>.06*rise: continue
                dist=min(abs(v-center) for v in g['z'])
                if min(dist,abs(dist-rise))<.24*rise: break
            else:
                g=dict(side=s,rise=rise,z=[],rows=set())
                groups.append(g)
            g['rows'].add(r['id'])
            if all(abs(v-center)>.24*rise for v in g['z']): g['z'].append(center)
    for g in groups:
        z=sorted(g['z'])
        if len(z)<2: continue
        step=median([b-a for a,b in zip(z,z[1:])])
        low,high=z[0]-step/2,z[-1]+step/2
        inside=[l['id'] for l in levels if low<=l['z']+l['height']/2<high]
        yield dict(side=g['side'],rows=sorted(g['rows']),bands=len(z),levels=inside,
                   z=[round(low,2),round(high,2)],rise=round(step,3),match=len(inside)==len(z))


import re, math
from itertools import combinations
import numpy as np

def roof(pack):
    """同时看突降前后的持续面积，忽略薄檐和塔顶小构件。"""
    sections=pack.get('outlines',[])
    if not sections:return []
    top=sections[-1]['z'][1]
    def area(lo,hi):
        return sum(r['area']*max(0,min(hi,r['z'][1])-max(lo,r['z'][0])) for r in sections)/(hi-lo)
    candidates=[]
    for i,r in enumerate(sections):
        h=r['z'][1]
        if h<.55*top:continue
        before=area(h-4,h)
        after=area(h,h+3)
        if before and after<.72*before and (i==len(sections)-1 or sections[i+1]['area']<.75*r['area']):
            candidates.append((h,before-after,before,after))
    # 高塔大裙房的退台可能比塔顶面积变化更大。优先比较上段内的持续收缩。
    high=[c for c in candidates if c[0]>=.76*top] or candidates
    return [c[0] for c in sorted(high,key=lambda x:-x[1]) if c[1]>=.48*max(v[1] for v in high)]

def grid_runs(a,scale):
  from scipy.signal import find_peaks,correlate
  from scipy.ndimage import uniform_filter1d
  # 去掉缓慢变化的反光，用一阶、二阶相关峰确认格距；只计局部仍然重复的高度。
  d=max(1,round(.16*scale))
  if len(a)<=d or scale<1:return
  x=np.minimum(1,abs(a[d:]-a[:-d])/18).mean(1)
  x=x-uniform_filter1d(x,round(2*scale))
  ac=correlate(x,x)[len(x)-1:]/max(np.dot(x,x),.0001)
  peak=find_peaks(ac,prominence=.08)[0]
  good=[i for i in peak if 2.6<=i/scale<=5.5 and 2*i<len(ac) and ac[i]>.22 and max(ac[2*i-2:2*i+3])>.1]
  if not good:return
  i=max(good,key=lambda i:ac[i])
  f=lambda x:uniform_filter1d(x,i)
  a,b=x[:-i],x[i:]
  value=f(a*b)/np.maximum(.0001,np.sqrt(np.maximum(0,f(a*a)*f(b*b))))
  hits=np.flatnonzero(value>.3)
  if not len(hits):return
  for part in np.split(hits,np.flatnonzero(np.diff(hits)>.8*i)+1):
    lo=max(0,part[0]-.4*i);hi=min(len(x),part[-1]+1.4*i)
    if hi-lo>3.7*i:yield [float(v)/scale for v in (lo,hi,i)]

def periodic(pack,root):
    from rows import chains,find_peaks,raster
    from PIL import Image
    import prepare
    found=[]
    runs=[]
    def scan(z,side,kind):
        for ix in chains(z,2.5,5.5,.25,5):
            a=z[ix]
            step=(a[-1]-a[0])/(len(a)-1)
            if not 2.5<=step<=5.5:continue
            found.append(dict(side=side,z=[a[0],a[-1]],rise=step,bands=len(a)-1,rows=[],kind=kind))
    sections=pack.get('outlines',[])
    for sign in (1,-1):
        points=[(a['z'][1],a['area']-b['area']) for a,b in zip(sections,sections[1:]) if sign*(a['area']-b['area'])>.002*a['area']]
        for _,delta in points:
            scan(np.array([z for z,d in points if abs(d-delta)<.3*abs(delta)]),'截面','截面周期')
    if pack.get('bounds'):
        for name in prepare.SIDES:
            path=raster(root,name)
            if not path.is_file():continue
            with Image.open(path) as im:
                scale=(max(im.size)-88)/max(pack['bounds'][1][int(name in ('East','West'))],pack['bounds'][1][2])
                crop=im.crop((44,44,im.width-44,im.height-44)).convert('L')
                if crop.width>384:crop=crop.resize((384,crop.height),Image.Resampling.BILINEAR)
                gray=np.asarray(crop,dtype='f')[::-1]
            if not gray.size:continue
            # 横向长线以列支持率计分，避免反光亮度支配整个立面。
            for lo,hi,step in grid_runs(gray,scale):
                runs.append((name[0],lo,hi,step))
            diff=abs(np.diff(gray,axis=0))
            support=(diff>10).mean(1)
            peaks,_=find_peaks(support,distance=2.3*scale,prominence=.09,height=.13)
            scan((peaks+1)/scale,name[0],'横向分格')
    for side,lo,hi,step in runs:
        peers=[(s,a,b,d) for s,a,b,d in runs if s!=side and abs(d-step)<.04*step
               and min(hi,b)-max(lo,a)>.7*max(hi-lo,b-a)]
        if peers:
            count=round((hi-lo)/step)
            found.append(dict(side=side,z=[lo,hi],rise=step,bands=count,rows=[],kind='横向分格',correlated=True))
    return found

def summarize(pack,root,rows=None):
    if rows is None:rows=json.loads((root/'rows.json').read_bytes())
    groups=[]
    for r in rows:
        step=r.get('rise',0)
        if r.get('kind') not in ('window','band') or r['repeat']<3 or not 2.5<=step<=5.6:continue
        if not .18*step<r['head']-r['sill']<.93*step:continue
        center=(r['sill']+r['head'])/2
        lo=center-step/2
        groups.append(dict(side=r['side'],z=[lo,lo+step*r['repeat']],rise=step,bands=r['repeat'],rows=[],kind='窗带'))
    groups+=periodic(pack,root)
    out=[]
    def obscured(g):
        # 多面连续横格比局部反光产生的短窗排更可信。
        if g.get('correlated'):return False
        a,b=g['z']
        return any(k.get('correlated') and k['bands']>=g['bands']*1.2 and
                   min(b,k['z'][1])-max(a,k['z'][0])>.8*(b-a) for k in groups)
    for g in sorted((g for g in groups if not obscured(g)),key=lambda g:(g['kind']!='窗带',-g['bands'])):
        lo,hi=g['z']
        for o in out:
            a,b=o['z']
            overlap=min(b,hi)-max(a,lo)
            if abs(o['rise']-g['rise'])<=.055*g['rise'] and overlap>.56*min(hi-lo,b-a):
                if o['kind']==g['kind']:
                    o['rows']+=g['rows']
                    o['sides'].add(g['side'])
                    if g['bands']>=o['bands']-1 or g.get('correlated') and g['bands']>=.75*o['bands']:o['low']=min(o['low'],g['bands'])
                break
        else:
            out.append(dict(g,low=g['bands'],sides={g['side']}))
    for g in out:
        g['sides']=sorted(g['sides'])
        g['z']=[round(float(v),2) for v in g['z']]
        g['rise']=round(float(g['rise']),3)
    return sorted(out,key=lambda x:x['z'][0])

def describe(pack):
    lines=['','## 数层（米，候选须看立面核实）']
    groups=pack.get('storeys',[])
    for g in groups:
        lo,hi=g['z']
        count=str(g['bands']) if g['low']==g['bands'] else f"{g['low']} 到 {g['bands']}"
        unit='条窗带' if g['kind']=='窗带' else '个'+g['kind']+'周期' if g['kind']=='横向分格' else '个截面周期'
        lines.append(f"- {''.join(g['sides'])} 高 {lo:.1f}–{hi:.1f} 有 {count} {unit}，间距 {g['rise']:.2f}"+('，分格可能是层内横缝' if g['kind']=='横向分格' else ''))
    if not groups:lines.append('窗带、横向分格和截面周期数不出，请看立面。')
    heights=roof(pack)
    lines.append('主屋面候选（截面面积骤降处） '+('、'.join(map(str,heights)) or '不明确，请看截面'))
    texts=[*pack.get('captions',{}).values(),*(q['text'] for q in pack.get('said',[])),*pack.get('reading',{}),*(pack.get('notes') or [])]
    seen=set()
    for t in texts:
        for m in re.finditer(r'(?<![\d.])(f?)0*(\d+)\s*(?:楼|層|层|f|/f)?\s*[-~–—至到]\s*f?0*(\d+)\s*(楼|樓|层|層|f|/f)?(?![\d]|\.\d)',str(t),re.I):
            if not (m[1] or m[4]) and not re.search('floor|楼|层|層|樓',str(t),re.I):continue
            a,b=int(m[2]),int(m[3])
            if a>=b or (a,b) in seen:continue
            if not groups:
                lines.append(f'{a}–{b} 楼共 {b-a+1} 个号，窗带不明确，请看立面')
                continue
            seen.add((a,b))
            options=sorted([*range(a+(4-a)%10,b+1,10),*([13] if a<=13<=b else [])])
            n=b-a+1
            before=len(lines)
            for g in groups:
                for k in range(g['low'],g['bands']+1):
                    if not 0<=n-k<=len(options):continue
                    choices=' 或 '.join('、'.join(map(str,v)) for v in combinations(options,n-k))
                    lines.append(f"{a}–{b} 楼共 {n} 个号，{g['kind']} {k}，"+(f'去掉 {choices} 正好对上，按图定' if choices else '数量相符'))
            if before==len(lines):
                lines.append(f'{a}–{b} 楼共 {n} 个号，未与单段条数对上，请核范围与跳号')
    return list(dict.fromkeys(lines))

def assess(b,root):
    pack=b.pack
    if 'storeys' not in pack and (root/'rows.json').exists():
        try:
            # 旧备料没有预先量过分格。仅缓存复核数字，换图或换窗排即重算。
            files=[root/'rows.json',root/'pack.json',*root.glob('*.png'),*root.glob('*.webp'),Path(__file__)]
            stamp={p.name:[p.stat().st_size,p.stat().st_mtime_ns] for p in files if p.exists()}
            cache=root.parent/'audit/storeys.json'
            stored=json.loads(cache.read_bytes()) if cache.exists() else {}
            if stored.get('stamp')==stamp:pack['storeys']=stored['groups']
            else:
                pack['storeys']=summarize(pack,root)
                if cache.parent.exists():
                    cache.write_text(json.dumps(dict(stamp=stamp,groups=pack['storeys']),ensure_ascii=False),encoding='utf8')
        except (OSError,ValueError,KeyError,TypeError):
            b.review.append('窗带候选读取失败，请看立面核对层数')
    if (root/'rows.json').is_file():
        from regular import check_lines
        records=json.loads((root/'rows.json').read_bytes())
        cuts=check_lines(records,b.levels,pack.get('level_hints',{}).get('z',()))
        b.stats['window_cuts']=cuts
        b.review.extend(cuts)
    heights=roof(pack)
    levels=[l for l in b.levels if not re.search(r'(?:RF\d*|ROOF|CROWN|屋顶|天台)$',l['id'],re.I)
            and not re.fullmatch(r'B\d+',l['id']) and l['z']>=-.5]
    if not levels:levels=b.levels
    if not levels:return
    # 并排附楼的夹层与主塔不一定同标高，重叠时不能把两栋的层数相加。
    last=max(levels,key=lambda l:l['z']+l['height'])
    def main_stack(rows):
        stack=[]
        for l in sorted(rows,key=lambda r:(r['part']==last['part'],r['z']+r['height']),reverse=True):
            if not any(min(v['z']+v['height'],l['z']+l['height'])-max(v['z'],l['z'])>.01
                       for v in stack):stack.append(l)
        return stack
    levels=main_stack(levels)
    top=last['z']+last['height']
    groups=pack.get('storeys',[])
    if heights and abs(top-heights[0])>=last['height']/2:
        g=max(groups,key=lambda g:g['bands'],default=None)
        hint=f"{g['kind']} {g['bands']}，间距 {g['rise']:.2f} 米" if g else '未读出可靠窗带'
        b.review.append(f"主屋面约 {heights[0]:g} 米，现 {len(set(l['z'] for l in levels))} 层，{last['id']} 楼面 {last['z']:g} + 层高 {last['height']:g} = {top:.2f} 米，{hint}，请核跳号、调整层数或层高")
    for g in groups:
        lo,hi=g['z']
        inside=[l for l in levels if lo<=l['z']+l['height']/2<hi]
        if heights and abs(hi-heights[0])<.6*g['rise'] and g['kind']=='窗带':
            inside+=[l for l in levels if l['z']+l['height']/2>=hi and abs(l['height']-g['rise'])<.15*g['rise']]
        n=len(set(l['z'] for l in inside))
        g['levels']=[l['id'] for l in inside]
        if g['low']<=n<=g['bands']:continue
        h=median(l['height'] for l in inside or levels)
        b.review.append(f"{g['kind']}候选 {lo:.1f}–{hi:.1f} 米读到 {str(g['low'])+'–' if g['low']!=g['bands'] else ''}{g['bands']} 条，间距 {g['rise']:.2f} 米，现 {n} 层，层高约 {h:.2f} 米，请核跳号或按间距调 levels.h")
    b.stats['bands']=groups



def legacy_draft(pack):
    """只拟有周期支撑的层表。截面退台和图名是独立证据，冲突保留给读图人。"""
    import re
    groups=pack.get('storeys',[])
    rows=pack['outlines']
    street=median([g['z_m'] for g in pack.get('street',{}).values() if g] or [0])
    if not rows:return ['没把握，请看立面。']
    top=rows[-1]['z'][1]
    main=(roof(pack) or [top])[0]
    hints=pack.get('level_hints',{})
    if not groups and not hints:return ['层表没把握，请看立面。']
    if not groups:groups=[dict(kind='窗带',bands=len(hints['z'])-1,rise=hints['rise'],z=[street,main],sides=[])]
    best=max(groups,key=lambda t:t['bands']*(1.2 if t['kind']=='窗带' or t.get('correlated') else 1))
    step=best['rise']
    related=[g for g in groups if abs(g['rise']-step)<step*.045]
    start=max(street,min(g['z'][0] for g in related))
    changes=[r['z'][1] for r,t in zip(rows,rows[1:]) if street+2.2<r['z'][1]<main-2.2
             and abs(r['area']-t['area'])>.11*r['area']]
    # 周期开始处附近优先用退台，门厅、裙楼不强套塔楼层高。
    near=[v for v in changes if abs(v-start)<.8*step]
    if near:start=min(near,key=lambda v:abs(v-start))
    if start-street<2.3:start=street
    count=max(1,round((main-start)/step))
    lower=max(1,round((start-street)/max(3.5,step))) if start>street else 0
    if main<=start and not hints:return ['层表没把握，请看立面。']
    evidence='、'.join(f"{''.join(g['sides'])}{g['kind']}{g['bands']}段" for g in related)
    if hints:
        main=hints['z'][(-2 if top-main>=1.8 else -1)]
    total=len(hints['z'])-1-int(hints['why'][-1]=='屋顶构架待核') if hints else count+lower
    text=' '.join([*(q['text'] for q in pack.get('said',[])),*pack.get('notes',[]),*map(str,pack.get('captions',{}).values())])
    titles=[]
    for m in re.finditer(r'(?<![a-z\d])(?:f|floor[-_ ]?)0*(\d+)(?:[-~至到]f?0*(\d+))?|(?<!\d)(\d+)\s*(?:楼|樓|层|層|f)?\s*[-~至到]\s*(\d+)\s*(?:楼|樓|层|層|f)',text,re.I):
        a,b=map(int,(m[1] or m[3],m[2] or m[4] or m[1]))
        if a<=b and (a,b) not in titles:titles.append((a,b))
    skipped=set()
    for m in re.finditer(r'(?:不设|不設|跳过|跳過|跳号|跳號|略去|无|無)\s*([fF]?\d+(?:\s*[、,，和及与與]\s*[fF]?\d+)*)\s*(?:楼|樓|层|層|[fF])',text):
        skipped.update(map(int,re.findall(r'\d+',m[1])))
    names=['G']
    if total>1 and re.search('mezzanine|夹层|閣樓|阁楼',text,re.I):names.append('M')
    names.extend('F'+str(i) for i in range(1,total-len(names)+len(skipped)+1) if i not in skipped)
    names=names[:total]
    notes=[]
    if skipped:notes.append('按原话跳过 '+ '、'.join(map(str,sorted(skipped)))+' 楼。')
    if titles:
        notes.append('原话和图名标层 '+ '、'.join(str(a) if a==b else f'{a}–{b}' for a,b in titles)+'，未明跳号请核。')
        last=max(b for a,b in titles)
        high=max([int(k[1:]) for k in names if k.startswith('F')] or [0])
        if last>high:
            notes.append(f'图到 F{last}，实测只排到 {names[-1]}，请核层距、跳号和屋面。')
    def segment(keys,h,plan,why):
        # 实测高度和图面适用层分别处理，图名只切模板，不擅自增减实层。
        runs=[]
        for key in keys:
            n=int(key[1:]) if key.startswith('F') else None
            title=next(((a,b) for a,b in titles if n is not None and a<=n<=b),None)
            if n is not None and runs and runs[-1][1]==title and runs[-1][0][-1]=='F'+str(n-1):
                runs[-1][0].append(key)
            else:runs.append(([key],title))
        for seq,title in runs:
            label=seq[0] if len(seq)==1 else seq[0]+'-'+seq[-1]
            template='ground' if label=='G' else 'mezzanine' if label=='M' else 'p'+str(title[0]) if title else plan
            add(label,h,template,why+('，按原话或图名分段' if title else ''))
    levels=[]
    reasons=[]
    def add(label,h,plan,why):
        rec=dict(id=label,h=round(h,5),plan=plan)
        if not levels:rec['z']=round(street,3)
        levels.append(rec)
        reasons.append(label+' '+why)
    if hints:
        marks=hints['z']
        for i,key in enumerate(names):
            why=f"{marks[i]:g}–{marks[i+1]:g} m，{hints['why'][i+1]}"
            segment([key],marks[i+1]-marks[i],'podium' if marks[i]<start-.5 else 'std',why)
        notes.append('按各面窗间净空及退台估计，核首层、夹层、顶部和分格。')
        if hints.get('cuts'):notes.append(f"有 {len(hints['cuts'])} 处无法同时避开各面窗，详见 pack.json 的 level_hints.cuts。")
    elif lower:
        base=(start-street)/lower
        first=min([v for v in changes if 2.5<v-street<min(1.6*base,start-street-2.3)],default=None)
        g=first or street+base
        add('G',g-street,'ground',f'街面 {street:.2f} 至'+('截面变化' if first or start in changes and lower==1 else '估计层界')+f' {g:.2f}，核门槛')
        if lower>1:
            segment(names[1:lower],(start-g)/(lower-1),'podium',f'下段 {g:.2f}–{start:.2f} 均分，没把握，请看立面')
    if not hints:segment(names[lower:],(main-start)/count,'std',f'{evidence}，约 {step:g} 米一层，上段 {start:.2f} 至主屋面 {main:g}'+('，没把握，请看立面' if abs(count-sum(g['bands'] for g in related))>1 or best['bands']<5 else ''))
    if (hints['why'][-1]=='屋顶构架待核' if hints else top-main>=1.8):add('RF',top-main,'roof',f'主屋面至顶 {top:g}，核实是机房还是构架')
    return ['','## 层表底稿 · 核对后复制，plan 改成自己的模板名','```json',json.dumps({'levels':levels},ensure_ascii=False,separators=(',',':')),'```',*reasons,*notes]


def draft(pack):
    tables=pack.get('level_drafts')
    if not tables:return legacy_draft(pack)
    lines=['','## 层表底稿 · A/B 待读图选择，plan 自改']
    for i,t in enumerate(tables):
        lines += [f"{'AB'[i]}：{t['reason']}", '```json',
                  json.dumps({'levels':t['levels']},ensure_ascii=False,separators=(',',':')), '```']
    if pack.get('level_basements'):
        lines.append('地库独立待核：'+json.dumps(pack['level_basements'],ensure_ascii=False,separators=(',',':')))
    lines.extend(pack.get('level_notes',[]))
    return lines


def openings(rows,pack):
    """Ordinary windows and ground openings; facade copies never count twice.

    Continuous curtain walls are exempt. Short ground glazing and transoms
    remain protected together; a sign/lintel is not by itself a floor.
    """
    seen=set(); base=min((v['z_m'] for v in pack.get('street',{}).values() if v),default=0)
    rise=(pack.get('level_hints') or {}).get('rise') or 3.5
    for r in rows:
        if r.get('kind')=='facet' or r.get('default')=='none':continue
        side=r.get('side',r.get('id','?')[0])
        boxes=r.get('boxes')
        if boxes is None:
            boxes=[dict(kind=r.get('kind'),z=[r.get('sill',0)+i*r.get('rise',0),r.get('head',0)+i*r.get('rise',0)],
                        x=[r.get('start',0),r.get('stop',r.get('width',1)*r.get('count',1))])
                   for i in range(r.get('repeat',1))]
        for b in boxes:
            kind=b.get('kind'); a,t=b['z'];x,X=b['x']
            if kind not in ('window','band','opening','curtain') or t<=a or X<=x:continue
            if kind=='curtain' and (a>base+rise or t-a>1.65*rise):continue
            key=(side,round(x,2),round(X,2),round(a,2),round(t,2),kind)
            if key in seen:continue
            seen.add(key)
            yield dict(side=side,x=[x,X],z=[a,t],kind=kind,id=r['id'],inferred=b.get('inferred',False),offset=b.get('offset',False))


def phase_lines(pack,root):
    """Bright inter-window strips corroborate a periodic run's phase.

    These are image measurements, not printed heights. Keep them separate
    from the openings so a curtain mullion can still be rejected by a reader.
    """
    from PIL import Image
    from scipy.ndimage import gaussian_filter1d,uniform_filter1d
    from scipy.signal import find_peaks
    root=Path(root);cache={};out=[]
    for g in pack.get('storeys',[]):
        if g.get('bands',0)<5:continue
        for side in g.get('sides',[]):
            if side not in 'NESW':continue
            name=dict(N='North',E='East',S='South',W='West')[side]
            if side not in cache:
                path=root/(name+'.webp')
                if not path.exists():continue
                with Image.open(path) as im:
                    scale=(max(im.size)-88)/max(pack['bounds'][1][int(side in 'EW')],pack['bounds'][1][2])
                    pic=im.crop((44,44,im.width-44,im.height-44)).convert('L')
                    if pic.width>256:pic=pic.resize((256,pic.height),Image.Resampling.BILINEAR)
                    cache[side]=(np.asarray(pic,dtype='f')[::-1],scale)
            gray,scale=cache[side];d=g['rise'];lo,hi=g['z']
            a=max(0,round(lo*scale));b=min(len(gray),round(hi*scale))
            if b-a<4*d*scale:continue
            slab=gray[a:b];columns=np.std(slab,axis=0)>6
            if columns.sum()<12:continue
            profile=np.quantile(slab[:,columns],.65,axis=1)
            response=gaussian_filter1d(profile,max(.5,.035*d*scale))-uniform_filter1d(profile,max(3,round(.65*d*scale)))
            ix,_=find_peaks(response,distance=.68*d*scale,prominence=max(4,.35*float(np.std(response))))
            z=(ix+a)/scale
            if len(z)<4:continue
            step=median(np.diff(z))
            if abs(step/d-1)>.035:continue
            out.append(dict(side=side,z=[round(float(v),3) for v in z],rise=d,interval=g['z'],kind='亮带相位候选'))
    return out


def line_hits(lines,observations,margin=.03,include_inferred=False):
    """One conflict per side and floor, irrespective of panes or row IDs."""
    observations=[b for b in observations if include_inferred or not b.get('inferred')]
    out=[]
    for z in sorted(set(lines)):
        sides={b['side'] for b in observations if b['z'][0]+margin<z<b['z'][1]-margin}
        for s in sorted(sides):
            hits=[b for b in observations if b['side']==s and b['z'][0]+margin<z<b['z'][1]-margin]
            out.append(dict(z=round(z,3),side=s,ids=sorted({b['id'] for b in hits}),
                            kinds=sorted({b['kind'] for b in hits})))
    return out
