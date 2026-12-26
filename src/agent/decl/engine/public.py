"""用图上连通的空地修补分块边界，手写坐标不参加让地。"""
import numpy as np
from scipy import ndimage as nd
import shapely as sh
from shapely.ops import polygonize
from PIL import Image
import paper
import plan_doors


def symbols(d,transform):
    for item in d.get('doors',[]):
        v=transform[:2,item['axis']]
        yield dict(item,pt=sh.Point(paper.project(transform,[item['center']])[0]),
                   axis=int(np.argmax(abs(v))),width=item['width']*np.linalg.norm(v))


class Field:
    def __init__(self,data,doors,transform):
        gray,ppm,x,Y=data
        self.doors=doors
        self.gray=gray
        self.matrix=np.array([[ppm,0,-x*ppm],[0,-ppm,Y*ppm],[0,0,1]])@np.linalg.inv(transform)
        ink=gray<205
        # 先封住已认出的门洞。沿墙向接虚线，避免把相对两墙横向粘在一起。
        for d in doors:
            offset=np.eye(2)[d['axis']]*(d['width']/2+.14)
            p=np.array(d['pt'].coords[0])
            a,b=self.indices([p-offset,p+offset])
            lo,hi=np.minimum(a,b),np.maximum(a,b)
            ink[lo[1]:hi[1]+1,lo[0]:hi[0]+1]=True
        size=2*round(.2*ppm)+1
        walls=nd.maximum_filter(ink,3)
        for axis in (0,1):
            walls|=nd.minimum_filter1d(nd.maximum_filter1d(walls,size,axis),size,axis)
        self.labels=nd.label(~walls)[0]
        self.ink=ink

    def indices(self,xy):
        a=np.asarray(xy)@self.matrix[:2,:2].T+self.matrix[:2,2]
        return np.maximum(a.astype(int),0).clip(max=np.array(self.gray.shape[::-1])-1)

    def values(self,xy,source):
        pos=self.indices(xy)
        return source[pos[...,1],pos[...,0]]

    def clear(self,wall):
        a,b=np.asarray(wall.coords)
        along=(b-a)/wall.length
        normal=np.array([-along[1],along[0]])
        pts=a+np.linspace(.16,wall.length-.16,max(6,round(wall.length/.06)))[:,None]*along
        samples=pts[:,None]+np.linspace(-.12,.12,5)[:,None]*normal
        ink=self.values(samples,self.ink)
        if any(wall.distance(d['pt'])<.32 and abs(along[d['axis']])>.95 for d in self.doors):return False
        return ink.mean(0).max()<.45 and ink.any(1).mean()<.63

    def extensions(self,hall,wall):
        # 只放出与走廊属于同一空白连通域的一整条矩形。边界吸到门洞或墙笔画。
        a,b=np.array(wall.coords)
        if wall.length<.78 or min(abs(b-a))>.001:return
        axis=int(np.argmax(abs(b-a)))
        normal=np.eye(2)[1-axis]
        if hall.contains(sh.Point((a+b)/2+.18*normal)):normal=-normal
        pts=np.linspace(a,b,max(9,round(wall.length/.08)))
        dist=np.arange(-.36,4.5,.055)
        labels=self.values(pts[:,None]+dist[:,None]*normal,self.labels)
        run=np.argmax(np.c_[labels!=labels[:,[0]],np.ones(len(pts),bool)],axis=1)
        depth=dist[np.minimum(run,len(dist)-1)]+.09
        for left,right in np.flatnonzero(np.diff(np.r_[False,depth>.58,False])).reshape(-1,2):
            if (right-left)*wall.length/len(pts)<.64:continue
            span=np.median(depth[left:right])
            if span>=4.4 or np.mean(abs(depth[left:right]-span)<.21)<.55:continue
            start=a if np.linalg.norm(pts[left]-a)<.55 else pts[left]
            end=b if np.linalg.norm(pts[right-1]-b)<.55 else pts[right-1]
            if np.linalg.norm(end-start)<.78:continue
            far=sh.LineString([start+normal*span,end+normal*span])
            hits=[d for d in self.doors if d['axis']==axis and far.distance(d['pt'])<.25]
            if hits:span=(np.array(hits[0]['pt'].coords[0])-a)@normal
            if not hits and (span>2.6 or self.clear(far)):continue
            rect=sh.box(*np.minimum(start,end+span*normal),*np.maximum(start,end+span*normal))
            if rect.area<.45 or rect.area>hall.area*.45:continue
            # 墙柱在矩形内部、端点跨进相邻单元，均放弃。
            x,y,X,Y=rect.bounds
            grid=np.stack(np.meshgrid(np.arange(x+.16,X-.15,.07),np.arange(y+.16,Y-.15,.07)),axis=-1)
            if self.values(grid,self.ink).mean()>.09:continue
            if hits:
                # 转角另一门常落在相邻分户线，延伸到实有单元边为止。
                lo,hi=np.array(rect.bounds).reshape(2,2)
                for d in self.doors:
                    if d['axis']==axis or rect.distance(d['pt'])>.32:continue
                    v=d['pt'].coords[0][axis]
                    if abs(v-lo[axis])<.34:lo[axis]=v-.25
                    if abs(v-hi[axis])<.34:hi[axis]=v+.25
                rect=sh.box(*lo,*hi)
            yield rect


