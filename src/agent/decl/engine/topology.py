"""从内核的真实接触区计算面、双向区域和分片开口。"""
import overlay
import math
from collections import defaultdict,Counter
import shapely as sh
from shapely.geometry.polygon import orient

def mm(v):return round(float(v),3)
def elevation(v):
    # 层底+层高与洞口绝对标高可能只差浮点尾数，半毫米处必须同向取整。
    return mm(round(float(v),9))
def parts(p):
    if p.is_empty:return
    if p.geom_type=='Polygon':
        if p.area>1e-9:yield p
    elif hasattr(p,'geoms'):
        for g in p.geoms:yield from parts(g)

def poly(p,point=lambda x,y:[mm(x),mm(y)],sign=1):
    p=orient(p,sign)
    def ring(r):return [point(*v) for v in list(r.coords)[:-1]]
    return dict(outer=ring(p.exterior),**({'holes':[ring(h) for h in p.interiors]} if p.interiors else {}))

class Plane:
    def __init__(self,kind,vertices,holes=()):
        self.wall=kind=='wall'
        self.a,self.b=vertices[:2]
        if self.wall:
            x,y,z=self.a
            self.b=next(p for p in vertices if p[:2]!=self.a[:2])
            dx,dy=self.b[0]-x,self.b[1]-y
            self.length=math.hypot(dx,dy)
            self.dx,self.dy=dx/self.length,dy/self.length
        self.sign=-1 if kind=='floor' else 1
        # 内核矩形墙的起点、方向和外法线已经确定，保留原顶点顺序。
        self.rectangle=(self.wall and len(vertices)==4 and not holes and
            vertices[0][:2]==vertices[3][:2] and vertices[1][:2]==vertices[2][:2] and
            vertices[0][2]==vertices[1][2]<vertices[2][2]==vertices[3][2])
        if self.rectangle:
            x,hi=self.uv(vertices[2])
            lo=elevation(self.a[2])
            self.base=sh.Polygon([(0,lo),(x,lo),(x,hi),(0,hi)])
            self.outer=[self.xyz(0,lo),self.xyz(x,lo),self.xyz(x,hi),self.xyz(0,hi)]
        else:self.base=self.flat(vertices,holes)
    def uv(self,p):
        if not self.wall:return [round(x,8) for x in p[:2]]
        return [round((p[0]-self.a[0])*self.dx+(p[1]-self.a[1])*self.dy,8),elevation(p[2])]
    def xyz(self,u,v):
        if not self.wall:return [mm(u),mm(v),elevation(self.a[2])]
        return [mm(self.a[0]+u*self.dx),mm(self.a[1]+u*self.dy),mm(v)]
    def flat(self,vertices,holes=()):
        return sh.Polygon(list(map(self.uv,vertices)),[list(map(self.uv,h)) for h in holes])
    def project(self,p):return self.flat(p['outer'],p.get('holes',[]))
    def lift(self,p):
        if self.rectangle and p is self.base:return dict(outer=self.outer)
        return poly(p,self.xyz,self.sign)
    def distance(self,p):
        if not self.wall:return abs(p[2]-self.a[2])
        return abs((p[0]-self.a[0])*self.dy-(p[1]-self.a[1])*self.dx)

def attach(ap,planes,byspace):
    """保留原宿主，只有唯一匹配且紧贴原边时才自动收边。"""
    from rescue import WIDTH
    if ap.get('kind') not in ('door','window','void','louver','open'):
        raise ValueError('无法识别附加洞口类型')
    vs=ap['polygon']['outer']
    if len(vs)<3 or not all(len(v)==3 and all(math.isfinite(x) for x in v) for v in vs):
        raise ValueError('附加洞口缺三维顶点')
    exact=[]
    close=[]
    for i in byspace.get(ap['space'],[]):
        pl=planes[i]
        distance=max(map(pl.distance,vs))
        if distance>WIDTH:continue
        p=pl.project(ap['polygon'])
        if not p.is_valid or p.area<=1e-9:continue
        if distance<.002 and pl.base.buffer(.002).covers(p):
            exact.append((i,p))
        elif pl.base.buffer(WIDTH).covers(p):
            cut=overlay.intersection(pl.base,p)
            if cut.geom_type=='Polygon' and cut.area>1e-9:close.append((i,cut))
    hits=exact or close
    if len(hits)!=1:raise ValueError('不能唯一定位宿主')
    return hits[0]


