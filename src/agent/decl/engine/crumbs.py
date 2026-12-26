"""砖缝宽的空不是房间。"""
import shapely as sh
import overlay


def weld(cores,use):
    """两口井之间的缝不足 0.12 米，管井整条边贴过去；电梯和楼梯不动。"""
    for name,(role,q,origin) in list(cores.items()):
        x,y,X,Y=q.bounds
        if use(role)!='shaft' or abs(q.area-(X-x)*(Y-y))>1e-6:continue
        for other,(_,v,_) in cores.items():
            if other==name or not 1e-6<q.distance(v)<.12:continue
            a,b,A,B=v.bounds
            if min(Y,B)-max(y,b)>.5:side=(X,y,a,Y) if a>X else (A,y,x,Y)
            elif min(X,A)-max(x,a)>.5:side=(x,Y,X,b) if b>Y else (x,B,X,y)
            else:continue
            grown=sh.box(*sh.union_all([q,sh.box(*side)]).bounds)
            if any(n!=name and grown.intersection(p).area>1e-6 for n,(_,p,_) in cores.items()):continue
            q=grown;x,y,X,Y=q.bounds
            cores[name]=(role,q,origin)


def sweep(cells):
    """不足 0.25 米宽的碎条并给贴得最长的邻室；邻室都是井就留着。"""
    gone=[]
    for s in list(cells):
        c=cells[s]
        if c['core'] or not c['p'].buffer(-.125).is_empty:continue
        near=sorted(((overlay.intersection(c['p'],v['p']).length,n) for n,v in cells.items()
                     if n!=s and not v['core'] and v['p'].intersects(c['p'])),reverse=True)
        for shared,n in near:
            if shared<.3:break
            q=overlay.union(cells[n]['p'],c['p']).simplify(0)
            if q.geom_type!='Polygon' or not q.is_valid or len(q.interiors)>len(cells[n]['p'].interiors):continue
            cells[n]['p']=q
            del cells[s]
            gone.append((s,n))
            break
    return gone