def edges(p):
    from facade import parts
    return parts(sh.line_merge(p).simplify(.001))


def preview(image,d):
    data=plan_doors.survey(image,d)
    if not data:return
    field=Field(data,list(symbols(d,np.eye(3))),np.eye(3))
    sheet=paper.matrix(paper.frame(d))
    halls=[paper.geometry(sheet,sh.Polygon(b['outer'],b.get('holes',[])))
           for b in d.get('blocks',[]) if b.get('suggestion','').startswith('circulation.')]
    d['public']=[list(r.exterior.coords) for r in bridges(halls,field)]
    for p in halls:
        for wall in edges(p.boundary):
            for rect in field.extensions(p,wall):
                if any(q.intersection(rect).area>.7*rect.area for q in halls):continue
                d['public'].append(list(rect.exterior.coords))



def corridor(c):
    from declare import role_name
    return role_name(c['role'])=='corridor'


def hall(c):
    from declare import role_name
    return role_name(c['role']) in ('corridor','lobby')


def transfer(cells,s,t,rect,least=.35):
    """让地必须局部、保面积、两边都不碎裂。"""
    p,q=cells[s]['p'],cells[t]['p']
    piece=rect.intersection(q)
    if piece.area<least or piece.area>.15*q.area or piece.area>.45*p.area:return False
    a,b=p.union(piece),q.difference(piece)
    if b.geom_type=='MultiPolygon':
        *crumbs,main=sorted(b.geoms,key=lambda r:r.area)
        if sum(r.area for r in crumbs)<.2:a,b=sh.union_all([a,*crumbs]),main
    if any(r.geom_type!='Polygon' or not r.is_valid for r in (a,b)):return False
    if len(b.interiors)>len(q.interiors) or abs(a.area+b.area-p.area-q.area)>1e-6:return False
    cells[s]['p'],cells[t]['p']=a.simplify(0),b.simplify(0)
    return True


