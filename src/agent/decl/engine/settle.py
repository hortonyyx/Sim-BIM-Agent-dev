"""Write applied wall coordinates back into a declaration before an edit."""
from copy import deepcopy

def room_coordinates(value):
    """Coordinate identity, independent of role and rectangle/list spelling."""
    if isinstance(value,dict):
        if 'box' not in value:return deepcopy({k:v for k,v in value.items() if k!='role'})
        raw=value['box']
    elif isinstance(value,list) and len(value)>1:
        raw=value[1] if len(value)==2 else value[1:]
    else:return None
    if not isinstance(raw,list):return raw
    if len(raw)==4 and all(type(x) in (int,float) for x in raw):
        x,y,X,Y=raw
        raw=[[x,y],[X,y],[X,Y],[x,Y]]
    if raw and all(isinstance(p,(list,tuple)) and len(p)==2 for p in raw):
        points=[list(p) for p in raw]
        if points[0]==points[-1]:points.pop()
        variants=[seq[i:]+seq[:i] for seq in (points,list(reversed(points))) for i in range(len(seq))]
        return min(variants)
    return deepcopy(raw)


def snapshot(data, mode):
    """Freeze the settled declaration coordinates used as a child revision base."""
    import syntax,shells
    if mode not in ('edit','check'):raise ValueError('Unknown settlement mode')
    plans=shells.inherit(deepcopy(data.get('plans',{})))
    return dict(mode=mode,rooms={k:{field:{n:room_coordinates(v) for n,v in syntax.expand(plans,k,field).items()}
                                     for field in ('core','rooms')} for k in plans})


def point(xy, walls):
    """Apply one simultaneous coordinate substitution (never cascade moves)."""
    return [next((t for axis,v,t in walls if axis==d and abs(float(x)-v)<.000501),x)
            for d,x in enumerate(xy)]


def coordinates(value, walls):
    if not isinstance(value,list):return value
    if len(value)==4 and all(isinstance(x,(float,int)) for x in value):
        return point(value[:2],walls)+point(value[2:],walls)
    return [point(p,walls) for p in value]


def item(value, walls):
    if isinstance(value,dict):
        result=deepcopy(value)
        if 'box' in result:result['box']=coordinates(result['box'],walls)
        return result
    if not isinstance(value,list) or len(value)<2 or value[1]=='rest':return value
    if len(value)==2:return [value[0],coordinates(value[1],walls)]
    return [value[0],*coordinates(value[1:],walls)]


def settle(data, moves):
    """Return an independent declaration, preserving syntax except moved splits.

    moves maps plan names, then room names, to [axis, old, applied] rows.
    References stay references; only differing inherited coordinates get overrides.
    """
    import syntax,shells
    result=deepcopy(data)
    original=shells.inherit(deepcopy(data.get('plans',{})))
    plans=result.get('plans',{})
    pending=set()
    done=set()
    def apply(k):
        if k in done or k not in plans:return
        if k in pending:raise ValueError('循环引用模板 '+k)
        pending.add(k)
        p=plans[k]
        source=original[k]
        refs=[p.get('$ref')]
        for field in ('core','rooms'):
            ref=source.get(field)
            refs.append(ref.get('$ref') if isinstance(ref,dict) else ref if field=='core' else None)
        for ref in refs:
            if isinstance(ref,str):apply(ref)
        rows=moves.get(k,{})
        if rows:

            for field in ('core','rooms'):
                group=source.get(field)
                if not isinstance(group,dict):continue
                expanded=syntax.expand(original,k,field)
                current=shells.inherit(deepcopy(plans))
                actual=syntax.expand(current,k,field)
                edits={}
                removed=[]
                for name,v in group.items():
                    if name=='$ref' or v is None:continue
                    walls=rows.get(name,[])
                    if isinstance(v,dict) and 'split' in v:
                        one=syntax.expand({k:{field:{name:v}}},k,field)
                        revised={n:item(row,rows.get(n,[])) for n,row in one.items()}
                        if revised!=one:
                            removed.append(name)
                            edits.update(revised)
                    else:
                        revised=item(v,walls)
                        if revised!=actual.get(name,v):edits[name]=revised
                # Inherited rows may need local coordinates different from their source.
                for name,v in expanded.items():
                    if name in group or any(name in syntax.expand({k:{field:{n:v}}},k,field)
                                           for n,v in group.items() if isinstance(v,dict) and 'split' in v):continue
                    revised=item(v,rows.get(name,[]))
                    if revised!=actual.get(name):edits[name]=revised
                if edits:
                    dest=deepcopy(p.get(field,{}))
                    if not isinstance(dest,dict):continue
                    ordered={}
                    for name,value in dest.items():
                        if name in removed:
                            for child in syntax.expand({k:{field:{name:group[name]}}},k,field):
                                ordered[child]=edits.pop(child)
                        else:ordered[name]=edits.pop(name,value)
                    dest=ordered
                    for name in removed:
                        if name not in p.get(field,{}) and '$ref' in p:dest[name]=None
                    dest.update(edits)
                    p[field]=dest
            for f,v in rows.get('$annotations',{}).items():
                p[f]=deepcopy(v)
        pending.remove(k)
        done.add(k)
    for k in plans:apply(k)
    return result


def record(building):
    """Audit leaning alone; replay ordinary alignment and snapping unchanged."""
    import numpy as np
    import paper,facade
    if not building.stats.get('moves'):return {}
    out={}
    for k,p in building.plans.items():
        if not (p.get('lean_moves') or p.get('inherited_moves')):continue
        transform=p.get('transform')
        inv=np.linalg.inv(transform) if transform is not None else np.eye(3)
        rooms={}
        for field in ('core','rooms'):
            for name,(_,q) in p.get('prelean_'+field,{}).items():
                final=p.get('postlean_'+field,{}).get(name)
                if q is None or final is None or final[1] is None:continue
                at={}
                for a,b in zip((q.exterior,*q.interiors),(final[1].exterior,*final[1].interiors)):
                    if len(a.coords)!=len(b.coords):raise ValueError('Polygon vertices changed before settlement')
                    for old,new in zip(a.coords,b.coords):
                        xy=paper.project(inv,[old,new])
                        for d in (0,1):
                            if abs(xy[0][d]-xy[1][d])>1e-6:
                                at[d,xy[0][d]]=xy[1][d]
                if at:rooms[name]=[[d,v,t] for (d,v),t in at.items()]
        raw=p['raw']
        anno=deepcopy({f:raw[f] for f in ('doors','dashed') if f in raw})
        def remap(points,names=()):
            import shapely as sh
            geom=sh.MultiPoint(points)
            if transform is not None:geom=paper.geometry(transform,geom)
            geom=facade.locked_geometry(dict(p,locks={}),geom,names)
            return paper.project(inv,sh.get_coordinates(geom))
        for door in anno.get('doors',[]):
            if isinstance(door,list) and len(door)>=3:door[2]=remap([door[2]],door[:2])[0]
        def segment(v):return isinstance(v,list) and len(v)==4 and all(type(x) in (int,float) for x in v)
        dashed=anno.get('dashed')
        def line(v):
            a,b=remap([v[:2],v[2:]])
            return a+b
        if segment(dashed):anno['dashed']=line(dashed)
        elif isinstance(dashed,list):anno['dashed']=[line(v) if segment(v) else v for v in dashed]
        anno={f:v for f,v in anno.items() if v!=raw[f]}
        if anno:rooms['$annotations']=anno
        if rooms:out[k]=rooms
    return out
