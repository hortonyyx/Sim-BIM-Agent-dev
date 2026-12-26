"""图纸米格下的门扇、弧和门洞联合检测。"""
import numpy as np
from scipy import ndimage as nd
from PIL import Image
import paper


def raster(image,d):
    frame=paper.frame(d)
    x,y,X,Y=frame['box']
    w,h=X-x,Y-y
    ppm=min(20,1/max(np.linalg.norm(paper.matrix(frame)[:2,:2],axis=0)),1024/max(w,h))
    if ppm<9 or min(w,h)*ppm<2:return
    size=round(w*ppm),round(h*ppm)
    inv=np.linalg.inv(paper.matrix(frame))@np.array([[1/ppm,0,x],[0,-1/ppm,Y],[0,0,1]])
    gray=image.convert('L').transform(size,Image.Transform.AFFINE,tuple(inv[:2].flat),
                                       resample=Image.Resampling.BILINEAR,fillcolor=255)
    return np.asarray(gray),ppm,x,Y


def swings(gray,ppm,x,Y):
    # 先筛孤立的门扇线，再在少量铰点上检验八个朝向。
    shade=np.clip((230-gray.astype('float32'))/55,0,1)
    pad=round(2*ppm)
    ink=np.pad(shade,pad)
    near=nd.maximum_filter(ink,3)
    y0,x0=np.nonzero(shade>.4)
    base=(y0+pad)*ink.shape[1]+x0+pad
    ink=ink.ravel()
    near=near.ravel()
    t=np.linspace(.13,1.44,21)
    for axis,(across,along) in enumerate(((len(gray[0])+2*pad,1),(1,len(gray[0])+2*pad))):
        for side in (-1,1):
            v=across*side
            # 原点可能在断笔上，沿门扇回退几个像素。
            anchors=base-v*round(ppm*.18)
            line=ink[anchors[:,None]+v*np.arange(2,round(ppm*.68)+1)]
            anchors=anchors[(line.mean(1)>.42)&(line[:,-3:].max(1)>.35)]
            for sign in (-1,1):
                u=along*sign
                def sample(indices,dx,dy,src=ink):
                    offsets=np.rint(dx).astype(int)*u+np.rint(dy).astype(int)*v
                    return src[indices[:,None]+offsets]
                interior=sample(anchors,ppm*np.array([.2,.35,.2,.4]),ppm*np.array([.2,.2,.45,.4]),near).mean(1)
                gap=sample(anchors,ppm*np.linspace(.16,.56,7),0).mean(1)
                ids=anchors[(interior<.45)&(gap<.37)]
                for r in range(round(.68*ppm),round(1.2*ppm)+1):
                    # 弧中段和两端都要有笔画，先用五点淘汰直线和文字。
                    test=sample(ids,r*np.cos(t[::5]),r*np.sin(t[::5]),near)
                    idx=ids[(test>.45).sum(1)>=4]
                    if not len(idx):continue
                    def arc(radius,src=near):
                        return sample(idx,np.cos(t)*radius,np.sin(t)*radius,src)
                    curve=arc(r)
                    strength=curve.mean(1)
                    even=curve.reshape(-1,3,7).mean(2).min(1)
                    contrast=strength-np.maximum(arc(r-.20*ppm).mean(1),arc(r+.20*ppm).mean(1))
                    leaf=sample(idx,0,np.arange(2,r)).mean(1)
                    gap=sample(idx,np.arange(2,r-1),0).mean(1)
                    inner=sample(idx,r*np.array([.23,.44,.61,.23,.45,.22]),r*np.array([.22,.22,.22,.44,.44,.61]),near).mean(1)
                    flank=np.mean([sample(idx,end+direction*ppm*np.array([.08,.16,.27]),0,near).mean(1)
                                   for end,direction in ((0,-1),(r,1))],axis=0)
                    exact=arc(r,ink).mean(1)
                    score=.3*strength+.27*contrast+.19*leaf+.12*flank+.12*exact-.2*gap-.15*inner
                    clean=(gap<.09)&(inner<.12)&(score>.66)&(contrast>.55)&(exact>.36)
                    solid=(score>.74)&(exact>.39)&(gap<.1)&(inner<.2)&(contrast>.26)
                    faded=(score>.69)&(exact>.85)&(leaf>.85)&(gap<.3)&(inner<.32)&(contrast>.25)
                    good=(clean|solid|faded)&(even>.38)&(flank>.6)&(leaf>.38)
                    # 井道对角线和洁具的短弧不能只靠加粗后的笔画通过。
                    if r/ppm<.74:good&=(exact>.78)&(score>.85)
                    else:good&=(exact>.69)|((r/ppm>.84)&(contrast>.42)&(gap<.06))
                    if not good.any():continue
                    # 井道的直斜线会擦过加粗后的弧。比较弧两端与中段的最佳半径。
                    pick=idx[good]
                    err=np.arange(-3,4)
                    profile=np.stack([sample(pick,(r+l)*np.cos(t),(r+l)*np.sin(t)) for l in err])
                    radius=err[np.argmax(profile,axis=0)]
                    bend=np.mean(radius[:,7:14],1)-np.mean(radius[:,[0,1,2,3,4,-5,-4,-3,-2,-1]],1)
                    for n,i in enumerate(np.flatnonzero(good)):
                        j,k=divmod(idx[i],len(gray[0])+2*pad)
                        hinge=[x+(k-pad+.5)/ppm,Y-(j-pad+.5)/ppm]
                        center=hinge.copy()
                        center[axis]+=sign*(1-2*axis)*r/ppm/2
                        yield dict(center=np.round(center,3).tolist(),axis=axis,width=round(r/ppm,3),
                                   hinge=np.round(hinge,3).tolist(),score=round(float(score[i]),3),
                                   bend=round(float(bend[n]),2),dashed=bool(exact[i]<.62 and contrast[i]>.55))