def separate(cells,s,field):
    """在余区中以真实门洞横切窄过道。环形余区须同时切两端。"""
    p=cells[s]['p']
    cuts=[]
    for item in field.doors:
        pt=item['pt']
        if not p.contains(pt):continue
        a=np.array(pt.coords[0])
        u=np.eye(2)[item['axis']]
        if any(abs(np.subtract(*w.coords)@u)>.95*w.length and w.distance(pt)<.25 and w.length>.65
               for w in edges(p.boundary)):continue
        for shift in (0,-.12,.12,-.22,.22):
            center=a+shift*u[::-1]
            line=sh.LineString([center-3*u,center+3*u])
            # 两扇并排的门都在同一横墙上，先按整段收口。
            twin=any(d is not item and d['axis']==item['axis'] and line.distance(d['pt'])<.2
                     and p.contains(d['pt']) and pt.distance(d['pt'])<2 for d in field.doors)
            matches=[w for w in edges(p.intersection(line)) if w.distance(pt)<.26
                     and .76<w.length<(4 if twin else item['width']*3.1) and w.centroid.distance(pt)<(1.3 if twin else .7)
                     and p.boundary.buffer(.001).covers(w.boundary)]
            if matches:
                if not any(w.dwithin(matches[0],.24) for w in cuts):cuts.append(matches[0])
                break
    if not cuts:return
    # 门洞在横墙与凹角之间时，顺笔画补上纵向隔墙。
    corners=sh.get_coordinates(p)
    for d in field.doors:
        a=np.array(d['pt'].coords[0])
        axis=d['axis']
        if not p.contains(d['pt']):continue
        for w in list(cuts):
            if w.distance(d['pt'])>d['width']*.8:continue
            start=np.array(w.interpolate(w.project(d['pt'])).coords[0])
            if abs(start[1-axis]-a[1-axis])>.01:continue
            for end in sorted(corners,key=lambda v:np.linalg.norm(v-start)):
                if abs(end[1-axis]-start[1-axis])>.2:continue
                start[1-axis]=end[1-axis]
                line=sh.LineString([start,end])
                if not .95<line.length<3.6 or line.distance(d['pt'])>.25:continue
                if not w.covers(sh.Point(start)) or not p.covers(line) or line.intersection(p.boundary).length>.2:continue
                pts=np.linspace(start,end,30)
                if (field.values(pts,field.gray)<170).mean()>.28:
                    cuts.append(line)
                    break
            break
    pieces=sorted((r for r in polygonize(sh.union_all([p.boundary,*cuts]))
                   if p.contains(r.representative_point())),key=lambda q:-q.area)
    if len(pieces)<2 or abs(sum(r.area for r in pieces)-p.area)>1e-6:return
    for r in pieces[1:].copy():
        if r.area>=.95 and not r.buffer(-.36).is_empty:continue
        merged=pieces[0].union(r)
        if merged.geom_type!='Polygon':return
        pieces[0]=merged
        pieces.remove(r)
    cells[s]['p']=pieces[0]
    for j,r in enumerate(pieces[1:],2):
        name=f'{s}_{j}'
        while name in cells:name+='_'
        cells[name]=dict(cells[s],p=r)


def refine(plan,cells,field):
    import access
    auto=set(plan.get('block_names',{}).values()) | set(plan.get('draft_names',()))
    def flexible(c):
        return not c['core'] and (c['rest'] or c['base'] in auto)
    public=[s for s,c in cells.items() if flexible(c) and hall(c)]
    units=[s for s,c in cells.items() if c['base'] in auto and access.unit(c)]
    drawn=[s for s,c in cells.items() if not c['core'] and corridor(c) and s not in public]
    for s in public+drawn:
        original=cells[s]['p']
        for t in units:
            q=cells[t]['p']
            if not original.intersects(q):continue
            for wall in edges(original.intersection(q)):
                for rect in field.extensions(original,wall):
                    if cells[s]['p'].area+rect.area>1.65*original.area:continue
                    transfer(cells,s,t,rect)
    # 细长凸刺挡住两段公共区时，只收回两侧都贴着走道的部分。
    for t in units:
        p=cells[t]['p']
        body=p.buffer(-.21,join_style=2).buffer(.21,join_style=2)
        for strip in sh.get_parts(p.difference(body)):
            if strip.area<.08 or strip.area>p.area*.04:continue
            sides=[s for s in public if cells[s]['p'].intersection(strip).length>.7]
            x,y,X,Y=strip.bounds
            around=len(sides)==1 and cells[sides[0]]['p'].intersection(strip).length>1.6*max(X-x,Y-y)
            if (len(sides)==2 or around) and all(any(field.clear(w) for w in edges(cells[s]['p'].intersection(strip))
                                         if w.length>.7) for s in sides):
                transfer(cells,sides[0],t,strip)
    # 梯厅块有时连着梯井尽头的一截横廊。只归还与两侧廊段齐平的部分。
    runs=[s for s in public if corridor(cells[s])]
    for s in public:
        if cells[s]['role']!='circulation.lift_lobby':continue
        p=cells[s]['p']
        flanks=[(t,w) for t in runs for w in edges(p.intersection(cells[t]['p']))
                if w.length>.9 and field.clear(w)]
        for i,(t,w) in enumerate(flanks):
            for u,v in flanks[i+1:]:
                if u==t or w.distance(v)<.8:continue
                rect=sh.union_all([w,v]).envelope
                if rect.area<1 or not p.buffer(.02).covers(rect):continue
                if rect.area>.5*p.area:continue
                new=p.difference(rect)
                more=cells[t]['p'].union(p.intersection(rect))
                if new.geom_type==more.geom_type=='Polygon' and new.is_valid and more.is_valid:
                    cells[t]['p']=more
                    cells[s]['p']=p=new
    for s in runs:
        if cells[s]['rest']:
            recesses(cells,s,field)
            separate(cells,s,field)
    runs=[s for s,c in cells.items() if flexible(c) and corridor(c)]
    for i,s in enumerate(runs):
        if s not in cells:continue
        # 每次合并后重找邻居，避免块号顺序把同一走廊分开。
        while True:
            p=cells[s]['p']
            for t in runs[i+1:]:
                if t not in cells:continue
                q=cells[t]['p']
                if not p.intersects(q):continue
                walls=list(edges(p.intersection(q)))
                if not any(w.length>=.78 and field.clear(w) for w in walls):continue
                if any(w.length>.6 and not field.clear(w) for w in walls):continue
                merged=p.union(q)
                if merged.geom_type!='Polygon' or not merged.is_valid:continue
                cells[s]['p']=merged.simplify(0)
                del cells[t]
                break
            else:break


