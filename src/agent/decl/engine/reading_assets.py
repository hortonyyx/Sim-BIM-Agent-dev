"""Local image preparation; emitted questions snapshot these pixels."""
import hashlib
import math
from pathlib import Path
import re

import numpy as np
from PIL import Image, ImageDraw
from scipy.optimize import linear_sum_assignment
import shapely as sh

import readers as R
import merge as M
import paper
import prepare
import reading_common as C


def upper_elevation(ws, pk, side):
    """Clean texture with metre rulers only; no candidate outlines or IDs."""
    path = ws/'read/assets'/f'upper-clean-{side}.jpg'
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        bounds = np.array(pk['bounds'], float)
        # Keep a constant physical resolution so a tall wall still has
        # countable windows. The emitted snapshot never gets thumbnailed.
        axis = int(side in 'EW')
        limit = max(1800, math.ceil(max((bounds[1]-bounds[0])[[axis, 2]])*28)+88)
        raster = ws/'pack'/(R.SIDES[side]+'.webp')
        if raster.exists():
            with Image.open(raster) as source:
                raw = source.convert('RGB')
        else:
            raw = prepare.render(C.mesh_at(pk['mesh_path']), pk['mesh_frame'], bounds,
                                 R.SIDES[side], ws/'read/assets', limit=limit)
        prepare.ruler(raw, bounds, R.SIDES[side]).save(path, quality=96)
    return path


def warm_upper(ws, profile):
    if '"parts"' not in profile['prompts']['upper']: return
    pk = R.read(ws/'pack/pack.json')
    for side,name in R.SIDES.items():
        if (ws/'pack'/(name+'.jpg')).exists(): upper_elevation(ws,pk,side)


def annotated_plan(ws,d,rooms):
    target=ws/'read/assets'/f"{d['id']}-known-core.jpg"
    with Image.open(ws/'pack'/d['file'])as im:
        im=im.convert('RGB');draw=ImageDraw.Draw(im);mat=np.linalg.inv(paper.matrix(paper.frame(d)))
        for r in rooms:
            b=r['box'];p=paper.project(mat,[[b[0],b[3]],[b[2],b[1]]]);draw.rectangle([*p[0],*p[1]],outline='red',width=3);draw.text(p[0],r['role'],font=C.FONT,fill='red')
        im.thumbnail((2100,2100));im.save(target,quality=93)
    return target


def facts_images(ws, pk, source, drawings):
    info = pk.get('reading', {}).get(source, {})
    folder = ws/'read/assets'
    overview = ws/'pack'/drawings[0]['file'] if drawings else None
    images = []
    if overview:
        with Image.open(overview) as im:
            thumb = im.convert('RGB')
            thumb.thumbnail((1500, 1500))
            path = folder/(drawings[0]['id']+'-facts-overview.jpg')
            thumb.save(path, quality=94)
            images.append(path)
    # Existing preparation crops keep the original pixels. Enlarge individual
    # text strips rather than shrinking a page-wide collage into one image.
    for key in ('title', 'inset', 'table'):
        path = ws/'pack'/str(info.get(key) or '')
        if not path.is_file():
            continue
        with Image.open(path) as im:
            im = im.convert('RGB')
            width = min(2400, max(1200, im.width))
            im = im.resize((width, round(im.height*width/im.width)))
            # Split large title sheets with overlap so print stays readable.
            height = min(1500, im.height)
            for n, y in enumerate(range(0, im.height, max(1, height-120))):
                if y and y+120 >= im.height:
                    break
                tile = im.crop((0, y, im.width, min(im.height, y+height)))
                target = folder/(Path(str(info[key])).stem+f'-read-{n}.jpg')
                tile.save(target, quality=94)
                images.append(target)
    return images


