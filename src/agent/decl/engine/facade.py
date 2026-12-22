"""Facade coordinates always increase with world X (S,N) or Y (E,W)."""
import math
from collections import defaultdict
import numpy as np
from rows import raster
import shapely as sh
from PIL import Image
from scipy import ndimage as nd
import check,syntax
from syntax import InputError
from declare import num,ids,evidence,role_name,selected_levels

SIDES={s[0]:s for s in check.SIDE}

def parse_rows(b):
    b.directives=defaultdict(list)
    b.copy_faces={}
    faces={k.upper():v for k,v in b.data.get('facades',{}).items()}
    b.keys('facades',faces,'S N E W')
    for side,v in faces.items():
        if side not in SIDES: continue
        seen=set()
        while isinstance(v,str):
            if v in seen or v.upper() not in faces:
                b.errors.append(side+' 引用错误，请填有效立面或窗排')
                v=[]
                break
            seen.add(v)
            b.copy_faces[side]=v.upper()
            v=faces[v.upper()]
        if not isinstance(v,(list,dict)):
            b.errors.append(side+' 请写窗排列表或引用立面')
            continue
        rows=[v] if isinstance(v,dict) else v
        for i in range(len(rows)):
            try: r=syntax.facade_row(rows,i)
            except Exception:
                b.errors.append(f'{side}[{i}] $ref 请填同面其他排的编号，从 0 起，不可循环')
                continue
            key=f'{side}[{i}]'
            if isinstance(r,dict) and ('use' in r or 'drop' in r):
                b.keys(key,r,'drop levels part' if 'drop' in r else 'use as purpose levels part')
                b.directives[side].append((key,r))
                continue
            if isinstance(r,dict) and 'row' in r:
                b.keys(key,r,'row levels part start stop from to width pitch count sill head repeat rise window fit kind purpose')
                b.rows[side].append(dict(key=key,kind='candidate',raw=r,side=side))
                continue
            if not b.keys(key,r,'levels part window louver door loading open purpose curtain from to width pitch height blank fit wall spandrel exact'): continue
            try:
                token,=[k for k in ('window','door','curtain','blank','louver','loading','open') if k in r]
                kind={'loading':'door','open':'door','louver':'window'}.get(token,token)
                purpose=r.get('purpose',{'loading':'装卸','open':'开放口','louver':'通风'}.get(token))
                if purpose is not None and (not isinstance(purpose,str) or not purpose.strip()):
                    raise InputError('purpose 请写用途文字')
                if token=='louver' and 'from' not in r:
                    a,z=sorted(map(num,r[token]))
                    r={**r,'from':a,'to':z,'width':z-a,'louver':[0,r.get('height',2)]}
                floors=r.get('levels','G' if kind=='door' or token=='louver' else '*')
                selected=selected_levels(floors,b.levels,b.review,'facades.'+key+'.levels',r.get('part'))
                row=dict(key=key,kind=kind,selected=selected,side=side,aperture='open' if token=='loading' else token,purpose=purpose)
                if r.get('exact'):row['exact']=True
                if 'wall' in r:
                    try:
                        (x,y),(u,v)=r['wall']
                        row['wall']=((num(x),num(y)),(num(u),num(v)))
                        if math.dist(*row['wall'])<1e-6 or kind=='blank': raise ValueError
                    except Exception: raise InputError('wall 请写同段外墙上两个不同点 [[x,y],[X,Y]]')
                for k in ('from','to','width','pitch','height','spandrel'):
                    if k in r: row[k]=num(r[k])
                if kind in ('window','door'):
                    a,z=map(num,r[token])
                    if a>z:
                        a,z=z,a
                        b.review.append(f'facades.{key} 区间倒置，已对调两端')
                    if a==z: raise InputError('区间不能为零')
                    row[kind]=[a,z]
                if kind=='blank' and (r['blank'] is not True or row.get('from',-1e8)>=row.get('to',1e8)):
                    raise InputError('blank 请写 true，范围满足 from < to')
                if kind=='window':
                    missing={'from','to','width'}-row.keys()
                    if missing: raise InputError('请补 '+','.join(sorted(missing)))
                    row.setdefault('pitch',row['to']-row['from']+row['width'])
                    if row['width']<=0 or row['pitch']<row['width'] or row['to']<=row['from']:
                        raise InputError('请满足 from < to 和 pitch ≥ width > 0')
                    row['fit']=r.get('fit',False) and not row.get('exact')
                b.rows[side].append(row)
            except Exception as e: b.errors.append(key+' 请写一种 window/louver/door/loading/open/curtain/blank，'+syntax.readable(e,'请核区间和数字'))