def strips(cells):
    """走廊与一间房之间隔着第三间房的窄条，门开不到走廊。窄条归走廊。"""
    import access
    halls=[s for s,c in cells.items() if hall(c) and not c['core']]
    def tails(t):
        p=cells[t]['p']
        for strip in sh.get_parts(p.difference(p.buffer(-.21,join_style=2).buffer(.21,join_style=2))):
            for s in halls:
                if s!=t and not strip.is_empty and cells[s]['p'].intersects(strip):
                    for w in edges(cells[s]['p'].intersection(strip)):
                        if w.length>=.6:yield s,w.buffer(.45,cap_style=2).intersection(strip)
    for t in halls:
        while any(transfer(cells,s,t,piece,.02) for s,piece in tails(t)):pass
    for t in [s for s,c in cells.items() if access.unit(c)]:
        p=cells[t]['p']
        body=p.buffer(-.21,join_style=2).buffer(.21,join_style=2)
        for strip in sh.get_parts(p.difference(body)):
            x,y,X,Y=strip.bounds
            run=max(X-x,Y-y)
            if strip.is_empty or run<.8:continue
            s=max(halls,key=lambda k:cells[k]['p'].intersection(strip).length,default=None)
            if s is None or cells[s]['p'].intersection(strip).length<.6*run:continue
            if any(k not in (s,t) and c['p'].intersection(strip).length>=.6 for k,c in cells.items()):
                transfer(cells,s,t,strip,.05)


def recover(plan,cells,drawings):
    """旧稿未引用图时，仅在多数分户轮廓和方向唯一匹配时借图定位门。"""
    import access
    if len(drawings)!=1 or plan['raw'].get('image'):return
    units=[c['p'] for c in cells.values() if access.unit(c)]
    d=drawings[0]
    blocks=[sh.Polygon(b['outer']) for b in d.get('blocks',[]) if b.get('suggestion')=='unit']
    if len(units)<6 or len(units)!=len(blocks):return
    scores=[]
    for c in d['candidates']:
        if c.get('fit',0)<.85 or c.get('mirror'):continue
        shapes=[paper.geometry(paper.matrix(c),p) for p in blocks]
        score=np.mean([max((p.intersection(q).area/p.union(q).area for q in shapes if p.intersects(q)),default=0) for p in units])
        scores.append((score,c))
    scores.sort(key=lambda r:-r[0])
    if not scores or scores[0][0]<.9 or len(scores)>1 and scores[0][0]-scores[1][0]<.025:return
    c=dict(scores[0][1],file=d['file'])
    paper.bind(d,c)
    return c