def layer_gallery(ws, pk, candidates):
    stamp = hashlib.sha256(C.compact(candidates).encode()).hexdigest()[:10]
    top = min(pk['bounds'][1][2], max(15, pk['bounds'][1][2]*.22))
    bounds = np.array(pk['bounds'], float)
    bounds[:, 2] = [max(0, pk['bounds'][0][2]), top]
    raw_path = ws/'read/assets/layer-lower-original.jpg'
    if not raw_path.exists():
        raw = prepare.render(C.mesh_at(pk['mesh_path']), pk['mesh_frame'], bounds,
                             'South', ws/'read/assets', limit=1500)
        prepare.ruler(raw, bounds, 'South').save(raw_path, quality=94)
    upper = np.array(pk['bounds'], float)
    upper[:, 2] = [max(pk['bounds'][0][2], pk['bounds'][1][2]*.74), pk['bounds'][1][2]]
    upper_path = ws/'read/assets/layer-upper-original.jpg'
    if not upper_path.exists():
        raw = prepare.render(C.mesh_at(pk['mesh_path']), pk['mesh_frame'], upper,
                             'South', ws/'read/assets', limit=1500)
        prepare.ruler(raw, upper, 'South').save(upper_path, quality=94)
    with Image.open(upper_path) as top_original:
        upper_rgb = top_original.convert('RGB')
    paths = []
    with Image.open(raw_path) as original:
        _, _, _, _, pixel = prepare.camera(bounds, 'South', max(original.size))
        for choice in candidates:
            im = original.convert('RGB')
            draw = ImageDraw.Draw(im)
            draw.rectangle((0, 0, 250, 35), fill='white')
            count = sum(not r['id'].startswith(('R', 'PH')) for r in choice['levels'])
            draw.text((10, 5), f'{choice["choice"]}  {count} levels', fill='black', font=C.FONT)
            for name, z, h in C.compressed_levels(choice['levels']):
                if bounds[0, 2] <= z <= top:
                    _, y = pixel(0, z)
                    draw.line((44, y, im.width-44, y), fill='red', width=2)
                    draw.text((im.width-130, y-25), name, fill='red', font=C.FONT)
            cap = upper_rgb.copy()
            cap_draw = ImageDraw.Draw(cap)
            _, _, _, _, top_pixel = prepare.camera(upper, 'South', max(cap.size))
            for name, z, h in C.compressed_levels(choice['levels']):
                if upper[0, 2] <= z <= upper[1, 2]:
                    _, y = top_pixel(0, z)
                    cap_draw.line((44, y, cap.width-44, y), fill='red', width=2)
                    cap_draw.text((cap.width-130, y-25), name, fill='red', font=C.FONT)
            combined = Image.new('RGB', (max(im.width, cap.width), im.height+cap.height), 'white')
            combined.paste(im, (0, 0))
            combined.paste(cap, (0, im.height))
            im = combined
            target = ws/'read/assets'/f'layer-lower-{stamp}-{choice["choice"]}.jpg'
            im.save(target, quality=94)
            paths.append(target)
    return R.montage(paths, ws/'read/assets'/f'layer-options-{stamp}.jpg', 2800)


def projected(d, up, rooms):
    c = next(c for c in d['candidates'] if not c.get('mirror') and paper.up(c) == up)
    matrix = paper.matrix(c) @ np.linalg.inv(paper.matrix(paper.frame(d)))
    return [(r['role'], paper.geometry(matrix, sh.box(*r['box']))) for r in rooms]


def alignment_options(ws, pk, d, resolved):
    base = next(x for x in pk['drawings'] if x['id'] == resolved['base'])
    anchor = projected(base, resolved['ups'][base['id']], resolved['cores'][base['id']])
    options = []
    for option in C.options(d, pk, ws):
        parts = projected(d, option['up'], resolved['cores'][d['id']])
        costs = np.array([[M.iou(a.bounds, b.bounds) if role == other else 0
                           for other, b in parts] for role, a in anchor])
        score = 0
        if costs.size:
            i, j = linear_sum_assignment(-costs)
            score = float(costs[i, j].sum())/max(1, min(len(anchor), len(parts)))
        options.append(dict(option, score=round(score, 5)))
    # High-confidence ink correlations can bridge a different ground layout to
    # a group of nearly identical standard plans. Do not discard that evidence
    # by independently comparing every plan only with the ground-floor boxes.
    expected = []
    directions = 'NESW'
    for hint in pk.get('core_angles', []):
        match = re.match(r'(\S+) 与 (\S+) 差 (\d+) 度', hint)
        if not match:
            continue
        later, earlier, angle = match.groups()
        shift = int(angle)//90
        if d['id'] == later and earlier in resolved['ups']:
            expected.append(directions[(directions.index(resolved['ups'][earlier])-shift)%4])
        elif d['id'] == earlier and later in resolved['ups']:
            expected.append(directions[(directions.index(resolved['ups'][later])+shift)%4])
    for option in options:
        option['ink_support'] = expected.count(option['up'])
    options.sort(key=lambda o: (-o['ink_support'], -o['score']))
    for n, o in enumerate(options):
        o['choice'] = 'ABCD'[n]
    return options