def candidate(b,row,index):
    r=row['raw']
    name=r['row']
    if not isinstance(name,str) or name not in index: raise InputError('找不到候选，请核对 pack/rows.json 中的 id')
    source=index[name]
    if source['side']!=row['side']: raise InputError('应写在 '+source['side']+' 面')
    data={**source,**r}
    aperture=r.get('kind','louver' if source.get('kind')=='louver' else 'window')
    if aperture not in ('louver','window'): raise InputError('候选 kind 请写 window 或 louver')
    purpose=r.get('purpose','通风' if aperture=='louver' else None)
    if purpose is not None and (not isinstance(purpose,str) or not purpose.strip()):
        raise InputError('purpose 请写用途文字')
    selected=selected_levels(r.get('levels','*'),b.levels,b.review,'facades.'+row['key']+'.levels',r.get('part'))
    if not selected: return
    count,repeat=data['count'],data['repeat']
    if not all(type(n)==int and n>=1 for n in (count,repeat)):
        raise InputError('扇数 count 和排数 repeat 请填正整数')
    start=num(r.get('from',data['start']))
    pitch,width,rise,sill,head=map(num,(data['pitch'],data['width'],data['rise'],data['sill'],data['head']))
    if 'stop' in r and 'width' not in r: width=num(r['stop'])-start-(count-1)*pitch
    if width<=0 or count>1 and pitch<width: raise InputError('请核对宽度 width 和节距 pitch')
    if head<=sill or repeat>1 and rise<=0: raise InputError('请核对窗台 sill、窗头 head 和排距 rise')
    end=start+(count-1)*pitch+width
    if 'to' in r: end=num(r['to'])
    for j in range(repeat):
        bottom,top=num(sill+j*rise),num(head+j*rise)
        for l in b.levels:
            z,h=l['z'],l['height']
            if l['id'] not in selected or min(z+h,top)-max(z,bottom)<1e-6: continue
            interval=[num(max(0,bottom-z)),num(min(h,top-z))]
            if 'window' in r:
                lo,hi=map(num,r['window'])
                if hi<=lo: raise InputError('window 请填递增的层内上下沿')
                interval=[lo,hi]
            yield dict(key=row['key']+'/'+name,band=j,candidate=name,confidence=source.get('confidence',0),kind='window',aperture=aperture,purpose=purpose,side=row['side'],selected={l['id']},
                       window=interval,width=width,pitch=max(width,pitch),fit=r.get('fit',False),
                       **{'from':start,'to':end})

def resolve_candidates(b,root):
    if not any(r['kind']=='candidate' for rows in b.rows.values() for r in rows): return
    try:
        records=check.prep.read(root/'rows.json')
        index={v['id']:v for v in records}
        if len(index)!=len(records): raise ValueError
    except Exception:
        index={}
        b.errors.append('请补有效的 pack/rows.json 候选列表，id 不可重复')
    for side,rows in b.rows.items():
        expanded=[]
        for row in rows:
            if row['kind']!='candidate':
                expanded.append(row)
                continue
            try:
                result=list(candidate(b,row,index))
                if not result and selected_levels(row['raw'].get('levels','*'),b.levels,part=row['raw'].get('part')):
                    b.review.append(f"facades.{row['key']}：候选标高未落在所选层，已跳过，请核 sill、head 和 rise")
                expanded.extend(result)
            except Exception as e:
                b.errors.append(f"{row['key']} row={row['raw']['row']} "+syntax.readable(e,'请核对候选字段和数字'))
        b.rows[side]=expanded

def spans(r):
    x=r['from']
    while x+r['width']<=r['to']+(1e-3 if 'candidate' in r else 1e-6):
        yield (x,x+r['width'])
        if x+r['pitch']<=x: raise InputError('节距过小，无法推进')
        x+=r['pitch']