def margins(b):
    """没图的层，跨层大堂放进来以后再收一次余区的窄片：先归正后方的房间，剩下的死胡同并给贴得最多的邻间。"""
    import records,rescue
    seen=set()
    for l in b.levels:
        layout=l['layout']
        plan=layout['plan']
        if id(layout) in seen:continue
        seen.add(id(layout))
        if plan.get('c') or b.settled:continue
        cells={s:dict(v) for s,v in layout['cells'].items()}
        changed=False
        for t in [s for s,c in cells.items() if c.get('rest') and not c['core'] and not hall(c)]:
            def thin():
                q=cells[t]['p']
                return [r for r in sh.get_parts(q.difference(q.buffer(-.6,join_style=2).buffer(.6,join_style=2))) if r.area>.05]
            for piece in thin():
                for s,rect in records.fronts({k:v for k,v in cells.items() if k!=t},piece,plan['out'],True):
                    changed|=carve(cells,s,t,rect)
            if not changed:continue
            guard=records.guarded(b,l['template'],plan,cells[t]['base'],plan['out'])
            for piece in thin():
                if any(piece.intersects(g) for g in guard):continue
                s=max((k for k,c in cells.items() if k!=t and not c['core'] and not access_upper(c)),
                      key=lambda k:cells[k]['p'].intersection(piece).length,default=None)
                if s and cells[s]['p'].intersection(piece).length>.6:transfer(cells,s,t,piece,.05)
        if not changed:continue
        fixed={tuple(pt) for c in layout['cells'].values() for pt in sh.get_coordinates(c['p'])}
        rescue.short_edges(cells,fixed.__contains__)
        if any(not v['p'].is_valid or v['p'].is_empty for v in cells.values()):continue
        if abs(sum(v['p'].area for v in cells.values())-sum(v['p'].area for v in layout['cells'].values()))>.05:continue
        layout.update(b.layout_cells(l['template'],plan,cells,layout['removed']))


def carve(cells,s,t,rect):
    """让出一块。余区因此断开的零头，也一并归贴得最多的邻间。"""
    q=cells[t]['p']
    rect=rect.intersection(q)
    left=sorted((r for r in sh.get_parts(q.difference(rect)) if r.area>1e-6),key=lambda r:-r.area)
    if not left or rect.area+sum(r.area for r in left[1:])>.15*q.area:return False
    new={k:c['p'] for k,c in cells.items()}
    new[s],new[t]=new[s].union(rect),left[0]
    for r in left[1:]:
        k=max((k for k,c in cells.items() if k!=t and not c['role'].startswith(('shaft.','stair.'))),
              key=lambda k:new[k].intersection(r).length)
        new[k]=new[k].union(r)
    if any(p.geom_type!='Polygon' or not p.is_valid for p in new.values()):return False
    if abs(sum(p.area for p in new.values())-sum(c['p'].area for c in cells.values()))>1e-5:return False
    for k,p in new.items():
        if not p.equals(cells[k]['p']):cells[k]['p']=p.simplify(0)
    return True


def access_upper(c):
    return c.get('over') or c.get('above')


def apply(b,root):
    if not b.pack.get('drawings'):return
    drawings=b.pack['drawings']
    seen=set()
    fields={}
    for l in b.levels:
        layout=l['layout']
        plan=layout['plan']
        if id(layout) in seen:continue
        seen.add(id(layout))
        c=plan.get('c') or recover(plan,layout['cells'],drawings)
        if not c or 'to_world' not in c:continue
        d=next((r for r in drawings if r['file']==c['file']),None)
        if not d or not (root/d['file']).is_file():continue
        transform=np.asarray(c['to_world'])
        key=d['file'],tuple(transform.flat)
        if d.get('doors')==[] and len(layout['cells'])>10 and not plan['raw'].get('doors'):continue
        if key not in fields:
            with Image.open(root/d['file']) as image:
                data=plan_doors.raster(image,d) if 'doors' in d else plan_doors.survey(image,d)
            if data is None:continue
            fields[key]=Field(data,list(symbols(d,transform)),transform)
        field=layout['field']=fields[key]
        if not plan.get('c'):
            b.review.append(l['template']+' 分户轮廓吻合，借 '+d['id']+' 定位门，请核')
        cells={s:dict(v) for s,v in layout['cells'].items()}
        # 大平面少量符号不足以约束分户缝，保留旧切分，仍可校正手写门。
        need=sum(not hall(v) and not v['role'].startswith('shaft.') for v in cells.values())
        if need>=5 and len(field.doors)<.45*need:
            if not plan['raw'].get('doors') and not plan['raw'].get('drop') and not field.doors:
                del layout['field']
            continue
        if b.settled:continue
        try:
            refine(plan,cells,field)
            strips(cells)
        except sh.errors.GEOSException:continue
        import rescue
        fixed={tuple(pt) for c in layout['cells'].values() for pt in sh.get_coordinates(c['p'])}
        rescue.short_edges(cells,fixed.__contains__)
        if any(not v['p'].is_valid or v['p'].is_empty for v in cells.values()):continue
        if abs(sum(v['p'].area for v in cells.values())-
               sum(v['p'].area for v in layout['cells'].values()))>.05:continue
        layout.update(b.layout_cells(l['template'],plan,cells,layout['removed']))



