"""在实际共墙上找单元门，并从首层入口核对通路。"""
from collections import defaultdict
import heapq
import numpy as np
from PIL import Image
import shapely as sh
from declare import role_name

HALL={'corridor','lobby'}
UNIT={'office','retail','industrial','education','hotel','residential','dormitory'}
OLD={'office','office/enclosed','retail','manufacturing','workshop','classroom/lecture/training',
     'guest room','living quarters','sleeping quarters','multifamily'}

def swing(gray,inv,wall):
    """四分之一圆弧应有径向门扇，弧内外应有反差。"""
    a,b=np.array(wall.coords)
    tangent=(b-a)/wall.length
    origin=inv[:2,:2]@a+inv[:2,2]
    along=inv[:2,:2]@tangent
    across=inv[:2,:2]@np.array([-tangent[1],tangent[0]])
    if np.linalg.norm(along)<9:return
    hinges=np.arange(0,wall.length+.01,.04)[:,None]
    angle=np.linspace(.17,1.4,19)
    def ink(u,v):
        x,y=origin[:,None,None]+along[:,None,None]*u+across[:,None,None]*v
        return gray[np.rint(y).astype(int).clip(0,gray.shape[0]-1),np.rint(x).astype(int).clip(0,gray.shape[1]-1)]<204
    best=None
    for side in (-1,1):
        leaf=np.logical_or.reduce([ink(hinges+d,side*np.linspace(.15,.74,12))
                                  for d in (-.04,0,.04)]).mean(1)
        if leaf.max()<.5:continue
        for sign in (-1,1):
            dx,dy=sign*np.cos(angle),side*np.sin(angle)
            for radius in np.arange(.75,1.26,.05):
                middle=hinges[:,0]+sign*radius/2
                valid=(middle>=.39)&(middle<=wall.length-.39)&(leaf>=.5)
                if not valid.any():continue
                def curve(r):return ink(hinges[valid]+dx*r,dy*r)
                arc=np.logical_or.reduce([curve(radius+d) for d in (-.04,0,.04)]).mean(1)
                contrast=arc-.5*(curve(radius-.17).mean(1)+curve(radius+.17).mean(1))
                score=np.where((arc>=.63)&(contrast>.46),contrast+.3*leaf[valid],0)
                i=score.argmax()
                if score[i] and (not best or score[i]>best[0]):
                    best=float(score[i]),wall.interpolate(middle[valid][i]),float(radius)
    return best

def unit_doors(layout,opens,door,root,cache):
    from facade import parts
    cells=layout['cells']
    if 'unit_doors' not in layout:
        proposals=layout['unit_doors']={}
        halls=[t for t,u in cells.items() if role_name(u['role']) in HALL]
        c=layout['plan'].get('c')
        source=None
        if c and (root/c['file']).is_file():
            import paper
            if c['file'] not in cache:
                with Image.open(root/c['file']) as pic:cache[c['file']]=np.asarray(pic.convert('L'))
            source=cache[c['file']],np.linalg.inv(paper.matrix(c))
        for s,u in cells.items():
            if u['role'].split('.')[0] not in UNIT and role_name(u['role']) not in OLD:continue
            choices=[]
            for t in halls:
                if t==s:continue
                shared=u['p'].intersection(cells[t]['p'])
                if shared.length<.9-1e-7:continue
                for wall in parts(sh.line_merge(shared).simplify(.0001)):
                    if wall.length<.9-1e-7:continue
                    arc=None
                    if source:
                        key=c['file'],tuple(source[1].flat),tuple(wall.coords)
                        if key not in cache:cache[key]=swing(*source,wall)
                        arc=cache[key]
                    choices.append((arc[0] if arc else 0,wall.length,t,wall,arc))
            if choices:proposals[s]=max(choices,key=lambda v:v[:2])
    linked=set()
    for o in opens:
        s,t=o['space'],o['other_space']
        if t is None or o['kind'] not in ('open','door'):continue
        if role_name(cells[t]['role']) in HALL:linked.add(s)
        if role_name(cells[s]['role']) in HALL:linked.add(t)
    for s,(_,_,t,wall,arc) in layout['unit_doors'].items():
        if s not in linked:
            if arc:door(s,t,wall,arc[1],arc[2],arc=True)
            else:door(s,t,wall)

def connect(b,level,door,note):
    """以已有通道为零代价，优先用公共空间到达厅、梯。"""
    from facade import parts
    cells=level['layout']['cells']
    roles={s:role_name(c['role']) for s,c in cells.items()}
    targets={s for s,r in roles.items() if r in ('stairwell','lobby')}
    if not targets:return
    entry=set()
    doors=set()
    walls=defaultdict(dict)
    for o in level['opens']:
        if o['kind'] not in ('door','open'):continue
        s,t=o['space'],o['other_space']
        if t is None:
            detail=b.aperture_details.get(level['owners'][s]+':door:'+o['id'],{})
            if detail.get('kind') not in ('louver','loading'):
                entry.add(s)
                if o['kind']=='door':doors.add(s)
        else:walls[s][t]=walls[t][s]=None
    if not entry:return
    start=max(doors or entry,key=lambda s:(roles[s]=='lobby',roles[s]=='corridor',cells[s]['p'].area,s))
    keys=[s for s in cells if roles[s] not in ('shaft','atrium','plenum','attic')]
    polygons=[cells[s]['p'] for s in keys]
    for i,j in zip(*sh.STRtree(polygons).query(polygons)):
        if i>=j:continue
        s,t=keys[i],keys[j]
        if t in walls[s]:continue
        wall=max(parts(polygons[i].intersection(polygons[j])),key=lambda w:w.length,default=None)
        if wall and wall.length>=.8:walls[s][t]=walls[t][s]=wall
    queue=[(0,start)]
    dist={start:0}
    prev={}
    while queue:
        d,s=heapq.heappop(queue)
        if d!=dist[s]:continue
        for t,w in walls[s].items():
            cost=0 if w is None else 1+.1/w.length+2*(roles[t] not in HALL|{'stairwell'})
            if d+cost<dist.get(t,float('inf')):
                dist[t]=d+cost
                prev[t]=s
                heapq.heappush(queue,(d+cost,t))
    for target in sorted(targets):
        if target not in dist:
            note('首层',f'{start} 至 {target} 无可用共墙通路')
            continue
        t=target
        while t!=start:
            s=prev[t]
            if walls[s][t] is not None:
                door(s,t,walls[s][t])
                walls[s][t]=walls[t][s]=None
            t=s
