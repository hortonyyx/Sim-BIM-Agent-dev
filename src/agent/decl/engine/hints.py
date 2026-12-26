"""Advisory only. All comparisons use final geometry in metres."""
import overlay
from pathlib import Path
import numpy as np
from rows import raster
from PIL import Image
from scipy import ndimage as nd
import shapely as sh

def merge(rows,gap=.8):
    groups=[]
    for axis,x,a,b in sorted(rows):
        match=None
        for g in reversed(groups):
            if g[0]!=axis or x-g[1]>=.19:break
            if min(g[3],b)+gap>=max(g[2],a):
                match=g
                break
        if match:
            match[2:]=min(match[2],a),max(match[3],b)
        else: groups.append([axis,x,a,b])
    return groups

def compare(strokes,edges,outline,ink=None,details=(),margin=.65):
    # Subtract only parallel supported intervals. A long wall split across
    # many rooms still counts as a continuous wall.
    interior=outline.buffer(-margin)
    def scan(rows,refs):
        leftover=[]
        for d,x,a,b in merge(rows):
            intervals=[(a,b)]
            for axis,y,u,v in refs:
                if d==axis and abs(x-y)<.48:
                    intervals=[(l,h) for i,j in intervals for l,h in ((i,min(j,u)),(max(i,v),j)) if h-l>=1.3]
            for i,j in intervals:
                if j-i<1.3: continue
                seg=sh.LineString([[x,t][::1-2*d] for t in (i,j)])
                for part in sh.get_parts(overlay.intersection(seg,interior)):
                    if part.length>=1.3: leftover.append(part)
        return leftover
    def rank(parts,reverse=False):
        clusters=[]
        for line in sorted(parts,key=lambda p:-p.length):
            if not reverse and any(p.covers(line.centroid) for p in details): continue
            if reverse and (line.length<2.5 or (ink and ink(line)>.22)): continue
            for group in clusters:
                if line.distance(group[0])<1.15 and line.centroid.distance(group[0].centroid)<5:
                    group.append(line)
                    break
            else: clusters.append([line])
        hits=[]
        for group in clusters:
            length=sum(p.length for p in group)
            if length<2.45: continue
            hits.append(dict(m=round(length,1),box=np.round(sh.total_bounds(group),1).tolist()))
        return sorted(hits,key=lambda h:-h['m'])
    return rank(scan(strokes,edges)),rank(scan(edges,strokes),True)

def ink_sampler(path,affine):
    # Check thin, faded and dashed ink before calling a model wall unsupported.
    gray=np.asarray(Image.open(path).convert('L'))
    inv=np.linalg.inv(np.vstack([affine,[0,0,1]]))
    def support(line):
        u,v=np.array(line.coords)
        pts=np.linspace(u,v,max(12,round(line.length*12)))
        n=(v-u)[::-1]*[-1,1]/line.length
        xy=pts[:,None,:]+n*np.linspace(-.32,.32,15)[:,None]
        pixels=np.rint(xy@inv[:2,:2].T+inv[:2,2]).astype(int)
        x,y=pixels.transpose(2,0,1)
        return (gray[y.clip(0,len(gray)-1),x.clip(0,gray.shape[1]-1)]<204).any(1).mean()
    return support

def describe(h):
    a,b,c,d=h['box']
    return f"({a:g},{b:g})–({c:g},{d:g}) {h['m']:g}m"

# Quarter-metre cells in increasing facade coordinate and elevation.
STEP=.25

def texture(pic,w,h):
    # Work on the unmarked orthographic render. Require large cool dark
    # fields AND regular frame lines, never individual reflected silhouettes.
    nx,nz=round(w/STEP),round(h/STEP)
    a=np.asarray(pic.convert('RGB').resize((nx*3,nz*3),Image.Resampling.BILINEAR),dtype=np.float32)[::-1]
    r,g,b=a.transpose(2,0,1)
    gray=(r+g+b)/3
    def pool(v): return v.reshape(nz,3,nx,3).mean((1,3))
    cool=pool((b-r>6)&(g>=r)&(gray<115))
    dark=pool(gray<120)
    bright=pool((gray>165)&(abs(b-r)<29)&(gray<232))
    # Recurrent horizontal and vertical edges at regular spacings.
    def regular(axis):
        edge=np.abs(np.diff(gray,axis=axis,prepend=gray.take([0],axis=axis)))>12
        long=nd.uniform_filter1d(edge.astype('f'),23,axis=1-axis)>.49
        repeated=np.zeros_like(edge)
        for step in range(10,47):
            s=[slice(None)]*2
            s[axis]=slice(step,-step)
            repeated[tuple(s)]|=(long & np.roll(long,step,axis) & np.roll(long,-step,axis))[tuple(s)]
        return nd.maximum_filter(pool(repeated)>0,27)
    glass=(nd.uniform_filter(cool,11)>.30)&(nd.uniform_filter(dark,11)>.77)&regular(0)&regular(1)
    return glass,bright>.82

def cache_side(root,name,bounds,pic):
    j=int(name in ('East','West'))
    w,h=bounds[1][j],bounds[1][2]
    crop=pic.crop((44,44,pic.width-44,pic.height-44))
    if name in ('North','West'): crop=crop.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    np.savez_compressed(root/(name+'.npz'),data=np.stack(texture(crop,w,h)))