def recesses(cells,s,field):
    """两面井梯之间若有一面封死、一面留门的凹室，将它和过道分开。"""
    p=cells[s]['p']
    cores=[v['p'] for v in cells.values() if v['core'] and v['p'].touches(p)]
    for i,a in enumerate(cores):
        for b in cores[i+1:]:
            if not .8<a.distance(b)<2.2:continue
            lo=np.maximum(a.bounds[:2],b.bounds[:2])
            hi=np.minimum(a.bounds[2:],b.bounds[2:])
            axis=int(np.argmax(hi-lo))
            if (hi-lo)[axis]<1.6:continue
            rect=sh.box(*np.minimum(lo,hi),*np.maximum(lo,hi))
            if not p.covers(rect):continue
            profiles=[]
            for edge in (lo,hi):
                pts=np.linspace(lo,hi,35)
                pts[:,axis]=edge[axis]
                gray=field.values(pts[:,None]+np.linspace(-.16,.16,7)[:,None]*np.eye(2)[axis],field.gray)
                profiles.append((gray<145).any(1))
            back,front=sorted(profiles,key=np.mean,reverse=True)
            if back.mean()<.9 or front[9:-9].mean()>.35 or not front[:9].any() or not front[-9:].any():continue
            q=p.difference(rect)
            if q.geom_type!='Polygon' or not q.is_valid or q.area<rect.area:continue
            name=s+'_recess'
            while name in cells:name+='_'
            cells[name]=dict(cells[s],role='unknown.general',p=rect,guess=True)
            cells[s]['p']=p=q



def bridges(halls,field):
    """两段同向走道被错分的小块截断。允许跨过走道文字，不跨横墙。"""
    for i,p in enumerate(halls):
        for q in halls[i+1:]:
            if not .45<p.distance(q)<3.8:continue
            for w in edges(p.boundary):
                if w.length<.9:continue
                a,b=np.array(w.coords)
                axis=int(np.argmax(abs(a-b)))
                for v in edges(q.boundary):
                    if v.length<.9 or not .45<w.distance(v)<3.8:continue
                    c,d=np.array(v.coords)
                    if abs((c-d)[1-axis])>.001 or abs((a-b)[1-axis])>.001:continue
                    lo=max(min(a[axis],b[axis]),min(c[axis],d[axis]))
                    hi=min(max(a[axis],b[axis]),max(c[axis],d[axis]))
                    if hi-lo<.9:continue
                    start=a.copy()
                    end=c.copy()
                    start[axis],end[axis]=lo,hi
                    box=sh.box(*np.minimum(start,end),*np.maximum(start,end))
                    if p.intersection(box).area+q.intersection(box).area>.01:continue
                    x,y,X,Y=box.bounds
                    grid=np.stack(np.meshgrid(np.arange(x+.12,X-.1,.055),np.arange(y+.12,Y-.1,.055)),axis=-1)
                    mask=field.values(grid,field.ink)
                    # 楼梯或井底一条整墙可截短连接段。
                    if not mask.size:continue
                    lines=mask.mean(axis)>.8
                    for l,r in np.flatnonzero(np.diff(np.r_[False,~lines,False])).reshape(-1,2):
                        sub=mask[l:r] if axis else mask[:,l:r]
                        if (r-l)*.055<.72 or sub.mean()>.2 or sub.mean(1-axis).max()>.69:continue
                        start[axis]=lo if not l else lo+.12+l*.055
                        end[axis]=hi if r==len(lines) else lo+.12+r*.055
                        yield sh.box(*np.minimum(start,end),*np.maximum(start,end))