def fit(b,root,side):
    """Robust gradient profiles pooled across equal rows. Require contrast gain on both edges."""
    pack=b.pack
    name=SIDES[side]
    def eligible(r): return r['kind']=='window' and 'wall' not in r and r['fit']
    if not pack['bounds'] or not any(map(eligible,b.rows[side])): return
    path=raster(root,name)
    if not path.exists(): return
    gray=np.asarray(Image.open(path).convert('L'),dtype=float)
    _,axis,_,scale,pixel=check.prep.camera(pack['bounds'],name,max(gray.shape))
    if side in 'NW': gray=gray[:,::-1]
    gray=gray[::-1]
    ox,oz=pixel(0,0)
    if side in 'NW': ox=gray.shape[1]-ox
    oz=gray.shape[0]-oz
    gx,gy=[np.abs(nd.gaussian_filter1d(gray,1,axis=i,order=1)) for i in (1,0)]
    step=.05
    delta=np.arange(-8,9)*step
    def sampled(profile,x,offset):
        return np.interp(x*scale+offset-.5,np.arange(len(profile)),profile,left=0,right=0)
    for r in b.rows[side]:
        if not eligible(r): continue
        xs=np.array(list(spans(r)))
        levels=[l for l in b.levels if l['id'] in r['selected']]
        if not len(xs) or not levels: continue
        lo,hi=r['window']
        zs=np.array([l['z'] for l in levels])
        h=min(l['height'] for l in levels)
        # A row already constrained by the ends must keep its declared pitch.
        bound_axis=int(side in 'EW')
        constrained=any(xs[0,0]<l['layout']['plan']['out'].bounds[bound_axis]-1e-6 or
                        xs[-1,1]>l['layout']['plan']['out'].bounds[bound_axis+2]+1e-6 for l in levels)
        def mask(n,base,intervals):
            m=np.zeros(n,bool)
            for a,z in intervals:
                m[max(0,round(base+scale*a)):max(0,round(base+scale*z))]=1
            return m
        mx=mask(gray.shape[1],ox,xs+[.1,-.1])
        mz=mask(gray.shape[0],oz,zs[:,None]+[lo+.1,hi-.1])
        if not mx.any() or not mz.any(): continue
        px=gx[mz].mean(0)
        pz=gy[:,mx].mean(1)
        change={}
        for axis_name,profile,offset,edges in [('x',px,ox,xs),('z',pz,oz,zs[:,None]+[lo,hi])]:
            # Compare repeated edges with their offset neighbours, never tune to a single reflection.
            if axis_name=='x':
                if constrained: continue
                a,p,w=np.meshgrid(delta,delta,delta,indexing='ij')
                x=a[...,None]+edges[:,0]+p[...,None]*np.arange(len(edges))
                y=x+r['width']+w[...,None]
                ok=(x[...,0]>=0)&(y[...,-1]<=r['to']+.0001)&(r['width']+w>.25)&(r['width']+w<=r['pitch']+p)
                ok &= (y[...,-1]+r['pitch']+p>r['to']+1e-6)
                ok &= (abs(x[...,-1]-edges[-1,0])<=.4001)&(abs(y[...,-1]-edges[-1,1])<=.4001)&(abs(a+w)<=.4001)
                penalty=abs(a)+abs(p)+abs(w)
            else:
                a,w=np.meshgrid(delta,delta,indexing='ij')
                x=a[...,None]+edges[:,0]
                y=w[...,None]+edges[:,1]
                ok=(lo+a>=0)&(hi+w<=h)&(hi+w-lo-a>.35)
                penalty=abs(a)+abs(w)
            base=sampled(profile,edges,offset)
            left=sampled(profile,x,offset).mean(-1)
            right=sampled(profile,y,offset).mean(-1)
            score=(left+right)/2
            idx=np.unravel_index(np.argmax(np.where(ok,score-penalty*2,-1)),ok.shape)
            peak=score[idx]
            if (not r['fit'] or not ok[idx] or peak<max(6,base.mean()*1.28,base.mean()+2.5)
                or min(left[idx],right[idx])<4 or max(left[idx],right[idx])>4*min(left[idx],right[idx])
                or len(edges)<2): continue
            change[axis_name]=dict(before=round(float(base.mean()),2),after=round(float(peak),2))
            if axis_name=='x':
                for key,d in [('from',a[idx]),('pitch',p[idx]),('width',w[idx])]:
                    change[key]=num(d)
            else:
                change['bottom'],change['top']=num(a[idx]),num(w[idx])
        if change: b.stats['fit'].append(dict(row=r['key'],**change))
        # Independent local gradient peaks around final edges, for diagnostics only.
        for dim,profile,offset,values in [('x',px,ox,np.array(list(spans(r)))),('z',pz,oz,zs[:,None]+r['window'])]:
            values=values.flatten()
            scores=sampled(profile,values[:,None]+delta,offset)
            valid=(scores.max(1)>6)&(scores.max(1)>2*scores.mean(1))
            errors=abs(delta[scores.argmax(1)])[valid]
            b.stats['windows'][r['key']+dim]=dict(n=len(values),offsets=errors.round(3).tolist())

def parts(g):
    for x in sh.get_parts(g):
        if x.geom_type=='LineString' and x.length>1e-5:
            for a,b in zip(x.coords,x.coords[1:]):
                yield sh.LineString([a,b])

def walls(layout,robust=False):
    out=layout['plan']['out']
    exterior=out.exterior if out.geom_type=='Polygon' else sh.MultiLineString([p.exterior for p in out.geoms])
    result={s:[] for s in SIDES}
    for sid,r in layout['cells'].items():
        edges=list(parts(r['p'].boundary.intersection(exterior)))
        if robust:
            # 斜边被房间切开后共线判断偶尔只返回交点。直墙保留原分段。
            for line in parts(r['p'].boundary):
                a,c=line.coords
                if min(abs(x-y) for x,y in zip(a,c))<1e-7:continue
                if any(exterior.distance(sh.Point(p))>1e-7 for p in (a,c)) or exterior.distance(line.centroid)>1e-7:continue
                if not any(e.distance(line.centroid)<1e-7 for e in edges):
                    edges.extend(parts(line.difference(sh.union_all(edges))) if edges else [line])
        for line in edges:
            a,b=line.coords
            s=check.wall_side(a,b,out)[0]
            j=int(s in 'EW')
            if a[j]>b[j]: a,b=b,a
            if b[j]-a[j]>1e-6: result[s].append((a[j],b[j],sid,a,b))
    return result

def projected(primary):
    # Keep the original face wherever it already covers the projection.
    result={s:[] for s in primary}
    for s,edges in primary.items():
        for _,_,sid,a,c in edges:
            dx,dy=c[0]-a[0],c[1]-a[1]
            if min(abs(dx),abs(dy))<math.sin(math.radians(2.5))*math.hypot(dx,dy): continue
            if s in 'NS': other='E' if (s=='S')==(dx*dy>0) else 'W'
            else: other='S' if (s=='E')==(dx*dy>0) else 'N'
            j=int(other in 'EW')
            if a[j]>c[j]: a,c=c,a
            spans=[(a[j],c[j])]
            for u,v,*_ in primary[other]:
                spans=[(p,q) for i,h in spans for p,q in ((i,min(u,h)),(max(i,v),h)) if q-p>1e-6]
            def at(t): return tuple(m+(n-m)*(t-a[j])/(c[j]-a[j]) for m,n in zip(a,c))
            result[other].extend((i,h,sid,at(i),at(h)) for i,h in spans)
    return result

