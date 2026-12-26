"""从已发布的空间和门窗画平面、外形和立面。"""
from collections import defaultdict
import math

import numpy as np
from PIL import Image, ImageDraw
import shapely as sh

import check
import declare
import paper
import prepare
import rescue
from review import chinese as font

INK, RED, BLUE = "#163149", "#ff2031", "#1267ff"
COLORS = {"window": "#1267ff", "glazing": "#138cff", "door": "#ffe527", "void": "#ff991c", "louver": "#b142f5"}
FILL = {"office.general": "c7e3f9", "retail.general": "ffdb99", "stair.general": "e6aa98",
        "shaft.general": "b5abd9", "shaft.lift": "9fabd5", "circulation.lobby": "b5e4da",
        "service.toilet": "8bd5e2", "parking.general": "c5cdd6", "plant.general": "d6c5ad",
        "circulation.general": "e2efd1", "industrial.general": "c7e3f9", "storage.general": "ccd4a4"}


def txt(d,pos,text,size=20,color=INK,anchor='lm',stroke=0):
    d.text(pos,text,fill=color,font=font(size),anchor=anchor,stroke_width=stroke,stroke_fill='white')


def save(im, out, stem, caption):
    name = stem + ".jpg"
    im.save(out / name, quality=93, subsampling=0)
    return caption, name


def project(bounds, rect):
    x, y, X, Y = bounds
    l, t, r, b = rect
    k = min((r-l)/max(.1, X-x), (b-t)/max(.1, Y-y))
    return lambda pts: (np.asarray(pts)-[(X+x)/2, (Y+y)/2])*[k, -k] + [(l+r)/2, (t+b)/2]


def points(a):
    return list(map(tuple, np.rint(a).astype(int).tolist()))


def rings(p):
    for part in sh.get_parts(p):
        if not part.is_empty:
            for ring in (part.exterior, *part.interiors):
                yield np.asarray(ring.coords)


def outline(d, p, proj, color, width):
    for ring in rings(p):
        d.line(points(proj(ring)), color, width, joint='curve')


def layout(im, f, proj, rect, plan=False):
    d = ImageDraw.Draw(im)
    l, t, r, b = rect
    if not plan:
        for q in f.rooms:
            # 局部蒙版保留孔内已画的房间。
            shell = np.rint(proj(q.p.exterior.coords)).astype(int)
            x, y = shell.min(0)
            X, Y = shell.max(0)+1
            mask = Image.new("1", (X-x, Y-y))
            pen = ImageDraw.Draw(mask)
            for i, ring in enumerate(rings(q.p)):
                pen.polygon(points(proj(ring)-[x, y]), int(i == 0))
            im.paste("#"+FILL.get(q.code, "ddddee"), (x, y, X, Y), mask)
    boundaries(d,f,proj,RED if plan else "#416076")
    plan_links(d,f,proj)
    for door in ([] if hasattr(f,"links") else f.doors):
        line = points(proj(door))
        d.line(line, INK, 7 if plan else 5)
        d.line(line, "#ffdf11", 4 if plan else 3)

    # 小间先放字，放不下时用引线移到邻近空白处。
    used = []
    size = 21 if plan else 20
    offsets = [(0, -1), (0, 1), (-1, 0), (1, 0), (-1, -1), (1, 1), (1, -1), (-1, 1)]
    for q in sorted(f.rooms, key=lambda q: q.p.area):
        p = q.p
        label = "r"+str(f.rooms.index(q)+1)+( " "+q.label if not plan else "")
        w = font(size).getlength(label)/2 + 2
        anchor = getattr(q, '_label_anchor', None)
        if anchor is None:
            anchor = sh.maximum_inscribed_circle(p, tolerance=.18) if p.area > 20 else p.representative_point()
            q._label_anchor = anchor
        x0, y0 = proj(anchor.coords[0])
        if not (l <= x0 <= r and t <= y0 <= b):
            continue
        positions = [(x0, y0)]
        for dist in range(1, 8):
            positions.extend((x0+dx*(w+4)*dist*.65, y0+dy*(size+3)*dist) for dx, dy in offsets)
        for x, y in positions:
            if not (l+w <= x <= r-w and t+size*.6 <= y <= b-size*.6):
                continue
            if any(abs(x-a) < w+u and abs(y-c) < size+2 for a, c, u in used):
                continue
            if (x, y) != (x0, y0):
                d.line((x0, y0, x, y), "#555969", 1)
                d.ellipse((x0-2, y0-2, x0+2, y0+2), INK)
            txt(d, (x, y), label, size, "#ab001c" if plan else INK, "mm", stroke=2 if plan else 1)
            used.append((x, y, w))
            break