def detect(data):
    kept=[]
    for c in sorted(swings(*data),key=lambda c:-c['score']):
        if any(np.linalg.norm(np.subtract(q['center'],c['center']))<.55 for q in kept):continue
        kept.append(c)
    return [c for c in kept if -.85<c.pop("bend")<1.45]


def pairs(items):
    # 两个铰点在洞口外端，弧尖相对。
    pending=list(items)
    while pending:
        item=pending.pop(0)
        a=item['axis']
        for j,q in enumerate(pending):
            if q['axis']!=a or abs(item['center'][1-a]-q['center'][1-a])>.12:continue
            width=item['width']+q['width']
            if abs(abs(q['center'][a]-item['center'][a])-width/2)>.14:continue
            if abs(abs(q['hinge'][a]-item['hinge'][a])-width)>.16:continue
            item=dict(item,width=round(width,3),center=np.mean([item['hinge'],q['hinge']],axis=0).tolist())
            pending.pop(j)
            break
        yield item


def survey(image,d):
    import shapely as sh
    data=raster(image,d)
    if not data:return
    sheet=paper.matrix(paper.frame(d))
    shafts=[paper.geometry(sheet,sh.Polygon(b['outer'])).buffer(-.38)
            for b in d.get('blocks',[]) if b.get('hint')=='shaft' or b.get('suggestion','').startswith('shaft.')]
    result=[c for c in detect(data) if not any(p.contains(sh.Point(c['center'])) for p in shafts)]
    d['doors']=sorted(pairs(result),key=lambda c:(-c['center'][1],c['center'][0]))
    for i,c in enumerate(d['doors'],1):c['id']='d'+str(i)
    return data


def mark(pic,c,d):
    from PIL import ImageDraw
    x,y,X,Y=c['box']
    scale=(max(pic.size)-90)/max(X-x,Y-y)
    pen=ImageDraw.Draw(pic,'RGBA')
    def project(points):
        return list(map(tuple,(np.array(points)-[x,Y])*[scale,-scale]+45))
    for ring in d.get('public',[]):
        pen.polygon(project(ring),fill=(0,180,200,52),outline='#00889c',width=2)
    font=paper.font_for(14)
    for item in d.get('doors',[]):
        center=np.array(item['center'])
        delta=np.eye(2)[item['axis']]*item['width']/2
        line=project([center-delta,center+delta])
        pen.line(line,fill='white',width=6)
        pen.line(line,fill='#009536',width=4)
        point=project([center])[0]
        pen.text((point[0],point[1]-11),item['id'],anchor='mm',fill='#006527',
                 font=font,stroke_width=2,stroke_fill='white')