def row_edges(layout,side,intervals):
    # One coordinate system for a whole row. An ambiguous bend needs a wall per leg.
    primary=layout['walls'][side]
    def hits(edge):
        x,y=edge[:2]
        return any(min(y,v)-max(x,u)>1e-6 for u,v in intervals)
    if any(map(hits,primary)): return primary
    other=list(filter(hits,layout['projected'][side]))
    if not other: return primary
    a,c=other[0][-2:]
    dx,dy=c[0]-a[0],c[1]-a[1]
    if any(abs((x-a[0])*dy-(y-a[1])*dx)>1e-6*math.hypot(dx,dy)
           for edge in other[1:] for x,y in edge[-2:]):
        raise InputError('对应多段斜墙，请按折点分段写 wall')
    return other

def snap_wall(layout,wall):
    out=layout['plan']['out']
    if out.boundary.buffer(.001).covers(sh.LineString(wall)): return wall
    choices=[]
    for a,c in check.segments(out.simplify(0)):
        segment=sh.LineString([a,c])
        pts=tuple(segment.interpolate(segment.project(sh.Point(v))).coords[0] for v in wall)
        offset=max(math.dist(p,q) for p,q in zip(pts,wall))
        if offset<=.5+1e-8 and math.dist(*pts)>1e-6: choices.append((offset,pts))
    if not choices: raise InputError('wall 两端距同一外墙超过半米，请按平面图重取两端')
    return min(choices)[1]

def directed(layout,wall):
    line=sh.LineString(wall)
    if not layout['plan']['out'].boundary.buffer(.001).covers(line):
        raise InputError(f'wall {wall} 不在同一段外墙或天井边上，请核对两端')
    a,c=wall
    dx,dy=[(v-u)/line.length for u,v in zip(a,c)]
    def project(p): return (p[0]-a[0])*dx+(p[1]-a[1])*dy
    def near(p): return abs((p[0]-a[0])*dy-(p[1]-a[1])*dx)<.001
    result=[]
    for name,cell in layout['cells'].items():
        for p,q in check.segments(cell['p']):
            if not (near(p) and near(q)): continue
            x,y=sorted((project(p),project(q)))
            x,y=max(0,x),min(line.length,y)
            if y-x>1e-6:
                edge=sh.LineString([p,q])
                def on_wall(t):return edge.interpolate(edge.project(line.interpolate(t))).coords[0]
                result.append((x,y,name,on_wall(x),on_wall(y)))
    return result

