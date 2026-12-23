"""Conservative, joint recognition of passages around an internal core."""
import re
import numpy as np
import shapely as sh
from shapely.ops import nearest_points


def annotate(shell,cells,blocks,text=(),gray=None,pixel=None):
    notes=refine(shell,cells,text,gray,pixel)
    assigned={n['label'] for n in notes.values() if n.get('label')}
    for i,note in notes.items():
        if note.get('label')=='' and cells[i][1] and cells[i][1] not in assigned:
            blocks[i]['door_label']=cells[i][1]
        blocks[i].update({k:v for k,v in note.items() if k!='group'})
    groups=sorted({tuple(blocks[j]['id'] for j in n['group'])
                   for n in notes.values() if len(n.get('group',[]))>1})
    return groups


def doorway(edge, along, gray, pixel):
    """A nearby, door-sized ink gap with a jamb at each end of the partition."""
    if gray is None or pixel is None:return False
    start=max(0,along-1.8);end=min(edge.length,along+1.8)
    t=np.arange(start,end,.04)
    if len(t)<20:return False
    xy=sh.get_coordinates(sh.line_interpolate_point(edge,t))
    tangent=np.subtract(edge.coords[-1],edge.coords[0])
    tangent=tangent/np.linalg.norm(tangent)
    normal=np.array([-tangent[1],tangent[0]])
    pts=xy[:,None,:]+normal*np.linspace(-.10,.10,5)[None,:,None]
    px=np.rint(pixel(pts.reshape(-1,2))).astype(int)
    if (px<0).any() or (px[:,0]>=gray.shape[1]).any() or (px[:,1]>=len(gray)).any():return False
    solid=(gray[px[:,1],px[:,0]].reshape(-1,5)<155).mean(1)>.3
    # Ignore one or two pixels of speckle/door arcs in the opening.
    from scipy import ndimage as ndi
    solid=ndi.minimum_filter1d(solid,3)
    changes=np.diff(np.r_[True,solid,True].astype(int))
    for a,b in zip(np.flatnonzero(changes==-1),np.flatnonzero(changes==1)):
        if a==0 or b>=len(t):continue
        if .55<(b-a)*.04<1.85 and abs((t[a]+t[b-1])/2-along)<1.1:return True
    return False


def open_side(p,q,gray,pixel):
    """A long subdivision inside a unit has virtually no printed wall."""
    if gray is None or pixel is None:return False
    common=sh.line_merge(p.boundary.intersection(q.boundary))
    if common.geom_type!='LineString' or common.length<3:return False
    x,y,X,Y=p.bounds
    if common.length<.65*max(X-x,Y-y):return False
    direction=np.subtract(common.coords[-1],common.coords[0])
    length=np.linalg.norm(direction)
    if length<.97*common.length:return False
    whole=p.union(q)
    if whole.area<.9*whole.convex_hull.area:return False
    t=np.arange(.2,length-.2,.06)
    normal=np.array([-direction[1],direction[0]])/length
    xy=sh.get_coordinates(sh.line_interpolate_point(common,t))
    pts=xy[:,None,:]+normal*np.linspace(-.20,.20,11)[None,:,None]
    px=np.rint(pixel(pts.reshape(-1,2))).astype(int)
    if (px<0).any() or (px[:,0]>=gray.shape[1]).any() or (px[:,1]>=len(gray)).any():return False
    ink=(gray[px[:,1],px[:,0]].reshape(-1,11)<180).any(1)
    return ink.mean()<.12


def entry(p,q,gray,pixel):
    common=sh.line_merge(p.boundary.intersection(q.boundary))
    for edge in sh.get_parts(common):
        if edge.geom_type!='LineString' or edge.length<2:continue
        if edge.length>1.03*np.linalg.norm(np.subtract(edge.coords[-1],edge.coords[0])):continue
        if any(doorway(edge,t,gray,pixel) for t in np.arange(.8,edge.length-.5,1.4)):
            return True
    return False


