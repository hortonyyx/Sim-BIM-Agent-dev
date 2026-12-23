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
COLORS = {"window": RED, "glazing": "#138cff", "door": "#ffe527", "void": "#ff991c", "louver": "#b142f5"}
FILL = {"office.general": "c7e3f9", "retail.general": "ffdb99", "stair.general": "e6aa98",
        "shaft.general": "b5abd9", "shaft.lift": "9fabd5", "circulation.lobby": "b5e4da",
        "service.toilet": "8bd5e2", "parking.general": "c5cdd6", "plant.general": "d6c5ad",
        "circulation.general": "e2efd1", "industrial.general": "c7e3f9", "storage.general": "ccd4a4"}


def txt(d, pos, text, size=20, color=INK, anchor="lm", stroke=0):
    d.text(pos, text, fill=color, font=font(size), anchor=anchor, stroke_width=stroke, stroke_fill="white")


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
    for q in f.rooms:
        outline(d, q.p, proj, RED if plan else "#416076", 2 if plan else 1)
    for door in f.doors:
        line = points(proj(door))
        d.line(line, INK, 7 if plan else 5)
        d.line(line, "#ffdf11", 4 if plan else 3)

    # 小间先放字，放不下时用引线移到邻近空白处。
    used = []
    size = 21 if plan else 20
    offsets = [(0, -1), (0, 1), (-1, 0), (1, 0), (-1, -1), (1, 1), (1, -1), (-1, 1)]
    for q in sorted(f.rooms, key=lambda q: q.p.area):
        p = q.p
        label = q.label if plan else f"{q.label} {p.area:.1f}"
        w = font(size).getlength(label)/2 + 2
        anchor = sh.maximum_inscribed_circle(p, tolerance=.18) if p.area > 20 else p.representative_point()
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