def shared(cells):
    import access,public
    import shapely as sh
    from declare import role_name
    names=[s for s,r in cells.items() if not access.upper(r) and role_name(r['role'])!='shaft']
    polygons=[cells[s]['p'] for s in names]
    for i,j in zip(*sh.STRtree(polygons).query(polygons)):
        if i>=j:continue
        s,t=names[i],names[j]
        for w in public.edges(polygons[i].intersection(polygons[j])):
            if w.length>=.6:yield s,t,w


def clearance(p,q,centers,normal):
    import shapely as sh
    plus=centers[:,None]+np.array([.09,.4,.79])[:,None]*normal
    minus=centers[:,None]-np.array([.09,.4,.79])[:,None]*normal
    def inside(p,pts):
        return sh.contains_xy(p,pts[...,0],pts[...,1]).all(1)
    return (inside(p,plus)&inside(q,minus))|(inside(q,plus)&inside(p,minus))


def assign(layout):
    import access,public
    import shapely as sh
    if 'matches' in layout:return layout['matches']
    field=layout['field']
    cells=layout['cells']
    walls=layout['hosts']=list(shared(cells))
    tree=sh.STRtree([w for _,_,w in walls])
    matches=layout['matches']=[]
    drop=drop_ids(layout)
    for item in field.doors:
        if item['id'] in drop:continue
        target=item['pt']
        choices=[]
        for reach in (.46,) if item['dashed'] else (.46,.62):
            for i in tree.query(target,predicate='dwithin',distance=reach):
                s,t,w=walls[i]
                if reach>.5 and (access.unit(cells[s]) or access.unit(cells[t])):continue
                if any(access.unit(cells[k]) and not public.hall(cells[l]) for k,l in ((s,t),(t,s))):continue
                a,b=np.array(w.coords)
                vec=(b-a)/w.length
                if abs(vec[item['axis']])<.966:continue
                pos=np.dot(np.array(target.coords[0])-a,vec)
                half=item['width']/2
                overlap=min(w.length,pos+half)-max(0,pos-half)
                if overlap<.45*half:continue
                offset=min(half,w.length/2,max(.3,min(pos,w.length-pos)))
                pt=a+vec*np.clip(pos,offset,w.length-offset)
                if not clearance(cells[s]['p'],cells[t]['p'],pt[None,:],np.array([-vec[1],vec[0]]))[0]:continue
                choices.append((target.distance(sh.Point(pt)),s,t,w,sh.Point(pt)))
            if choices:break
        if choices:
            dist,s,t,w,pt=min(choices,key=lambda v:v[:3])
            if dist<(.69 if reach>.5 else .53):
                width=min(item['width'],2*min(w.project(pt),w.length-w.project(pt)))
                matches.append((dict(item,width=max(.6,width)),s,t,w,pt))
    return matches


