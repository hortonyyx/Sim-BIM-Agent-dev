"""按实际覆盖核对图块。块号是底稿索引，不等于图面单元编号。"""
import json
from collections import Counter
import numpy as np
import shapely as sh
import overlay,paper
from access import HALL,unit
from declare import role_name,canonical,CAT,TYPES,pieces

def snippet(name,value):
    return json.dumps({name:value},ensure_ascii=False,separators=(',',':'))[1:-1]

def dividers(pic,c,box,axis):
    # 查贯穿候选区的墙或虚线，邻近双线只提一次。
    x,y,u,v=box
    mat=np.linalg.inv(paper.matrix(c['sheet']))
    (i,j),(a,b)=np.rint(paper.project(mat,[[x,v],[u,y]])).astype(int)
    if min(a-i,b-j)<4:return []
    gray=np.asarray(pic.crop((i,j,a,b)).convert('L'))
    weights=((gray.T if axis==0 else gray)<205).mean(1)
    lo,hi=box[axis],box[axis+2]
    dist=(hi-lo)/len(weights)
    found=[]
    for i in np.argsort(-weights):
        if weights[i]<.38:break
        u=(i+.5)*dist
        if min(u,hi-lo-u)<2:continue
        cut=round(float(lo+u if axis==0 else hi-u),2)
        if all(abs(cut-a)>1.8 for a in found):found.append(cut)
    return sorted(found)

def inspect(b,layout,root):
    p=layout['plan']
    # 只借坐标的底图没有本层隔断证据。明确引用图块时解析器会保留 c。
    c=p.get('c')
    if not c:return
    d=next((t for t in b.pack['drawings'] if t['id']==c.get('drawing')),None)
    if not d:d=next((t for t in b.pack['drawings'] if t['file']==c['file']),None)
    if not d:return
    cells=layout['cells']
    residual=[u for u in cells.values() if not u.get('over') and (u['rest'] or role_name(u['role']) in HALL)]
    if not residual:return
    units=[u for u in cells.values() if not u['rest'] and not u.get('over') and unit(u)]
    codes=Counter(canonical(u['role']) for u in units)
    code=codes.most_common(1)[0][0] if codes else 'unknown.general'
    if code not in TYPES:code=CAT['old_codes'].get(role_name(code),'unknown.general')
    k=next(l['template'] for l in b.levels if l['layout'] is layout)
    key=k.split('@')[0]
    used=p.get('block_names',{})
    covered=overlay.union_all([u['p'] for u in residual])
    missed=[]
    typical=float(np.median([u['p'].area for u in units])) if units else 0
    for t in d.get('blocks',[]):
        token=str(t['id'])
        if not token.isdigit():continue
        poly=paper.geometry(paper.matrix(c),sh.Polygon(t['outer'],t.get('holes',[])))
        if len(units)>=3 and poly.area<.3*typical and poly.distance(p['out'].boundary)>.5:continue
        if not poly.area or overlay.intersection(covered,poly).area<.65*poly.area:continue
        r=max(residual,key=lambda u:overlay.intersection(u['p'],poly).area)
        dest='走廊' if role_name(r['role']) in HALL else '余区'
        if token in used:
            name=used[token]
            if not any(u['base']==name and role_name(u['role']) in HALL for u in residual):
                b.review.append(f"{d['id']} {token} 号块已引用，仍有大半并进了{dest}，请核 plans.{key}.rooms.{name} 的用途和裁剪范围")
            continue
        missed.append((int(token),dest))
    for dest in ('走廊','余区'):
        tokens=sorted(i for i,where in missed if where==dest)
        if not tokens:continue
        hint=snippet('补块'+str(tokens[0]),dict(role=code,blocks=tokens))
        msg=f"{d['id']} "+'、'.join(map(str,tokens))+f' 号块没用上，现在并进了{dest}。核图后在 plans.{key}.rooms 加 '+hint
        b.review.append(msg)
        b.stats.setdefault('unused_blocks',[]).append(dict(plan=k,blocks=tokens,into=dest,example=hint))
    if len(units)<3 or not c.get('local') or not c.get('sheet'):return
    # 未被编号的整片临外墙余区，按常见单元进深剥离走道，仅给候选。
    distance=max(1.8,.2*typical**.5)
    inv=np.linalg.inv(c['to_world'])
    for u in residual:
        if not u['rest'] or role_name(u['role']) not in HALL|{'unknown'}:continue
        g=u['p']
        if g.area<.7*typical:continue
        for q in pieces(g.buffer(-distance,join_style=2).buffer(distance,join_style=2)):
            if q.area<.7*typical or q.area<20:continue
            if overlay.intersection(q,p['out'].boundary.buffer(.01)).length<distance:continue
            local=paper.geometry(inv,q)
            box=[round(x,2) or 0 for x in local.bounds]
            if q.area<.8*q.envelope.area:continue
            axis=int(box[3]-box[1]>box[2]-box[0])
            cuts=[]
            if root and (root/c['file']).is_file():
                from PIL import Image
                with Image.open(root/c['file']) as pic:cuts=dividers(pic,c,box,axis)
            if not cuts and q.area<1.3*typical:continue
            if local.area<local.envelope.area*.998:
                sides=[pt[1-axis] for pt in local.exterior.coords]
                low,high=box[1-axis],box[3-axis]
                for pos in sides:
                    if 0<pos-low<.1*(high-low):box[1-axis]=round(pos,2)
                    if 0<high-pos<.1*(high-low):box[3-axis]=round(pos,2)
            spec=dict(role=code,box=box,axis='xy'[axis],split=cuts) if cuts else [code,*box]
            b.stats.setdefault('unmarked_units',[]).append(dict(plan=k,box=box,example=spec))
            b.review.append(f"{d['id']} {u['base']} 临外墙约 {q.area:.0f}㎡ 疑有未编号单元，请对图核分界。plans.{key}.rooms 可加 "+snippet('补单元',spec))