def alignment_gallery(ws, pk, d, resolved, opts):
    base = next(x for x in pk['drawings'] if x['id'] == resolved['base'])
    anchor = projected(base, resolved['ups'][base['id']], resolved['cores'][base['id']])
    stamp = hashlib.sha256(C.compact(dict(options=opts, cores=resolved['cores'], base=resolved['base'],
                                        base_up=resolved['ups'][base['id']])).encode()).hexdigest()[:10]
    low = np.array(pk['bounds'][0][:2])-1
    high = np.array(pk['bounds'][1][:2])+1
    scale = 900/max(high-low)
    def uv(xy):
        x, y = (np.asarray(xy)-low)*scale
        return float(x)+25, float(high[1]-low[1])*scale-float(y)+50
    tiles = []
    for option in opts:
        tile = Image.new('RGB', (1000, 1050), 'white')
        draw = ImageDraw.Draw(tile)
        draw.text((20, 10), option['choice']+'  up='+option['up'], font=C.FONT, fill='black')
        for color, drawing, up, rooms in [('blue', base, resolved['ups'][base['id']], anchor),
                                          ('red', d, option['up'], projected(d, option['up'], resolved['cores'][d['id']]))]:
            c = next(c for c in drawing['candidates'] if not c.get('mirror') and paper.up(c) == up)
            # Original drawing ink supplies context even if a core was missed.
            with Image.open(ws/'pack'/drawing['file']) as original:
                affine = np.array(c['affine'])
                # Warp pixels directly to the common world canvas.
                to_canvas = np.array([[scale, 0, 25-low[0]*scale],
                                      [0, -scale, 50+high[1]*scale], [0, 0, 1.]])
                inv = np.linalg.inv(to_canvas @ paper.matrix(c))
                warped = original.convert('L').transform(tile.size, Image.Transform.AFFINE,
                                                         tuple(inv[:2].reshape(-1)), fillcolor=255)
                ink = Image.eval(warped, lambda x: int((255-x)*.25))
                tint = Image.new('RGB', tile.size, color)
                tile.paste(tint, (0, 0), ink)
            draw = ImageDraw.Draw(tile)
            for role, poly in rooms:
                draw.line([uv(xy) for xy in poly.exterior.coords], fill=color, width=4)
                draw.text(uv(poly.centroid.coords[0]), role, fill=color)
        path = ws/'read/assets'/f'{d["id"]}-align-{stamp}-{option["choice"]}.jpg'
        tile.save(path, quality=93)
        tiles.append(path)
    if len(tiles)==1:
        return tiles[0]
    return R.montage(tiles, ws/'read/assets'/f'{d["id"]}-alignment-{stamp}.jpg', 2200)


def ground_segments(ws, pk, side, profile):
    name = R.SIDES[side]
    axis = 0 if side in ('S', 'N') else 1
    low, high = pk['bounds'][0][axis], pk['bounds'][1][axis]
    rows = [r for r in R.read(ws/'pack/rows.json') if r.get('side') == side]
    results = []
    count = max(1, math.ceil((high-low)/profile['readers']['ground']['max_segment_m']))
    for n in range(count):
            begin, end = low+(high-low)*n/count, low+(high-low)*(n+1)/count
            target = ws/'read/assets'/f'{side}-segment-{n}-raw.jpg'
            bounds = np.array(pk['bounds'], float)
            bounds[:, axis] = [begin, end]
            street = pk.get('street', {}).get(side, {}).get('z_m', 0)
            bounds[:, 2] = [max(0, street-.5), max(street+8, pk.get('ground_top', 8))]
            if not target.exists():
                mesh_path = pk.get('mesh_path')
                if not mesh_path or not Path(mesh_path).is_file():
                    raise ValueError('高清首层分段需要备料模型路径')
                original = prepare.render(C.mesh_at(mesh_path), pk['mesh_frame'], bounds,
                                          name, ws/'read/assets', limit=1800)
                prepare.ruler(original, bounds, name).save(target, quality=95)
            with Image.open(target) as original:
                im = original.convert('RGB')
            labelled = im.copy()
            draw = ImageDraw.Draw(labelled)
            _, _, _, _, pixel = prepare.camera(bounds, name, max(im.size))
            selected = []
            for row in rows:
                for box in row.get('boxes', []):
                    extent = box.get('x')
                    if not extent or extent[1] < begin or extent[0] > end:
                        continue
                    z = box.get('z', [99, 99])
                    if z[0] >= pk.get('ground_top', 8):
                        continue
                    selected.append(dict(id=row['id'], x=extent, z=z))
                    px, py = pixel(sum(extent)/2, sum(z)/2)
                    x1, y1 = pixel(extent[0], z[0])
                    x2, y2 = pixel(extent[1], z[1])
                    draw.rectangle((min(x1,x2), min(y1,y2), max(x1,x2), max(y1,y2)), outline='red', width=3)
                    draw.text((min(max(0, px), im.width-80), max(30, py)), row['id'], fill='red', font=C.FONT)
            marked = ws/'read/assets'/f'{side}-segment-{n}-candidates.jpg'
            labelled.save(marked, quality=95)
            results.append((n, begin, end, target, marked, selected))
    return results


def facade_band(ws, pk, lo, hi, tag):
    paths = []
    for side in R.SIDES:
        target = ws/'read/assets'/f'{tag}-{side}.jpg'
        if not target.exists():
            bounds = np.array(pk['bounds'], float)
            bounds[:, 2] = [lo, hi]
            raw = prepare.render(C.mesh_at(pk['mesh_path']), pk['mesh_frame'], bounds,
                                 R.SIDES[side], ws/'read/assets', limit=1500)
            prepare.ruler(raw, bounds, R.SIDES[side]).save(target, quality=94)
        paths.append(target)
    return R.montage(paths, ws/'read/assets'/f'{tag}-band.jpg', 2400)