def boundaries(layout,virtual):
    import public
    import shapely as sh
    field=layout['field']
    cells=layout['cells']
    import access
    # 虚线厅边改形后原块号已失效，按现共墙重新定位。
    for item,s,t,w,pt in layout['matches']:
        if not (access.unit(cells[s]) or access.unit(cells[t])):continue
        if not item['dashed'] and not any(line.distance(pt)<2.1 for _,_,line in layout['plan'].get('virtual',[])):continue
        key=(t,s) if (t,s) in virtual else (s,t)
        segments=virtual.setdefault(key,[])
        if any(v.distance(pt)<.01 for v in segments):continue
        # 只剩原虚线的一截时，用整段宿主墙替换重合部分，避免重复虚边界。
        segments[:]=[v for v in segments if v.intersection(w).length<.001]
        segments.append(w)
    for s,t,w in layout['hosts']:
        # 短端边常未单独进入底稿虚线表，只续同一单元已有的共线虚边。
        unit=next((n for n,m in ((s,t),(t,s)) if access.unit(cells[n]) and public.hall(cells[m])),None)
        if unit is not None and .8<=w.length<=2.5 and field.clear(w):
            a,b=np.asarray(w.coords)
            u=(b-a)/w.length
            for left,right,line in layout['plan'].get('virtual',[]):
                if cells[unit]['base'] not in (left,right) or line.length<.8:continue
                c,d=np.asarray(line.coords)[[0,-1]]
                v=(d-c)/line.length
                if abs(u@v)<.995:continue
                if max(abs(v[0]*(p-c)[1]-v[1]*(p-c)[0]) for p in (a,b))>.12:continue
                if min(sh.Point(c).distance(w),sh.Point(d).distance(w))>.25:continue
                key=(t,s) if (t,s) in virtual else (s,t)
                if not any(other.covers(w) for other in virtual.get(key,[])):
                    virtual.setdefault(key,[]).append(w)
                break
        if not public.hall(cells[s]) or not public.hall(cells[t]):continue
        if w.length<.8 or not field.clear(w):continue
        if any({s,t}=={i,j} and wall.equals(w) for _,i,j,wall,_ in layout['matches']):continue
        key=(t,s) if (t,s) in virtual else (s,t)
        if not any(v.intersects(w.centroid) for v in virtual.get(key,[])):
            virtual.setdefault(key,[]).append(w)


def manual(layout,pt,s,t,note,path):
    # 量到符号门洞段。落在门扇端点附近的声明也属于同一门。
    candidates=[]
    for match in layout.get('matches',[]):
        item,i,j,w,p=match
        delta=np.abs(np.subtract(item['pt'].coords[0],pt.coords[0]))
        a=item['axis']
        delta[a]=max(0,delta[a]-item['width']/2)
        candidates.append((np.linalg.norm(delta),pt.distance(item['pt']),match))
    if not candidates:return
    dist,_,match=min(candidates,key=lambda v:v[:2])
    if dist>.8:return
    item,i,j,w,p=match
    cells=layout['cells']
    names=lambda n:(n,cells[n]['base'],cells[n].get('local'))
    if s in names(j):i,j=j,i
    if s not in names(i) or t not in names(j):
        note(path,f"按图上 {item['id']} 实际通到 {i}、{j}")
    return match


def fallback(layout,s,t,w):
    """先验门前后净空，再按两端有墙的空档、墙厚、楼梯平台择位。"""
    import shapely as sh
    cells=layout['cells']
    field=layout['field']
    a,b=np.array(w.coords)
    tangent=(b-a)/w.length
    normal=np.array([-tangent[1],tangent[0]])
    edge=min(.3,w.length/2)
    pos=np.linspace(edge,w.length-edge,max(1,round((w.length-edge*2)/.09)+1))
    centers=a+pos[:,None]*tangent
    ok=clearance(cells[s]['p'],cells[t]['p'],centers,normal)
    used={d['id'] for d,*_ in layout['matches']}
    drop=drop_ids(layout)
    for d in field.doors:
        if d['id'] in used or d['id'] in drop:
            ok&=np.linalg.norm(centers-np.array(d['pt'].coords[0]),axis=1)>.8
    if not ok.any():return
    centers=centers[ok]
    pts=centers[:,None,None]+np.linspace(-.62,.62,17)[:,None,None]*tangent+np.arange(-.21,.22,.07)[:,None]*normal
    gray=field.values(pts,field.gray)
    middle=gray[:,4:-4]
    thick=((middle<145).sum(2)>=3).mean(1)
    ink=(middle<172).any(2).mean(1)
    jamb=np.minimum((gray[:,:4]<170).any(2).mean(1),(gray[:,-4:]<170).any(2).mean(1))
    stairs=any(cells[n]['role'].startswith('stair.') for n in (s,t))
    distance=np.minimum(pos[ok],w.length-pos[ok])
    score=ink+thick*2-jamb*(1-ink)+(.08*distance if stairs else -.01*distance)
    # 图上门偏离手画墙时，仍优先靠近同向符号的空档。
    for d in field.doors:
        if abs(tangent[d['axis']])<.966 or w.distance(d['pt'])>.85:continue
        distance_to_symbol=np.linalg.norm(centers-np.array(d['pt'].coords[0]),axis=1)
        score-=np.maximum(0,1.35-distance_to_symbol)*4
    score[(thick>.35)|((distance>1.45)&stairs)]=np.inf
    i=score.argmin()
    if np.isfinite(score[i]):return score[i],sh.Point(centers[i])