def openings(b,root):
    resolve_candidates(b,root)
    b.aperture_details={}
    b.origins={}
    b.stats['trimmed']=0
    for s in b.rows: fit(b,root,s)
    import cladding
    survey=cladding.expand(b,root)
    notices=defaultdict(list)
    misses=defaultdict(list)
    images={}
    import rescue
    import access
    scans={}
    placed={}
    for l in b.levels:
        k=l['id']
        layout=l['layout']
        if 'walls' not in layout:
            layout['walls']=walls(layout,b.pack.get('version') in (6,7))
            layout['projected']=projected(layout['walls'])
        cells=layout['cells']
        opens=l['opens']=[]
        ranking={}
        def note(path,msg,hard=False):
            (misses if hard else notices)[path,msg].append(k)
        l['curtains']=0
        def add(a,other,line,z,kind,ev):
            p,q=line.coords
            opens.append(dict(id=f'o{len(opens)+1}',kind=kind,space=a,other_space=other,
                                p1=list(p),p2=list(q),z=z,**ev))
        connected=set()
        outdoor=set()
        numbered=[v for v in b.levels if check.numbered(v['id'])]
        ground=min(numbered or b.levels,key=lambda v:v['z'])
        if l is ground:
            for side,edges in layout['walls'].items():
                for x,y,sid,a,c in edges:
                    if cells[sid]['base'] in layout['plan']['open']:
                        add(sid,None,sh.LineString([a,c]),[0,l['height']],'open',
                            evidence('inference: '+SIDES[side]+' open','按声明首层朝外开敞','中'))
                        opens[-1]['state']='open'
                        outdoor.add(sid)
                        connected.add(sid)
        for side,rows in b.rows.items():
            door_spans={}
            def priority(row):
                if row['kind']=='door': return 0
                if 'candidate' in row: return 3
                return 1 if row['aperture']=='louver' else 2
            for r in sorted(rows,key=priority):
                if k not in r['selected'] or r['kind']=='blank': continue
                kind=r['kind']
                height=l['height']
                key=k+' '+r['key']
                wall=r.get('wall')
                doors=door_spans.setdefault(wall,[])
                if kind=='door':
                    intervals=[r['door']]
                    z=[0,r.get('height',min(2.4,height))]
                elif kind=='curtain':
                    intervals=[(r.get('from',-1e5),r.get('to',1e5))]
                    z=list(r.get('glass_z',[0,height]))
                    if 'glass_z' not in r and any(t['id'] in r['selected'] and abs(t['z']-l['z']-height)<.002 and t['part']==l['part'] for t in b.levels):
                        z[1]-=r.get('spandrel',.6)
                else:
                    intervals=list(spans(r))
                    z=r['window']
                if b.pack.get('version') in (6,7) and not wall and not r.get('auto'):
                    clear=[(t.get('from',-1e8),t.get('to',1e8)) for t in rows
                           if t['kind']=='blank' and k in t['selected']]
                    if clear:
                        intervals=[seg for interval in intervals for seg in cladding.subtract(interval,clear)]
                        if not intervals:continue
                path='facades.'+r['key']
                try:
                    if wall:
                        if not r.get('exact'):wall=snap_wall(layout,wall)
                        if wall!=r['wall']: note(path+'.wall',f'已吸到最近外墙 {wall}')
                    edges=directed(layout,wall) if wall else row_edges(layout,side,intervals)
                except InputError as e:
                    if not r.get('auto'):rescue.skipped(b,l,r,str(e))
                    continue
                if wall:
                    length=math.dist(*wall)
                    if any(x<-1e-6 or y>length+1e-6 for x,y in intervals if kind!='curtain') or (
                        kind=='curtain' and not 0<=r.get('from',0)<r.get('to',length)<=length+1e-6):
                        note(path+'.wall',f'洞口超出墙段，按墙长 {length:.3f}m 收边')
                        if len(intervals)==1 and kind!='curtain':
                            x,y=intervals[0]
                            width=min(y-x,length)
                            start=max(0,min(length-width,x))
                            intervals=[(start,start+width)]
                if min(z[1],height)<=max(z[0],0):
                    rescue.skipped(b,l,r,'洞口上下沿完全出界或倒置，请移入层高范围')
                    continue
                if z[1]>height or z[0]<0:
                    b.stats['trimmed']+=1
                    z=[max(0,z[0]),min(height,z[1])]
                    note(path,'已按层高裁剪上下沿')
                special=r['aperture']=='louver'
                if not intervals: note(path,'放不下窗，请检查 from/to/width','candidate' not in r)
                for start,end in intervals:
                    pieces=[]
                    avoided=False
                    for x,y,sid,a,c in edges:
                        if sid in outdoor or (kind=='curtain' and role_name(cells[sid]['role'])=='shaft'): continue
                        intervals2=[(max(x,start),min(y,end),*z)]
                        if kind in ('window','curtain'):
                            for u,v,base,top,fill in doors:
                                if top<=z[0] or base>=z[1]: continue
                                if kind=='window' and any(min(j,v)>max(i,u) for i,j,_,_ in intervals2):
                                    avoided=True
                                    note(path,'窗排已避让门或百叶')
                                remain=[]
                                for i,j,bottom,upper in intervals2:
                                    if min(v,j)<=max(u,i) or min(top,upper)<=max(base,bottom):
                                        remain.append((i,j,bottom,upper))
                                        continue
                                    remain.extend([(i,min(j,u),bottom,upper),(max(i,v),j,bottom,upper)])
                                    if kind=='curtain' and fill:
                                        remain.extend([(max(i,u),min(j,v),bottom,base),(max(i,u),min(j,v),top,upper)])
                                intervals2=[p for p in remain if p[1]-p[0]>1e-6 and p[3]-p[2]>1e-6]
                        for i,j,bottom,upper in intervals2:
                            # 斜墙折返和隔墙交点会切出毫米级碎片，低于宿主建模精度。
                            if j-i<1e-6 or (r.get("auto") and j-i<.01): continue
                            def point(v):
                                return [round(m+(n-m)*(v-x)/(y-x),9) for m,n in zip(a,c)]
                            line=sh.LineString([point(i),point(j)])
                            face=check.wall_side(a,c,layout['plan']['out']) if wall else SIDES[side]
                            if wall or min(abs(m-n) for m,n in zip(a,c))>1e-6:
                                label='指定墙' if wall else '斜墙'
                                endpoints='→'.join(f'({u:g},{v:g})' for u,v in (a,c))
                                placed.setdefault(f"{r['key']} 落在{label} {endpoints}",[]).append(k)
                            ev=evidence(('mesh: ' if b.pack['bounds'] else 'inference: ')+face+' '+r['key'],
                                        '按立面标尺投到外墙并按宿主切分','中' if b.pack['bounds'] else '低')
                            aperture=r['aperture']
                            # 旧 SDK 只接受三种几何，百叶用不可判通行的洞口核宿主，发布前还原。
                            proxy={'curtain':'window','louver':'open'}.get(aperture,aperture)
                            add(sid,None,line,[bottom,upper],proxy,ev)
                            if proxy=='open': opens[-1]['state']='open'
                            oid=l['owners'][sid]+':door:'+opens[-1]['id']
                            b.origins[oid]=(r.get('band',k),r['key'],start,aperture)
                            ranking[opens[-1]['id']]=r
                            if special or r['purpose']:
                                oid=l['owners'][sid]+':door:'+opens[-1]['id']
                                b.aperture_details[oid]=dict(kind=aperture if special else proxy,purpose=r['purpose'])
                                opens[-1]['assumptions'].append(('百叶，' if special else '')+'用途 '+str(r['purpose']))
                            if kind=='door': connected.add(sid)
                            pieces.append((i,j))
                    total=sum(j-i for i,j in pieces)
                    if kind=='window' and not pieces:
                        if not avoided and not r.get('auto'):rescue.skipped(b,l,r,'未落在可用墙段',(start,end))
                    elif kind!='window' and not outdoor and not pieces and not r.get('auto'):
                        rescue.skipped(b,l,r,'未落在外墙，请改范围或方向',(start,end))
                    elif kind!='curtain' and total<end-start-1e-6:
                        if kind=='door' and total<(end-start)*.98-1e-6:
                            b.stats['trimmed']+=1
                        note(path,'已裁至可用墙段')
                    if kind=='curtain' and pieces: l['curtains']+=1
                    if len(pieces)>1:
                        b.stats['cuts'].append([key,kind,round(end-start,4),round(total,4),len(pieces)])
                if kind=='door': doors.extend((i,j,*z,r['aperture']=='open') for i,j in intervals)
        def external(required=None):
            def free(side,start,end):
                from cladding import subtract
                cuts=[(r.get('from',-1e8),r.get('to',1e8)) for r in b.rows.get(side,[])
                      if r['kind']=='blank' and k in r['selected']]
                return subtract((start,end),cuts) if cuts else [(start,end)]
            options=[(role_name(cells[s]['role']) in ('lobby','corridor'),not cells[s]['core'],
                      math.dist(a,c),s,a,c,side)
                     for side,edges in layout['walls'].items() for start,end,s,p,q in edges
                     for left,right in free(side,start,end)
                     for a,c in [[tuple(u+(v-u)*(x-start)/(end-start) for u,v in zip(p,q)) for x in (left,right)]]
                     if (s==required if required else role_name(cells[s]['role'])!='shaft')]
            if not options: return False
            _,_,length,s,a,c,side=max(options)
            wall=sh.LineString([a,c])
            width=min(1,length*.9)
            line=sh.LineString([[round(v,9) for v in wall.interpolate((length+sign*width)/2).coords[0]]
                                for sign in (-1,1)])
            add(s,None,line,[0,min(l['height'],2.1)],'door',
                evidence('inference: '+SIDES[side]+' door','未标入口，暂取可用外墙中点','低'))
            connected.add(s)
            note('facades.'+side,f'{s} 无可用入口，已在外墙补门，请核门位')
            return True
        missing_entry=l is ground and not connected
        placements=set()
        def door(s,t,wall,pt=None,width=1,arc=False):
            if width<=0:raise InputError('门宽须大于零')
            size=min(width,wall.length*.9)
            pos=wall.project(pt) if pt is not None else wall.length/2
            pos=max(size/2,min(wall.length-size/2,pos))
            line=sh.LineString([wall.interpolate(pos-size/2),wall.interpolate(pos+size/2)])
            signature=(frozenset((s,t)),tuple(sorted(tuple(round(v,6) for v in p) for p in line.coords)))
            if signature in placements:
                note(f"plans.{l['template']}.doors",f'{s} 与 {t} 门位重复，已合并')
                return
            placements.add(signature)
            image=layout['plan']['raw'].get('image')
            ev=evidence('drawing: '+image if pt is not None and image else 'inference: '+s+' / '+t,
                        '平面门弧和门扇' if arc else '按声明坐标投影' if pt is not None else '取相邻可通行空间最长共墙中点','中' if pt is not None else '低')
            add(s,t,line,[0,min(l['height'],2.1)],'door',ev)
            connected.update([s,t])
            b.stats['doors'].append([k,s,t,list(line.centroid.coords[0])])
        virtual=dashed(layout,note,l['template'])
        for (s,t),segments in virtual.items():
            for line in segments:
                add(s,t,line,[0,l['height']],'open',evidence('inference: dashed','按声明设虚边界','中'))
                opens[-1]['state']='open'
            connected.update((s,t))
        def named(u,name): return name in (u['base'],u.get('local'))
        for idx,raw in enumerate(layout['plan']['raw'].get('doors',[])):
            path=f"plans.{l['template']}.doors[{idx}]"
            try:
                s,t,xy,*width=raw
                if s in layout['removed'] or t in layout['removed']:
                    note(path,'所连房间无剩余面积，已去掉这扇门')
                    continue
                pt=sh.Point(list(map(num,xy)))
                if layout['plan'].get('transform') is not None:
                    import paper
                    pt=paper.geometry(layout['plan']['transform'],pt)
                options=[(seg.distance(pt),i,j,seg) for i,u in cells.items() if named(u,s)
                         for j,v in cells.items() if named(v,t) for seg in parts(u['p'].intersection(v['p']))]
                if not options:
                    shapes=[]
                    for name in (s,t):
                        group=[v['p'] for v in cells.values() if v['base']==name]
                        if not group: raise InputError(f'{name} 不在本层，请核房名和 core.levels')
                        shapes.append(sh.union_all(group))
                    gap=shapes[0].distance(shapes[1])
                    raise InputError(f'两房无共墙，最近相距 {gap:.3f}m，请核吸附后的边界和核心筒位置')
                dist,i,j,seg=min(options,key=lambda x:x[0])
                if (i,j) in virtual or (j,i) in virtual:
                    note(path,'共墙为虚边界，已去掉示意门')
                    continue
                if dist>.45:
                    note(path,f'门位偏离共墙 {dist:.2f}m，已投到最近共墙，请核门位')
                door(i,j,seg,pt,num(width[0]) if width else 1)
            except Exception as e: note(path,syntax.readable(e,'请写相邻房名和共墙坐标'),True)
        if missing_entry and not external(): note('facades','找不到首层可用外墙，请指定入口房间和 door',True)
        access.unit_doors(layout,opens,door,root,scans)
        # Shared layouts have identical adjacency. Connectivity still depends on this floor's doors.
        neighbours=layout.setdefault('neighbours',{})
        for s,u in sorted(cells.items(),key=lambda x:x[1]['rest']):
            if s in connected or role_name(u['role'])=='shaft': continue
            if s not in neighbours:
                def candidates():
                    for t,v in cells.items():
                        if t==s: continue
                        role=role_name(v['role'])
                        if role=='shaft':continue
                        hall=role in ('corridor','lobby')
                        for seg in parts(u['p'].intersection(v['p'])):
                            if seg.length<.012: continue
                            score=(seg.length>=.55,hall,not v['core'],role=='stairwell',
                                   0 if hall else v['p'].area,seg.length)
                            yield score,t,seg
                neighbours[s]=max(candidates(),key=lambda v:v[0],default=None)
            if neighbours[s]:
                score,t,wall=neighbours[s]
                if not score[1]:
                    note(f"plans.{l['template']}.doors",f'{s} 不临走道，已向 {t} 补门，请核通行')
                door(s,t,wall)
            elif l['z']>=b.data.get('about',{}).get('zero',b.data.get('delivery',{}).get('zero_level',0)) and external(s):
                continue
            else:
                note(f"plans.{l['template']}.doors",f'{s} 没有可通行共墙，请核外框、井道或补入口',True)
        if l is ground:access.connect(b,l,door,note)
        resolve_overlap(b,l,ranking,images,root,note)
        rescue.fit(b,l)
    if survey:cladding.audit(b,survey)
    for (path,msg),floors in notices.items(): b.review.append(f'{path}：{check.ranges(floors)} {msg}')
    for (path,msg),floors in misses.items(): b.errors.append(f'{path} {check.ranges(floors)} {msg}')

    for msg,levels in placed.items(): b.review.append('facades.'+msg.split(' ',1)[0]+'：'+check.ranges(levels)+' '+msg.split(' ',1)[1])