def plans(data, folder, pack, draft, out):
    # 引擎解析层号、模板继承、朝向和控制点。画图只用已发布的几何。
    rescue.defaults(draft, pack)
    building = declare.Building(draft, pack)
    used = defaultdict(list)
    for level in building.levels:
        c = building.plans[level["template"]]["c"]
        if c:
            label = level.get("label") or level["id"]
            f = min((f for f in data.floors if label in f.names), key=lambda f: abs(f.z-level["z"]))
            used[c["drawing"]].append((f, c))
    for i, drawing in enumerate(pack["drawings"], 1):
        name = drawing["id"]
        sheet = paper.frame(drawing)
        x, y, X, Y = sheet["box"]
        path = (folder / drawing["file"]).resolve(strict=True)
        if not path.is_relative_to(folder):
            raise ValueError("图纸越界")
        with Image.open(path) as src:
            original = prepare.plot(src.convert("RGB"), sheet, sheet["box"], limit=1680)
        w, h = original.size
        im = Image.new("RGB", (w*2, h+54), INK)
        im.paste(original, (0, 54))
        right = original.copy()
        caption = f"平面 {name}"
        if used[name]:
            rows = used[name]
            f, c = rows[(len(rows)-1)//2]
            inv = np.linalg.inv(c["to_world"])
            scale = 1590/max(X-x, Y-y)

            def pixel(pts):
                return (np.asarray(paper.project(inv, pts)) - [x, Y])*[scale, -scale] + 45

            layout(right, f, pixel, (0, 0, w, h), plan=True)
            caption += f" · {check.ranges(v.name for v, _ in rows)}，取 {f.name}，上边朝 {c['up']}"
        else:
            caption += " · 稿子没用这张图"
        im.paste(right, (w, 54))
        d = ImageDraw.Draw(im)
        txt(d, (16, 26), name + " 原图", 23, "white")
        txt(d, (w+16, 26), caption, 23, "white")
        yield save(im, out, f"plan-{i:02}", caption)


def floors(data, out):
    groups = defaultdict(list)
    for f in data.floors:
        key = (tuple(sorted((q.code, sh.normalize(q.p).wkb) for q in f.rooms)),
               tuple(sorted(line.tobytes() for line in f.doors)))
        groups[key].append(f)
    for i, group in enumerate(groups.values(), 1):
        f = group[0]
        caption = "分层平面 · " + check.ranges(g.name for g in group)
        im = Image.new("RGB", (1740, 1430), "white")
        txt(ImageDraw.Draw(im), (25, 32), caption + "    用途 / 面积 m²    黄线是门    上北", 26)
        rect = (18, 72, 1722, 1412)
        layout(im, f, project(sh.total_bounds([r.p for r in f.rooms]), rect), rect)
        yield save(im, out, f"floor-{i:02}", caption)


def shape(data, outlines, out):
    sections = [(*row["z"], prepare.polygon(row)) for row in outlines]
    all_bands = sections + data.bands
    cuts = sorted({v for low, high, _ in all_bands for v in (low, high)})
    bounds = sh.total_bounds([p for _, _, p in all_bands])
    cols = round(math.sqrt(len(cuts)-1))
    rows = math.ceil((len(cuts)-1)/cols)
    w, h = 1792//cols, 1740//rows
    im = Image.new("RGB", (cols*w, rows*h+55), "#edf2f6")
    d = ImageDraw.Draw(im)
    txt(d, (18, 26), "蓝线是网格截面", 22, BLUE)
    txt(d, (220, 26), "红线是稿子外形", 22, RED)
    txt(d, (450, 26), "各格比例相同，标高用米")
    for i, (low, high) in enumerate(zip(cuts, cuts[1:])):
        x, y = i%cols*w, i//cols*h+55
        d.rectangle((x+2, y+2, x+w-2, y+h-2), "white")
        txt(d, (x+w/2, y+18), f"{low:g}–{high:g}", 18, INK, "mm")
        proj = project(bounds, (x+8, y+36, x+w-8, y+h-8))
        for bands, color, width in [(sections, BLUE, 5), (data.bands, RED, 2)]:
            for a, b, p in bands:
                if a <= low < b:
                    outline(d, p, proj, color, width)
    return save(im, out, "shape", "外形 · 蓝线网格，红线稿子")


def elevation(data, bounds, path, name, out):
    side = name[0]
    with Image.open(path) as src:
        pic = src.convert("RGB")
    _, axis, _, scale, pixel = prepare.camera(bounds, name, max(pic.size))
    visible = [o for o in data.ops if o.normal @ prepare.SIDES[name][:2] > .2]

    def overlay(im, x, y, k, width):
        d = ImageDraw.Draw(im)
        for o in visible:
            pts = points([((u-x)*k, (v-y)*k) for u, v in (pixel(p[axis], p[2]) for p in o.v)])
            d.line(pts + pts[:1], COLORS[o.kind], width, joint="curve")

    ground = next((f for f in data.floors if "G" in f.names),
                  next((f for f in data.floors if f.z+f.h > 0), data.floors[0]))
    top = ground.z + ground.h + 1
    height = math.ceil(top*30)
    width = math.ceil((bounds[1][axis]-bounds[0][axis])*30)
    chunks = math.ceil(width/1740)
    span = math.ceil(width/chunks)
    canvas = Image.new("RGB", (max(420, span+40), chunks*(2*height+110)), INK)
    d = ImageDraw.Draw(canvas)
    left, y = pixel(bounds[int(side in "NW")][axis], top)
    for i in range(chunks):
        x = left + i*span*scale/30
        base = i*(2*height+110)
        size = min(span, width-i*span), height
        crop = pic.transform(size, Image.Transform.AFFINE, (scale/30, 0, x, 0, scale/30, y),
                             Image.Resampling.BILINEAR, fillcolor=INK)
        segment = f" · 第 {i+1}/{chunks} 段" if chunks > 1 else ""
        txt(d, (20, base+22), f"{side} 首层原图{segment}", 19, "white")
        canvas.paste(crop, (20, base+45))
        overlay(crop, x, y, 30/scale, 3)
        txt(d, (20, base+height+65), "叠图 · 黄门  橙敞口  红窗  蓝玻璃", 18, "white")
        canvas.paste(crop, (20, base+height+85))
    first = save(canvas, out, "ground-"+side, "首层 · "+check.SIDE[name]+"面")

    k = min(1, 1600/pic.width, 1680/pic.height)
    w, h = [round(v*k) for v in pic.size]
    full = pic.resize((w, h))
    board = Image.new("RGB", (w+188, h+54), INK)
    d = ImageDraw.Draw(board)
    txt(d, (16, 26), f"{side} 全高 · 白线是层底（米）", 21, "white")
    for f in data.floors:
        y = pixel(0, f.z)[1]*k
        if 0 <= y < h:
            ImageDraw.Draw(full, "RGBA").line((0, y, w, y), (255, 255, 255, 190))
            txt(d, (174, 54+y), f"{f.name}   {f.z:.2f}", 16, "white", "rm")
    overlay(full, 0, 0, k, 2)
    board.paste(full, (188, 54))
    return first, save(board, out, "facade-"+side, "全高 · "+check.SIDE[name]+"面")


PREFIX={'loading':'j','open':'o','void':'o','shutter':'j','louver':'l','door':'d','window':'w','glazing':'w','curtain':'c'}
COLORS.update(loading='#956126',open='#ed6512',shutter='#956126',curtain='#008b99')
LEGEND='红实线=实墙；青虚线=虚边界；o橙虚线敞口 j棕卷帘/装卸口 l紫百叶 d黄门 w蓝窗 c青幕墙；斜线=不透明层间带 h=遮挡'

def dashed(d,pts,color,width=2):
    for a,b in zip(pts,pts[1:]):
        a,b=np.array(a),np.array(b);n=max(1,int(np.linalg.norm(b-a)/7))
        for i in range(0,n,2):d.line(points([a+(b-a)*i/n,a+(b-a)*min(i+1,n)/n]),color,width)

def enrich(data,product,materials,sources=None):
    sources=sources or {}
    from types import SimpleNamespace as R
    data.product=product;data.materials=materials
    data.regions={r['id']:(r,f) for f in product['faces'] for r in f['regions']}
    data.shades=product.get('shades',[])
    opaque={e['id'] for e in materials.get('entries',[]) if e.get('category')=='glass_opaque'}
    data.patches=[p for p in materials.get('patches',[]) if p.get('slot')=='exterior']
    curtain_regions={p['region'] for p in data.patches if p['entry'] in opaque}
    opaque_regions=curtain_regions|{rid for rid,v in materials.get('regions',{}).items() if v.get('exterior') in opaque}
    originals={v['id']:v for v in product['openings']}
    curtain_origins={v.get('origin') for v in product['openings'] if v.get('origin') and sources.get(v['id'])=='curtain'}
    for o in data.ops:
        raw=next(v for v in product['openings'] if v['id']==o.ident)
        o.kind=sources.get(o.ident,'open' if o.actual_kind=='void' else o.actual_kind)
        if o.ident not in sources and o.actual_kind=='window' and raw.get('origin') in curtain_origins:o.kind='curtain'
        o.origin=raw.get('origin');o.has_band=bool(set(raw['regions'])&opaque_regions or raw.get('origin') in curtain_origins)
        f=max((f for f in data.floors if f.z<=o.z+.01),key=lambda f:f.z,default=data.floors[0])
        o.level_z=f.z;o.level_names=f.names;o.bottom=round(o.z-f.z,2);o.upper=round(o.z+o.h-f.z,2)
        if o.bottom<=.05 and o.upper>=f.h-.05:o.has_band=False
        o.axis=int(abs(o.normal[0])>abs(o.normal[1]))
        o.actual_kind=o.kind
    opening_vertices=[]
    for opening in product['openings']:
        v=np.array(opening['polygon']['outer']);opening_vertices.append((opening,v,float(v[:,2].min()),float(v[:,2].max())))
    for f in data.floors:
        f.virtual=[];f.links=[];f.data=data
        for rid,(r,face) in data.regions.items():
            if face['kind']!='wall' or not r.get('open'):continue
            v=np.array(r.get('polygon',face['polygon'])['outer'])
            if v[:,2].min()<=f.z+.01 and v[:,2].max()>f.z+.01:
                xy=np.unique(v[:,:2],axis=0)
                if len(xy)>=2:f.virtual.append(sh.LineString(xy))
        for o,v,low,high in opening_vertices:
            if not (low<f.z+f.h-.01 and high>f.z+.01):continue
            xy=v[:,:2];axis=np.ptp(xy,axis=0).argmax();line=xy[[xy[:,axis].argmin(),xy[:,axis].argmax()]]
            pair=list(dict.fromkeys(data.regions[r][1].get('space') for r in o['regions'] if r in data.regions))
            pair=[s for s in pair if s];virtual=any(data.regions[r][0].get('open') for r in o['regions'] if r in data.regions)
            f.links.append(R(ident=o['id'],kind=sources.get(o['id'],'open' if o['kind']=='void' else o['kind']),line=line,pair=pair,virtual=virtual))
        for rid,(region,face) in data.regions.items():
            if face['kind']!='wall' or region.get('boundary')!='outdoor' or not region.get('open'):continue
            v=np.array(region.get('polygon',face['polygon'])['outer'])
            if not (v[:,2].min()<f.z+f.h-.01 and v[:,2].max()>f.z+.01):continue
            xy=v[:,:2];axis=np.ptp(xy,axis=0).argmax();line=xy[[xy[:,axis].argmin(),xy[:,axis].argmax()]]
            if np.linalg.norm(line[1]-line[0])<.01:continue
            if any(o.pair==[face['space']] and sh.LineString(o.line).buffer(.003).covers(sh.LineString(line)) for o in f.links):continue
            f.links.append(R(ident=rid,kind='open',line=line,pair=[face['space']],virtual=True))
    return data

def boundaries(d,f,proj,color=RED):
    walls=sh.union_all([r.p.boundary for r in f.rooms])
    virtual=sh.union_all(getattr(f,'virtual',[]))
    if not virtual.is_empty:walls=walls.difference(virtual.buffer(.003))
    for line in sh.get_parts(walls):
        if hasattr(line,'coords'):d.line(points(proj(line.coords)),color,2)
    for line in sh.get_parts(virtual):
        if hasattr(line,'coords'):dashed(d,points(proj(line.coords)),'#008b99',3)

def plan_links(d,f,proj):
    for o in getattr(f,'links',[]):
        if o.kind not in ('door','open','shutter','loading','louver'):continue
        pts=points(proj(o.line));color=COLORS.get(o.kind,INK)
        if o.virtual or o.kind=='open':dashed(d,pts,color,4)
        else:d.line(pts,color,4)


def plan_rows(f):
    rows=[];names={r.ident:'r'+str(i) for i,r in enumerate(f.rooms,1)}
    adjacent=defaultdict(set)
    for region,face in f.data.regions.values():
        other=f.data.regions.get(region.get('adjacent'))
        if region.get('open') and other:
            a,b=face.get('space'),other[1].get('space')
            if a in names and b in names:adjacent[a].add(names[b])
    for i,r in enumerate(f.rooms,1):
        x,y,X,Y=r.p.bounds;doors=[];outside=[]
        for o in f.links:
            if r.ident not in o.pair or o.kind not in ('door','open','shutter','loading'):continue
            if len(o.pair)==1:
                outside.append(ZH.get(o.kind,o.kind)+f' {np.linalg.norm(o.line[1]-o.line[0]):.1f}米');continue
            dest='、'.join(names.get(n,n) for n in o.pair if n!=r.ident) or '室外'
            tag='（虚）' if o.virtual else '' if o.kind=='door' else '（'+ZH.get(o.kind,o.kind)+'）'
            doors.append(dest+tag)
        rows.append(f'r{i} {r.label} {r.p.area:.1f}㎡ {X-x:.1f}×{Y-y:.1f}米；门：'+('、'.join(dict.fromkeys(doors)) or '无')+('；对外：'+'、'.join(dict.fromkeys(outside)) if outside else '')+'；虚边界：'+('、'.join(sorted(adjacent[r.ident],key=lambda s:int(s[1:]))) or '无'))
    return rows

def shade_rows(data,side=None,boxes=None,pixel=None,axis=None):
    rows=[];facades={v['id']:v for v in data.product['facades']}
    for h in data.shades:
        if side and h.get('on') in facades:
            a,b=np.array(facades[h['on']]['baseline']);n=np.array([b[1]-a[1],a[0]-b[0]])
            direction=next(v for k,v in prepare.SIDES.items() if k.startswith(side))
            if n@direction[:2]<=0:continue
        v=np.array(h['polygon']['outer']);a=v.min(0);b=v.max(0)
        if boxes:
            uv=np.array([pixel(p[axis],p[2]) for p in v]);u,w=uv.min(0),uv.max(0)
            if not any(min(w[0],X)>max(u[0],x) and min(w[1],Y)>max(u[1],y) for x,y,X,Y in boxes):continue
        dim=axis if axis is not None else int(np.ptp(v[:,1])>np.ptp(v[:,0]))
        rows.append(f"{h['id'].lower()} {ZH.get(h['kind'],h['kind'])} {a[dim]:.1f}–{b[dim]:.1f}米，标高{a[2]:.1f}–{b[2]:.1f}")
    return rows

def facade_extras(im,data,pixel,axis,box,normal):
    pen=ImageDraw.Draw(im,'RGBA')
    for patch in data.patches:
        region,face=data.regions[patch['region']]
        if region.get('boundary')!='outdoor':continue
        v=np.array(patch['polygon']['outer']);pts=points([(pixel(p[axis],p[2])[0]-box[0],pixel(p[axis],p[2])[1]-box[1]) for p in v])
        # Only patches on the facing plane, never the return wall.
        raw=np.array(face['polygon']['outer']);n=np.cross(raw[1]-raw[0],raw[-1]-raw[0])[:2]
        if np.linalg.norm(n)<1e-7 or n@normal<=0:continue
        pen.polygon(pts,fill=(65,65,100,75),outline=(70,65,95,180))
        bounds=np.array(pts);a,b=bounds.min(0);A,B=bounds.max(0)
        # Clip hatching to the actual patch, including holes.
        l,t=max(0,int(a)),max(0,int(b));r,bot=min(im.width,int(A)+1),min(im.height,int(B)+1)
        if r>l and bot>t:
            mask=Image.new('L',(r-l,bot-t));mp=ImageDraw.Draw(mask)
            mp.polygon([(u-l,v-t) for u,v in pts],fill=100)
            for hole in patch['polygon'].get('holes',[]):
                hp=[(pixel(p[axis],p[2])[0]-box[0]-l,pixel(p[axis],p[2])[1]-box[1]-t) for p in hole];mp.polygon(hp,fill=0)
            tile=im.crop((l,t,r,bot));tp=ImageDraw.Draw(tile)
            for u in range(-(bot-t),r-l,10):tp.line((u,0,u+bot-t,bot-t),'#46415f',1)
            im.paste(tile,(l,t),mask)
    facades={f['id']:f for f in data.product['facades']}
    for h in data.shades:
        host=facades.get(h.get('on'))
        if host:
            a,b=np.array(host['baseline']);n=np.array([b[1]-a[1],a[0]-b[0]])
            if n@normal<=0:continue
        v=np.array(h['polygon']['outer']);pts=points([(pixel(p[axis],p[2])[0]-box[0],pixel(p[axis],p[2])[1]-box[1]) for p in v])
        pen.line(pts+pts[:1],fill=(170,50,80,210),width=2)
        if pts and 0<=pts[0][0]<im.width and 0<=pts[0][1]<im.height:txt(pen,pts[0],h['id'].lower(),12,'#99334e',stroke=1)


ZH={'loading':'装卸口（可带卷帘）','door':'门','open':'敞口','void':'敞口','shutter':'卷帘','louver':'百叶','screen':'围屏','rail':'栏杆','canopy':'雨篷','parapet':'女儿墙','slab':'挑板','terrace':'露台','equipment':'设备','plant':'设备','green':'绿化','roof':'屋面','service':'设备','walkable':'可上人'}

from functools import lru_cache

@lru_cache(maxsize=64)
def legend_lines(width,size):
    remaining=LEGEND;lines=[];face=font(size)
    while remaining:
        lo,hi=1,len(remaining)
        while lo<hi:
            mid=(lo+hi+1)//2
            if face.getlength(remaining[:mid])<=width:lo=mid
            else:hi=mid-1
        lines.append(remaining[:lo]);remaining=remaining[lo:]
    return tuple(lines)

def legend(d,pos,width,size=13):
    x,y=pos
    for line in legend_lines(width,size):
        txt(d,(x,y),line,size);y+=size+5


def roof_rows(data):
    from collections import defaultdict
    groups=defaultdict(list)
    for row in data.product.get('roof_areas',[]):
        for rid in row['regions']:
            if rid not in data.regions:continue
            region,face=data.regions[rid];poly=region.get('polygon',face['polygon']);v=np.array(poly['outer'])
            p=sh.Polygon(v[:,:2],[np.array(h)[:,:2] for h in poly.get('holes',[])])
            groups[round(float(v[:,2].mean()),1),ZH.get(row['use'],row['use'])].append(p)
    lines=[]
    for (z,use),ps in sorted(groups.items()):
        lines.append(f'标高{z:.1f}屋面：{use} {len(ps)}块 {sh.union_all(ps).area:.0f}㎡')
    return lines


def opening_sources(product,raw,draft):
    """Match published cuts to their containing source aperture; never draw source geometry."""
    import re
    from collections import defaultdict
    groups=defaultdict(list)
    for row in raw:
        if not row.get('exterior'):continue
        v=np.asarray(row['vertices']);axis=int(np.ptp(v[:,:2],axis=0).argmax())
        p=sh.Polygon(v[:,[axis,2]])
        if p.area>1e-8:groups[axis].append((p.buffer(.002),float(v[:,1-axis].mean()),row))
    trees={a:sh.STRtree([p for p,_,_ in rows]) for a,rows in groups.items()}
    result={}
    for o in product['openings']:
        v=np.asarray(o['polygon']['outer']);axis=int(np.ptp(v[:,:2],axis=0).argmax());p=sh.Polygon(v[:,[axis,2]])
        if axis not in trees or p.area<1e-8:continue
        hits=[groups[axis][int(i)] for i in trees[axis].query(p)]
        hits=[r for q,plane,r in hits if abs(plane-v[:,1-axis].mean())<.005 and q.covers(p)]
        if not hits:continue
        row=min(hits,key=lambda r:sh.Polygon(np.array(r['vertices'])[:,[axis,2]]).area)
        kind='open' if row['kind']=='void' else row['kind']
        for ref in row.get('source_refs',[]):
            m=re.match(r'(?:mesh|inference): (South|North|East|West) (\S+)',ref)
            if not m:continue
            side,key=m.groups();rules=draft.get('facades',{}).get(side[0],[]);rule=None
            index=re.fullmatch(side[0]+r'\[(\d+)\]',key)
            if index and int(index[1])<len(rules):rule=rules[int(index[1])]
            else:rule=next((r for r in rules if isinstance(r,dict) and key in ([r.get('use')] if isinstance(r.get('use'),str) else r.get('use',[]))),None)
            if rule:
                kind=rule.get('as') or next((k for k in ('window','curtain','door','loading','open','louver') if k in rule),kind)
                break
        if 'louver' in (kind,row['kind']):kind='open' if row['kind']=='void' else row['kind']
        if 'door' in (kind,row['kind']) and kind!=row['kind']:kind='open' if row['kind']=='void' else row['kind']
        if kind in ('open','void') and row.get('purpose')=='装卸':kind='loading'
        if kind=='window' and any('spandrel' in s or '按横梃量得' in s for s in row.get('assumptions',[])):kind='curtain'
        if kind not in ('window','curtain','door','loading','open','void','louver','shutter'):kind=row['kind']
        result[o['id']]=kind
    return result