def uncovered(glass,bright,apertures):
    mask=np.zeros_like(glass)
    rows={}
    for x,X,z,Z,kind in apertures:
        i,j,u,v=[max(0,round(t/STEP)) for t in (min(x,X),max(x,X),z,Z)]
        mask[u:v,i:j]=True
        if kind=='window' and j-i>=3:
            rows.setdefault((u,v),[]).append((i,j))
    missing=glass & ~nd.maximum_filter(mask,5)
    labels,n=nd.label(nd.binary_opening(missing,np.ones((8,8))))
    gaps=[]
    for label,(y,x) in enumerate(nd.find_objects(labels),1):
        area=int((labels[y,x]==label).sum())*STEP**2
        if area>=24 and min(x.stop-x.start,y.stop-y.start)>=11:
            gaps.append((area,x.start*STEP,x.stop*STEP,y.start*STEP,y.stop*STEP))
    wrong=[]
    for (u,v),spans in rows.items():
        if len(spans)<3: continue
        samples=[bright[u:v,i:j] for i,j in spans]
        if all(a.size and a.mean()>.77 for a in samples):
            wrong.append((sum(a.size for a in samples)*STEP**2,min(spans)[0]*STEP,max(spans)[1]*STEP,u*STEP,v*STEP))
    return gaps,wrong

def glass_hints(b,found):
    """合并洞口审查和贴图提示。每个区间只给一次操作，保留全部原始统计。"""
    import json
    candidates=[]
    for gap in b.stats.get('missed',[]):
        if gap['kind']!='curtain':continue
        if str(gap['item'].get('levels','')).split(',')[0].startswith('RF'):continue  # 屋顶围屏不影响房间
        item=gap['item']
        candidates.append((gap['area'],gap['side'],item['from'],item['to'],*gap['z'],item))
    for area,x,X,z,Z,side in found:
        floors=[l['id'] for l in b.levels if min(Z,l['z']+l['height'])-max(z,l['z'])>.38*l['height']]
        if not floors or all(f.startswith('RF') for f in floors):continue
        candidates.append((area,side,x,X,z,Z,{'levels':floors,'curtain':True,'from':x,'to':X}))
    suggestions=[]
    accepted=[]
    for area,s,x,X,z,Z,item in sorted(candidates,key=lambda t:-t[0]):
        if any(s==side and min(X,r)-max(x,l)>.65*(X-x) and min(Z,v)-max(z,u)>.65*(Z-z)
               for side,l,r,u,v in accepted):continue
        code=json.dumps(item,ensure_ascii=False,separators=(',',':'))
        accepted.append((s,x,X,z,Z))
        suggestions.append(f"{s}-G{len(accepted)} 约{area:g}㎡ Z{z:g}–{Z:g} 核图后在 {s} 加 {code}")
        if len(suggestions)==3:break
    if suggestions:b.review.insert(0,'疑似漏玻璃 '+' / '.join(suggestions))


def facades(b,root,scene,sides):
    hits=[[],[]]
    # A chamfer has two visible projections. Do not report its return as missing.
    secondary={s:[] for s in sides}
    for band in b.stats.get('opaque_bands',[]):
        secondary[band['side']].append([*band['x'],*band['z'],'band'])
    for l in b.levels:
        for o in l['opens']:
            if o['other_space'] is not None: continue
            a,c=o['p1'],o['p2']
            dx,dy=c[0]-a[0],c[1]-a[1]
            if min(abs(dx),abs(dy))<.05: continue
            side=o['source_refs'][0].split()[1][0]
            j=int(side in 'NS')
            if j: target='E' if (side=='S')==(dx*dy>0) else 'W'
            else: target='S' if (side=='E')==(dx*dy>0) else 'N'
            secondary[target].append([a[j],c[j],*[l['z']+z for z in o['z']],'return'])
    for side,name in sides.items():
        f=root/(name+'.npy')
        if f.with_suffix('.npz').exists():
            with np.load(f.with_suffix('.npz')) as z: masks=z['data']
        elif f.exists():masks=np.load(f)
        else:continue
        for group,found in zip(hits,uncovered(*masks,scene['apertures'][side]+secondary[side])):
            group.extend((*item,side) for item in found)
    for label,group in zip(('疑似漏玻璃','整排窗落亮墙'),hits):
        if not group: continue
        top=sorted(group,reverse=True)
        b.stats[label]=top
        if label=='疑似漏玻璃':continue
        b.review.insert(0,label+' '+'，'.join(f"{s} {'Y' if s in 'EW' else 'X'}{x:g}–{X:g} Z{z:g}–{Z:g} 约{area:.0f}㎡"
                                      for area,x,X,z,Z,s in top))
    glass_hints(b,hits[0])


def edge_fit(root,bounds,side,face,opening,z,images):
    """在实际落墙处量四边内外的灰度差，贴图缺失时沿用备料评分。"""
    import check
    if not bounds or not (raster(root,face)).exists(): return 0
    if face not in images:
        with Image.open(raster(root,face)) as im:
            gray=np.asarray(im.convert('L'))
        _,_,_,scale,px=check.prep.camera(bounds,face,max(gray.shape))
        images[face]=gray,scale,px
    gray,scale,px=images[face]
    axis=int(side in 'EW')
    x,X=sorted([opening[t][axis] for t in ('p1','p2')])
    bottom,top=[v+z for v in opening['z']]
    a,c=px(x,bottom),px(X,top)
    def contrast(i):
        j=1-i
        lo,hi=sorted((round(a[j]),round(c[j])))
        image=gray if i==0 else gray.T
        row=image[max(0,lo):hi]
        if not row.size: return 0
        w=max(1,round(.08*scale))
        def edge(u):
            v=round(u)
            if not w<=v<=row.shape[1]-w: return 0
            return abs(float(row[:,v-w:v].mean()-row[:,v:v+w].mean()))
        return min(edge(a[i]),edge(c[i]))
    return contrast(0)+contrast(1)