def dashed(layout,note,template):
    """虚边界只留在单元之间。单元和公共走道之间要留能装门的墙。"""
    import access
    fresh='dashed' not in layout
    pairs=declared_dashed(layout,note,template)
    if not fresh:return pairs
    cells=layout['cells']
    for a,b in list(pairs):
        for room,hall in ((a,b),(b,a)):
            if role_name(cells[hall]['role']) not in access.HALL:continue
            role=cells[room]['role']
            if role.split('.')[0] not in access.UNIT and role_name(role) not in access.OLD:continue
            edge=cells[room]['p'].intersection(cells[hall]['p'])
            if any(w.length>=.9-1e-7 for w in parts(sh.line_merge(edge).simplify(.0001))):
                del pairs[a,b]
                break
    return pairs

def declared_dashed(layout,note,template):
    if 'dashed' in layout: return layout['dashed']
    cells=layout['cells']
    pairs=layout['dashed']={}
    entries=layout['plan']['raw'].get('dashed',[])
    if isinstance(entries,str):entries=[entries]
    if len(entries)==2 and all(isinstance(v,str) and v in cells for v in entries):entries=[entries]
    def coords(row):
        return isinstance(row,list) and len(row)==4 and all(type(v) in (int,float) for v in row)
    if coords(entries):entries=[entries]
    for idx,entry in enumerate(entries):
        path=f'plans.{template}.dashed[{idx}]'
        if coords(entry):
            # 米格上画出的虚线只作用于同向、重合的共墙。吸附后沿实际墙边裁取。
            import paper
            line=sh.LineString([entry[:2],entry[2:]])
            transform=layout['plan'].get('transform')
            if transform is not None:line=paper.geometry(transform,line)
            if not line.length:
                note(path,'虚线长度为零，已跳过')
                continue
            found=False
            zone=line.buffer(.35,cap_style=2)
            keys=list(cells)
            for i,s in enumerate(keys):
                if not zone.intersects(cells[s]['p']):continue
                for t in keys[i+1:]:
                    wall=cells[s]['p'].intersection(cells[t]['p'])
                    for seg in parts(wall.intersection(zone)):
                        a,b=map(line.project,(sh.Point(seg.coords[0]),sh.Point(seg.coords[-1])))
                        if abs(b-a)<.98*seg.length:continue
                        key=(t,s) if (t,s) in pairs else (s,t)
                        prev=pairs.setdefault(key,[])
                        if not any(other.covers(seg) for other in prev):prev.append(seg)
                        found=True
            if not found:note(path,'虚线附近没有同向共墙，已跳过，请核米格')
            continue
        if isinstance(entry,str): entry=[entry]
        if not isinstance(entry,list) or len(entry) not in (1,2) or not all(isinstance(v,str) and v for v in entry):
            note(path,'虚边界缺房名，请写一组房名前缀或两个房名',True)
            continue
        def matches(u,n):
            label=u.get('local',u['base'])
            return label==n or (len(entry)==1 and label.startswith(n))
        if any(not any(matches(u,n) for u in cells.values()) for n in entry):continue
        found=False
        for s,u in cells.items():
            if not matches(u,entry[0]): continue
            for t,v in cells.items():
                if t==s or not matches(v,entry[-1]): continue
                segments=list(parts(u['p'].intersection(v['p'])))
                if segments:
                    found=True
                    if (t,s) not in pairs: pairs[s,t]=segments
        if not found: note(path,'没有共墙，已跳过，请核房名')
    # 只取图中虚线覆盖的实际共边，手画房间切掉的部分不再连通。
    for left,right,line in layout['plan'].get('virtual',[]):
        for s,u in cells.items():
            if u['base']!=left:continue
            for t,v in cells.items():
                if v['base']!=right or (t,s) in pairs or (s,t) in pairs:continue
                edges=[seg for seg in parts(u['p'].intersection(v['p']))
                       if line.buffer(.35,cap_style=3).covers(seg.centroid)]
                if edges:pairs[s,t]=edges
    return pairs