def published_wall_parts(pl,q):
    """接土裁切产生的零宽回折，在实际发布的毫米坐标上消掉。"""
    p=pl.lift(q);axis=int(abs(pl.dy)>abs(pl.dx))
    def ring(r):return [(v[axis],v[2]) for v in r]
    flat=sh.Polygon(ring(p['outer']),[ring(h) for h in p.get('holes',[])])
    if flat.is_valid and flat.area>0:return [q]
    scale=(pl.dx,pl.dy)[axis]
    result=[]
    for piece in parts(flat.buffer(0)):
        def local(r):return [((x-pl.a[axis])/scale,z) for x,z in r.coords]
        result.append(sh.Polygon(local(piece.exterior),[local(h) for h in piece.interiors]))
    return result

def surfaces(b,m,B,ids,config):
    planes,faces,byspace={}, {},defaultdict(list)
    for x in m['boundaries']:
        i=x['id']
        sid=ids[x['space_id']]
        pl=planes[i]=Plane(x['geometry_type'],x['vertices'],x.get('holes',[]))
        f=faces[i]=dict(id='W'+str(len(faces)+1),kind=x['geometry_type'],space=sid,polygon=pl.lift(pl.base),regions=[])
        byspace[sid].append(i)
        B['faces'].append(f)
    # 开敞和附加开口只声明一次。按平面和空间选宿主，不按最近墙继承。
    vacant=defaultdict(list)
    dashed=defaultdict(list)
    apertures=[]
    for o in m['openings']:
        i=o['host_boundary_id']
        if o['kind']=='open' and o['id'] not in b.aperture_details:
            panel=planes[i].flat(o['vertices'])
            vacant[i].append(panel)
            if 'inference: dashed' in o.get('source_refs',[]): dashed[i].append(panel)
        else:
            origin=b.origins.get(o['id'],o['id'])
            apertures.append((i,planes[i].flat(o['vertices']),dict(kind='void' if o['kind']=='open' else o['kind']),origin,o))
    for j,ap in enumerate(config.get('apertures',[])):
        try:i,q=attach(ap,planes,byspace)
        except (KeyError,TypeError,ValueError,IndexError,sh.errors.GEOSException) as exc:
            import rescue
            rescue.drop(b,'附加洞口',f"delivery.apertures[{j}] {ap.get('space','')} {ap.get('kind','')}",str(exc))
            continue
        if ap['kind']=='open':vacant[i].append(q)
        else:
            origin=ap.get('origin')
            origin=origin if isinstance(origin,str) else ('extra',j)
            apertures.append((i,q,{k:v for k,v in ap.items() if k in ('kind','motion','operable','operable_share')},origin,dict(ap,id=f'apertures[{j}]')))
    contact=defaultdict(list)
    regions={}
    geom={}
    links=[]
    virtual=set()
    def add(i,p,kind,opened=False):
        r=dict(boundary=kind)
        if opened:r['open']=True
        faces[i]['regions'].append(r)
        geom[id(r)]=p
        return r
    def split(i,p,kind,j=None):
        pl=planes[i]
        openings=vacant[i].copy()
        if j:openings.extend(pl.project(planes[j].lift(h)) for h in vacant[j])
        areas=[(p,False)]
        if openings:
            mask=overlay.union_all(openings)
            areas=[(overlay.intersection(p,mask),True),(overlay.difference(p,mask),False)]
        for area,isopen in areas:
            chunks=list(parts(area))
            if pl.wall and j is None:chunks=[p for q in chunks for p in published_wall_parts(pl,q)]
            for q in chunks:
                if pl.wall and q.area<.05:
                    x,y,X,Y=q.bounds
                    if pl.xyz(x,y)==pl.xyz(X,y) or mm(y)==mm(Y):continue
                r=add(i,q,kind,isopen)
                if j:
                    other=planes[j].project(pl.lift(q)) if openings else contact[j][-1]
                    peer=add(j,other,kind,isopen)
                    links.append((r,peer))
                    if isopen and (any(overlay.intersection(q,h).area>1e-8 for h in dashed[i]) or
                                   any(overlay.intersection(other,h).area>1e-8 for h in dashed[j])):
                        virtual.update((id(r),id(peer)))
    internal=set()
    air={ids[k] for k in getattr(b,'open_stacks',{}) if k in ids}
    for relation in m['boundary_relations']:
        i,j=relation['boundary_ids']
        for region in relation['regions']:
            if region['area_m2']<=1e-9:continue
            if planes[i].wall:
                for k in (i,j):
                    p=planes[k].flat(region['vertices'],region.get('holes',[]))
                    contact[k].append(p)
                split(i,contact[i][-1],'space',j)
            else:
                p=planes[j].flat(region['vertices'],region.get('holes',[]))
                # 两面共用同一水平投影。先按发布精度消去折返边，再对称分片。
                for q in parts(sh.set_precision(p,.001)):
                    contact[i].append(q)
                    contact[j].append(q)
                    if faces[i]['space']==faces[j]['space']:
                        internal.update((i,j))
                    elif faces[i]['kind']=='floor' and faces[i]['space'] in air or faces[j]['kind']=='floor' and faces[j]['space'] in air:
                        links.append((add(i,q,'space',True),add(j,q,'space',True)))
                    else:split(i,q,'space',j)
    zero=B['site']['zero_level']
    base=min(l['z'] for l in b.levels)
    ground=config.get('ground',{})
    measured={}
    sampler=getattr(b,'wall_ground',None)
    entrance=next((l['z'] for l in b.levels if l['id']=='G'),base)
    for i,pl in planes.items():
        f=faces[i]
        left=pl.base
        if pl.wall and contact[i]:
            left=overlay.difference(pl.base,contact[i][0] if len(contact[i])==1 else overlay.union_all(contact[i]))
        elif contact[i]:
            # 接触区与剩余部分在同一毫米格上求差，避免共线点舍入产生自交。
            mask=overlay.union_all(contact[i],grid_size=.001)
            left=overlay.difference(pl.base,mask,grid_size=.001)
        if pl.wall:
            line=ground.get(f['id']) or (sampler(pl.a,pl.b,entrance) if sampler and not left.is_empty else [[0,entrance],[pl.length,entrance]])
            line=[list(v) for v in line]
            line[0][0]=0.;line[-1][0]=pl.length
            if not left.is_empty and max(v for u,v in line)>left.bounds[1]:
                low=min(base,min(v for u,v in line))-1
                mask=sh.Polygon([*line,[line[-1][0],low],[line[0][0],low]])
                split(i,overlay.intersection(left,mask),'ground')
                left=overlay.difference(left,mask)
        soil=f['kind']=='floor' and pl.a[2]<=base+.002  # ±0 是基准，不能拿来判断接土。
        split(i,left,'ground' if soil else 'outdoor')
        rs=f['regions']
        if len(rs)>1:rs.sort(key=lambda r:(geom[id(r)].bounds,r['boundary'],bool(r.get('open'))))
        if i in internal:
            # 同一空间在夹层上下相接。移除内部楼板，剩下的每块接触面单独成面。
            B['faces'].remove(f)
            kept=overlay.union_all([geom[id(r)] for r in rs],grid_size=.001)
            fragments=list(parts(kept))
            # Millimetre rounding can put a thin contact's interior point just
            # outside the union. Assign each region once by overlap, then distance.
            owners={id(r):max(range(len(fragments)),key=lambda j:(
                overlay.intersection(fragments[j],geom[id(r)]).area,
                -fragments[j].distance(geom[id(r)]))) for r in rs} if fragments else {}
            for j,piece in enumerate(fragments,1):
                members=[r for r in rs if owners[id(r)]==j-1]
                cut=dict(f,id=f"{f['id']}_{j}",regions=members,polygon=pl.lift(piece.simplify(0)))
                B['faces'].append(cut)
                for n,r in enumerate(members,1):
                    r['id']=rid=cut['id']+'.'+str(n)
                    regions[rid]=(r,cut,pl,geom[id(r)])
                    if len(members)>1:r['polygon']=pl.lift(geom[id(r)])
            continue
        for j,r in enumerate(rs,1):
            r['id']=rid=f"{f['id']}.{j}"
            regions[rid]=(r,f,pl,geom[id(r)])
            if len(rs)>1:r['polygon']=pl.lift(geom[id(r)])
    for r,t in links:
        r['adjacent']=t['id']
        t['adjacent']=r['id']
    filled=defaultdict(float)
    vent=defaultdict(float)
    source={}
    origins=defaultdict(list)
    for i,p,fields,origin,old in apertures:
        pl=planes[i]
        total=0
        for r in faces[i]['regions']:
            for q in parts(overlay.intersection(geom[id(r)],p)):
                rid=r['id']
                if r['boundary']=='ground':
                    total+=q.area
                    continue  # 仅保留地面线以上的开口，不挪首层楼面或房界。
                if id(r) in virtual and fields['kind']!='door':
                    total+=q.area
                    b.review.append('delivery.apertures：已去掉虚边界上的开口，请核 dashed')
                    continue
                if r.get('open') and fields['kind']!='door':raise ValueError(old['id']+' '+rid+' 虚边界只允许示意门')
                hosts=[rid]+([r['adjacent']] if 'adjacent' in r else [])
                o=dict(id='O'+str(len(B['openings'])+1),regions=hosts,polygon=pl.lift(q),**fields)
                B['openings'].append(o)
                source[o['id']]=old
                origins[origin].append(o)
                total+=q.area
                for h in hosts:filled[h]+=q.area
                if o['kind'] in ('void','louver'):vent[rid]+=q.area
        if abs(total-p.area)>.002:raise ValueError(f"{old['id']} {faces[i]['id']} 开口面积损失 {total-p.area:.4f}")
    for idx,group in enumerate(origins.values(),1):
        if len(group)>1:
            for o in group:
                o['origin']='U'+str(idx)
                o.pop('operable_share',None)
    gross=Counter()
    exposed=Counter()
    for rid,(r,f,pl,p) in regions.items():
        if r['boundary']=='outdoor' and pl.wall:
            gross[f['space']]+=p.area
            exposed[f['space']]+=p.area if r.get('open') else vent[rid]
    semi={s for s,v in gross.items() if v and exposed[s]/v>=.5}
    for s in B['spaces']:
        if s['id'] in semi:s['semi_outdoor']=True
    outer=set()
    walls=defaultdict(list)
    for rid,(r,f,pl,p) in regions.items():
        if r['boundary']=='outdoor' or ('adjacent' in r and regions[r['adjacent']][1]['space'] in semi):
            outer.add(rid)
            if pl.wall:
                a,c=pl.a,pl.b
                # 按朝外法向和所在平面归组，分离不连续段。
                key=(round(pl.dx,5),round(pl.dy,5),mm(pl.dx*a[1]-pl.dy*a[0]))
                u=pl.dx*a[0]+pl.dy*a[1]
                walls[key].append((u+p.bounds[0],u+p.bounds[2],rid,u))
    for rows in walls.values():
        groups=[]
        end=-math.inf
        for a,c,rid,u in sorted(rows):
            if a>end+.002 or regions[rid][1]['id'] in ground:
                groups.append([])
            groups[-1].append((a,c,rid,u))
            end=max(c,end)
        for group in groups:
            start,_,first,u=group[0]
            stop=max(v[1] for v in group)
            r,f,pl,p=regions[first]
            baseline=[pl.xyz(t-u,0)[:2] for t in (start,stop)]
            line=sampler(*baseline,entrance) if sampler else [[0,entrance],[mm(stop-start),entrance]]
            if f['id'] in ground:line=ground[f['id']]
            eid='E'+str(len(B['facades'])+1)
            B['facades'].append(dict(id=eid,name='立面 '+eid,baseline=baseline,ground_line=line))
            for _,_,rid,_ in group:regions[rid][0]['facade']=eid
    return regions,outer,filled,source