def passage_link(p,q,gray,pixel):
    """The cut between passage fragments must be open across its width."""
    if gray is None or pixel is None:return False
    for part in sh.get_parts(p.boundary.intersection(q.boundary)):
        if part.geom_type!='LineString':continue
        for a,b in zip(part.coords,list(part.coords)[1:]):
            direction=np.subtract(b,a);length=np.linalg.norm(direction)
            if length<1.5:continue
            normal=np.array([-direction[1],direction[0]])/length
            xy=np.asarray(a)+np.arange(.12,length-.12,.04)[:,None]*direction/length
            pts=xy[:,None,:]+normal*np.linspace(-.16,.16,9)[None,:,None]
            px=np.rint(pixel(pts.reshape(-1,2))).astype(int)
            if (px<0).any() or (px[:,0]>=gray.shape[1]).any() or (px[:,1]>=len(gray)).any():continue
            if (gray[px[:,1],px[:,0]].reshape(-1,9)<180).any(1).mean()<.35:return True
    return False


def refine(shell, cells, text=(), gray=None, pixel=None):
    """Return annotations by cell index; never change geometry, order or IDs.

    A narrow room alone is insufficient. Several strips must wrap a core and
    face several independent units. Area annotations and explicit unit names
    veto the inference. Text coordinates and polygons use the same metre frame.
    """
    polys=[c[0] for c in cells]
    if not polys:return {}
    tree=sh.STRtree(polys)
    protected=set()
    unit_text=set()
    named_halls=set()
    for i,(p,label,role,_) in enumerate(cells):
        if role not in ('unit','?','circulation.corridor','circulation.lobby'):continue
        for word,x,y in text:
            if not sh.contains_xy(p,x,y):continue
            if re.search(r'\b(?:PASSAGE|CORRIDOR|PASSAGEWAY|LOBBY)\b|走廊|通道|大堂',word,re.I):
                named_halls.add(i)
            if re.search(r'TOILET|LAVATORY|\bW\.?\s*C\b|[廁厕厠]|機房|机房|電表|電線房|天\s*井',word,re.I):
                protected.add(i)
            if re.search(r'\d\s*(?:SQ\.?\s*(?:FT|M)|M[²2]|㎡|平方米|平方呎)|\d{3,}\s+S\b',word,re.I):
                protected.add(i)
                unit_text.add(i)
            if re.search(r'\b(?:FLAT|OFFICE|UNIT|FACTORY|WORKSHOP|GODOWN|SHOP|SUITE|WAREHOUSE|STUDIO)\b|工場|工廠|工厂|辦公室|單位|單元|办公室|单元|貨倉|倉庫',word,re.I):
                protected.add(i)
                unit_text.add(i)
    cores=[i for i,(_,_,role,_) in enumerate(cells) if role.startswith(('shaft.','stair.'))]
    annotations={i:dict(suggestion='unit',evidence='独立单元/面积文字，撤销形状走廊推断')
                 for i in unit_text-named_halls if cells[i][2]=='circulation.corridor'}
    for i,(p,label,role,_) in enumerate(cells):
        if role!='circulation.corridor' or label or i in named_halls:continue
        for j in tree.query(p,predicate='touches'):
            q,name,use,_=cells[j]
            if use!='unit' or q.area<1.5*p.area:continue
            if j not in unit_text and not re.fullmatch(r'[A-Z]?\d{1,4}[A-Z]?',name,re.I):continue
            if open_side(p,q,gray,pixel):
                annotations[i]=dict(suggestion='unit',evidence='长边无印刷隔墙，与相邻单元同属完整面')
                break
    narrow=set()
    for i,(p,label,role,_) in enumerate(cells):
        if annotations.get(i,{}).get('suggestion')=='unit':continue
        if i in protected or role not in ('unit','?','circulation.corridor','circulation.lobby'):continue
        if p.area<12 or p.distance(shell.boundary)<.65:continue
        x,y,X,Y=p.bounds
        if max(X-x,Y-y)<6:continue
        if role=='?' and (min(X-x,Y-y)>3.5 or p.area<.7*(X-x)*(Y-y)):continue
        if sh.maximum_inscribed_circle(p,tolerance=.08).length>2.65:continue
        if p.buffer(-1.8,join_style=2).area>.12*p.area:continue
        narrow.add(i)
    units={i for i,(_,_,role,_) in enumerate(cells) if role=='unit' and i not in narrow}
    neighbors={i:set() for i in narrow}
    outside={i:set() for i in narrow}
    for i in narrow:
        p=polys[i]
        band=p.buffer(.24,join_style=2)
        for j in tree.query(p,predicate='dwithin',distance=.22):
            if i==j:continue
            contact=band.intersection(polys[j].boundary).length
            if j in narrow and j>i and contact>=.8 and passage_link(p,polys[j],gray,pixel):
                neighbors[i].add(int(j));neighbors[j].add(i)
            if j in units and contact>=1.2:outside[i].add(int(j))
    # Three independent unit entrances into the same internal strip are stronger
    # evidence than its room number. A narrow store does not serve other units.
    for i in narrow:
        if cells[i][2]=='circulation.corridor' and not cells[i][1]:continue
        if len(outside[i])<3:continue
        doors=sum(entry(polys[i],polys[j],gray,pixel) for j in outside[i])
        if doors>=3:
            annotations[i]=dict(suggestion='circulation.corridor',label='',
                                evidence='内部窄带连通三个独立单元门',group=[i])
    # A core-side toilet/store with a single unit next door is not a passage.
    eligible={i for i in narrow if len(outside[i])>=2}
    while eligible:
        todo=[min(eligible)];group=set()
        while todo:
            i=todo.pop()
            if i not in eligible:continue
            eligible.remove(i);group.add(i)
            todo.extend(neighbors[i]&eligible)
        g=sh.union_all([polys[i] for i in group])
        hull=g.convex_hull
        inside=hull.difference(g)
        facing=set().union(*(outside[i] for i in group))
        if len(facing)<3 or inside.area<max(25,.3*hull.area):continue
        enclosed=[j for j in cores if hull.intersection(polys[j]).area>.8*polys[j].area
                  and inside.intersection(polys[j]).area>.7*polys[j].area]
        if len(enclosed)<2:continue
        # Require circulation on three sides of the core, not a row of stores
        # along a concave facade. A substantial inner void rules out a straight strip.
        if len(group)<2 and not g.interiors:continue
        for i in group:
            annotations[i]=dict(suggestion='circulation.corridor',label='',
                                evidence='窄带相连，外侧多单元，围绕内部梯井',group=sorted(group))
    if not annotations:return annotations
    # A door number printed on a passage belongs across a nearby partition.
    # Keep uncertain numbers as evidence instead of guessing another room.
    moved={}
    for i in [i for i,n in annotations.items() if 'group' in n]:
        p,label,_,_=cells[i]
        labels=[(word,x,y) for word,x,y in text if sh.contains_xy(p,x,y)
                and re.fullmatch(r'[A-Z]?\d{1,4}[A-Z]?',word.strip(),re.I)]
        labels=[(w,x,y) for w,x,y in labels if not any(
            len(t)>len(w) and w in t and np.hypot(x-u,y-v)<.25 for t,u,v in labels)]
        for word,x,y in labels:
            pt=sh.Point(x,y)
            choices=[]
            for j in outside[i]:
                q=polys[j]
                if q.distance(pt)>1.4:continue
                # Assign only across the shared edge, away from an edge junction.
                shared=p.boundary.intersection(q.boundary)
                if shared.is_empty:continue
                foot=nearest_points(shared,pt)[0]
                if foot.distance(pt)>1.4:continue
                edge=sh.line_merge(shared)
                if edge.geom_type!='LineString' or edge.length<1.5:continue
                along=edge.project(foot)
                if min(along,edge.length-along)<.35:continue
                if not doorway(edge,along,gray,pixel):continue
                choices.append((pt.distance(q),j))
            choices.sort()
            if not choices or len(choices)>1 and choices[1][0]-choices[0][0]<.35:continue
            j=choices[0][1]
            if cells[j][1] and cells[j][1]!=word:continue
            moved.setdefault(j,set()).add(word)
    for j,labels in moved.items():
        if len(labels)==1:annotations[j]=dict(label=next(iter(labels)),evidence='房号在相邻走廊门口')
    return annotations