def resolve_overlap(b,l,ranking,images,root,note):
    """按实际宿主、共线方向和层内高度消重，保留原洞口顺序和来源。"""
    from hints import edge_fit
    by_wall=defaultdict(list)
    opens=l['opens']
    for o in opens:
        if o['other_space'] is not None: continue
        a,c=o['p1'],o['p2']
        length=math.dist(a,c)
        if length<1e-7: continue
        dx,dy=[(v-u)/length for u,v in zip(a,c)]
        if dx<-.000001 or abs(dx)<=.000001 and dy<0: dx,dy=-dx,-dy
        key=(o['space'],round(dx,5),round(dy,5),round(dx*a[1]-dy*a[0],5),abs(dy)>abs(dx))
        # 统一沿长轴量；裁口直接共享端点，不再从两条近似单位向量反算。
        axis=int(abs(dy)>abs(dx))
        x,y=sorted((a[axis],c[axis]))
        by_wall[key].append((x,y,o,ranking.get(o['id'],{})))
    trimmed={}
    for key,group in by_wall.items():
        if len(group)<2: continue
        axis=int(key[-1])
        points={p[axis]:p for _,_,o,_ in group for p in (o['p1'],o['p2'])}
        def rank(item):
            _,_,o,r=item
            if r.get('auto'):return 5,-r.get('confidence',0),0
            if 'candidate' in r:
                side=r['side']
                contrast=edge_fit(root,b.pack['bounds'],side,SIDES[side],o,l['z'],images)
                return 4,-contrast,-r.get('confidence',0)
            return (0 if r.get('kind','door')=='door' else 1 if r['kind']=='curtain'
                    else 2 if r['aperture']=='louver' else 3),0,0
        def overlap(a,c): return min(a[1],c[1])-max(a[0],c[0])
        def touches(a,c): return overlap(a,c)>1e-6 and overlap(a[2]['z'],c[2]['z'])>1e-6
        group.sort(key=lambda x:x[0])
        conflicts=set()
        for i,a in enumerate(group):
            for c in group[i+1:]:
                if c[0]>=a[1]-1e-6: break
                if touches(a,c): conflicts.update((a[2]['id'],c[2]['id']))
        accepted=[]
        for item in sorted((a for a in group if a[2]['id'] in conflicts),key=rank):
            x,y,o,r=item
            spans=[(x,y,*o['z'])]
            for other in accepted:
                if not touches(item,other): continue
                u,v,prior,winner=other
                if not any(overlap(s,other)>1e-6 and overlap(s[2:],prior['z'])>1e-6 for s in spans): continue
                reason=('门' if winner.get('kind','door')=='door' else '幕墙' if winner['kind']=='curtain'
                        else '更贴合贴图的候选' if 'candidate' in winner else '手写排')
                note('facades.'+r.get('key','door'),f"与 {winner.get('key','补门')} 重叠，已优先保留{reason}")
                windows=winner.get('kind')==r.get('kind')=='window'
                vertical=overlap(o['z'],prior['z'])
                if windows and overlap(item,other)>.5*(y-x) and vertical>.5*(o['z'][1]-o['z'][0]):
                    spans=[]
                    break
                keep=[]
                for a,c,lo,hi in spans:
                    if overlap((a,c),other)<=1e-6 or overlap((lo,hi),prior['z'])<=1e-6:
                        keep.append((a,c,lo,hi))
                        continue
                    keep.extend(((a,min(c,u),lo,hi),(max(a,v),c,lo,hi)))
                    if windows and vertical<=.5*(hi-lo):
                        left,right=max(a,u),min(c,v)
                        keep.extend(((left,right,lo,prior['z'][0]),(left,right,prior['z'][1],hi)))
                spans=[s for s in keep if s[1]-s[0]>=.01 and s[3]-s[2]>=.01]
            if spans==[(x,y,*o['z'])]:
                accepted.append(item)
                continue
            pieces=[]
            for p,q,lo,hi in spans:
                piece=dict(o,p1=points[p],p2=points[q],z=[lo,hi])
                pieces.append(piece)
                accepted.append((p,q,piece,r))
            trimmed[o['id']]=pieces
    if not trimmed: return
    result=[]
    next_id=len(opens)
    for o in opens:
        oid=o['id']
        if oid not in trimmed:
            result.append(o)
            continue
        prefix=l['owners'][o['space']]+':door:'
        info=b.aperture_details.pop(prefix+oid,None)
        origin=b.origins.pop(prefix+oid,None)
        for i,piece in enumerate(trimmed[oid]):
            if i:
                next_id+=1
                piece['id']='o'+str(next_id)
            if info: b.aperture_details[prefix+piece['id']]=info
            if origin: b.origins[prefix+piece['id']]=origin
            result.append(piece)
    opens[:]=result
    b.stats['trimmed']+=len(trimmed)