def complete(layout,opens,door,note,path):
    import public,access
    from declare import role_name
    cells=layout['cells']
    for item,s,t,w,pt in layout['matches']:
        door(s,t,w,pt,item['width'],arc=True)
    linked={n for o in opens if o['kind']=='door' for n in (o['space'],o['other_space'])}
    passages={n for o in opens if o['kind']=='open' for n in (o['space'],o['other_space'])}
    memo=layout.setdefault('fallback',{})
    for s,c in cells.items():
        if s in linked or access.upper(c) or role_name(c['role'])=='shaft':continue
        if s in passages and (public.hall(c) or not access.unit(c)):continue
        if s not in memo:
            choices=[]
            for i,j,w in layout['hosts']:
                if s not in (i,j):continue
                t=j if i==s else i
                if t in layout['isolated']:continue
                hall=public.hall(cells[t])
                if access.unit(c) and layout['has_halls'] and not hall:continue
                if access.unit(cells[t]) and layout['has_halls']:continue
                if public.hall(c) and hall:continue
                hit=fallback(layout,s,t,w)
                if hit:choices.append((not hall,hit[0],-w.length,t,w,hit[1]))
            memo[s]=min(choices,key=lambda v:v[:4],default=None)
        if memo[s]:
            _,_,_,t,w,pt=memo[s]
            door(s,t,w,pt,max(.6,min(1.,2*w.project(pt),2*(w.length-w.project(pt)))),inferred=True)
            linked.update((s,t))
        elif s not in passages:note(path,s+' 未找到有净空的门位，请核')



def ready(layout):
    """大片复杂图若多数门符号没有可用宿主，保留逐墙弧线搜索。"""
    import access,public
    from declare import role_name
    if 'field' not in layout:return False
    if 'dense' not in layout:
        cells=layout['cells']
        need={s for s,c in cells.items() if not public.hall(c) and not access.upper(c)
              and role_name(c['role'])!='shaft'}
        hits={n for _,s,t,_,_ in assign(layout) for n in (s,t)} & need
        layout['dense']=len(need)<5 or len(hits)>=.45*len(need)
    return layout['dense']


def legacy(layout,s,t,wall,pt):
    """低覆盖图保留原共墙选择，仅校正同一墙上的门。"""
    choices=[(w,p,d) for d,i,j,w,p in layout['matches'] if {s,t}=={i,j} and w.equals(wall)]
    if not choices:return
    w,p,d=min(choices,key=lambda m:m[1].distance(pt if pt is not None else wall.centroid))
    if pt is not None and pt.distance(p)>.8:return
    return p,d['width']



def drop_ids(layout):
    value=layout['plan']['raw'].get('drop')
    return {str(v) for v in (value if isinstance(value,list) else [value]) if str(v).startswith('d')}


def dropped(layout,pt):
    drop=drop_ids(layout)
    return any(d['id'] in drop and d['pt'].distance(pt)<.8 for d in layout['field'].doors)



def lift_clear(layout,s,t,w,gap):
    """只核候梯净空和贯通的厚墙。轿门细线或门框不算封墙。"""
    direction=np.subtract(*w.coords)/w.length
    normal=np.array([-direction[1],direction[0]])
    center=np.array((gap[1] if gap else w.centroid).coords[0])
    cells=layout['cells']
    if not clearance(cells[s]['p'],cells[t]['p'],center[None,:],normal)[0]:return False
    grid=center+np.linspace(-.41,.41,11)[:,None,None]*direction+np.linspace(-.15,.15,7)[:,None]*normal
    field=layout['field']
    return ((field.values(grid,field.gray)<135).sum(1)>=4).mean()<.8

