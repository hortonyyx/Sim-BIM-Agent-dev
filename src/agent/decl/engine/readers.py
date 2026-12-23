"""Local question assets and the external JSON file protocol."""
import hashlib
import json
import os
import re
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ENGINE = Path(__file__).resolve().parent
SIDES = dict(S='South', N='North', W='West', E='East')

def read(path):
    return json.loads(Path(path).read_text('utf-8-sig'))

def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.part')
    text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    settle(lambda: (temp.write_text(text, 'utf-8'), temp.replace(path)))

def settle(step):
    """Windows refuses a fresh file while a scanner holds it; wait a moment instead of losing the building."""
    for delay in (.05, .3, 2, None):
        try:
            return step()
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)

def local(path):
    return Path(path).resolve()

def parse(text):
    """Accept a JSON value or one fenced value, without executing generated code."""
    text = text.strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    for match in re.finditer(r'[\[{]', text):
        try:
            result, _ = decoder.raw_decode(text[match.start():])
            return result
        except ValueError:
            continue
    raise ValueError('答案没有可解析 JSON')

def plan_key(drawing):
    return 'p_' + re.sub(r'[^a-zA-Z0-9_]', '_', drawing)

def montage(paths, target, width=2100):
    paths = [Path(p) for p in paths if Path(p).is_file()]
    if not paths:
        return None
    parts = []
    col = width // min(2, len(paths))
    for path in paths:
        with Image.open(path) as im:
            im = im.convert('RGB')
            im.thumbnail((col, 1600))
            tile = Image.new('RGB', (col, im.height + 28), 'white')
            tile.paste(im, ((col-im.width)//2, 28))
            ImageDraw.Draw(tile).text((8, 5), path.stem, fill='black')
            parts.append(tile)
    heights = [max(x.height for x in parts[i:i+2]) for i in range(0, len(parts), 2)]
    canvas = Image.new('RGB', (width, sum(heights)), 'white')
    y = 0
    for i, height in zip(range(0, len(parts), 2), heights):
        for j, part in enumerate(parts[i:i+2]):
            canvas.paste(part, (j*col, y))
        y += height
    canvas.save(target, quality=90)
    return target

def assets(ws, core_span=None):
    """Prepare alternative views, using product crops, never reference declarations."""
    import paper
    import prepare
    ws = local(ws)
    pk = read(ws/'pack/pack.json')
    folder = ws/'read/assets'
    folder.mkdir(parents=True, exist_ok=True)
    drawings = pk.get('drawings', [])
    index = {}
    changed = False
    for d in drawings:
        did = d['id']
        clean = ws/'pack'/d['file']
        annotated = ws/'pack'/f'{did}-1.jpg'
        title = ws/'pack'/pk.get('reading', {}).get(d['image'], {}).get('title', '')
        with Image.open(clean) as im:
            im.load()
            if 'rails' not in d and 'bbox_px' in d:
                import blocks
                d['rails'] = [[int(axis), *map(float, np.round(values, 2))]
                              for axis, *values in blocks.lines(paper.frame(d), im, d)[0]]
                changed = True
            zooms = paper.zooms(im, d, side=core_span) if core_span is not None else []
            if not zooms:
                zooms = [dict(box=d.get('focus', paper.frame(d)['box']))]
            crops = []
            for n, z in enumerate(zooms if core_span is not None else []):
                path = folder/f'{did}-core-{core_span:g}-{n}.jpg'
                if not path.exists():
                    prepare.plot(im, paper.frame(d), z['box'], limit=1590).save(path, quality=91)
                crops.append(dict(file=path, box=z['box']))
        index[did] = dict(clean=clean, annotated=annotated if annotated.is_file() else clean,
                          title=title if title.is_file() else None, crops=crops)
    if changed:
        write(ws/'pack/pack.json', pk)
    face = montage([ws/'pack'/f'{v}.jpg' for v in SIDES.values()], folder/'elevations.jpg')
    title_paths=[]
    for reading in pk.get('reading',{}).values():
        for field in ('title','table'):
            candidate=ws/'pack'/str(reading.get(field)or'')
            if candidate.is_file()and candidate not in title_paths:title_paths.append(candidate)
    titles = montage(title_paths, folder/'titles.jpg')
    # A second facade view keeps the original texture and enlarges the street frontage.
    grounds = {}
    for side, name in SIDES.items():
        grounds[side] = montage(sorted((ws/'pack').glob(f'ground-{name}-*.jpg')), folder/f'{side}-ground.jpg')
    orientation = montage([p for p in grounds.values() if p], folder/'orientation.jpg', width=2400)
    return pk, index, dict(elevations=face, titles=titles, ground=grounds, orientation=orientation)

def candidate_summary(rows, side):
    """Keep every candidate ID and ground box, omit compiler tessellation detail."""
    selected=[r for r in rows if r.get('side')==side]
    bands=[];walls=[];boxes={}
    for row in selected:
        rid=row['id']
        if row.get('kind')=='facet':
            walls.append([rid,row.get('wall'),row.get('z'),row.get('solid'),row.get('angled')])
        else:
            bands.append([rid,row.get('kind'),row.get('extent',[row.get('start'),row.get('stop')]),row.get('z'),
                          [row.get(k)for k in ('width','pitch','count')],
                          [row.get(k)for k in ('repeat','rise')],
                          [row.get(k)for k in ('sill','head')],row.get('uncertain'),row.get('why','')])
        detail=row.get('boxes',[])
        # The full repeat geometry stays in pack and is used unchanged at landing.
        # All street openings are retained individually, including mixed-use groups.
        if row.get('kind')=='window':detail=detail[:3]
        if detail:
            boxes[rid]=[[b.get('kind'),b.get('x'),b.get('z'),b.get('default'),b.get('parent')]for b in detail]
    return dict(band_columns=['id','kind','horizontal_extent','z','width_pitch_count','repeat_rise','sill_head','uncertain','why'],
                bands=bands,wall_columns=['id','XY_wall','z','solid_candidate','angled'],walls=walls,
                box_columns=['kind','horizontal_extent','z','default_candidate','parent'],boxes=boxes,
                note='仅用于看图核候选的范围和节奏；各ID的完整几何仍由原pack落地。solid/default也只是候选提示。')

def emit(ws, job, max_tokens=12000, stage='read'):
    """Snapshot assets and assign a path-independent, inspectable question ID."""
    job = dict(job)
    import reading_records
    job = reading_records.add_context(ws, job)
    snapshots = []
    folder = ws/'read/assets'
    folder.mkdir(parents=True, exist_ok=True)
    for name in job['images']:
        source = (ws/name).resolve(strict=True)
        if not source.is_relative_to(ws):
            raise ValueError('图片越界')
        if source.suffix.lower() not in ('.jpg', '.png', '.webp') or source.stat().st_size >= 8*1024*1024:
            raise ValueError('图片超出请求规格：'+str(source))
        data = source.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        target = folder/(digest+source.suffix.lower())
        if not target.exists():
            temporary = folder/(digest+'.'+str(os.getpid())+'.part')
            settle(lambda: (temporary.write_bytes(data), temporary.replace(target)))
        relative = target.relative_to(ws).as_posix()
        snapshots.append(relative)
    job.update(images=snapshots, max_tokens=max_tokens)
    identity = {k:v for k,v in job.items() if k not in ('id', 'request')}
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    label = re.sub(r'[^A-Za-z0-9_.-]', '-', job['kind']+'-'+str(job['target']))[:36]
    job['id'] = f'{label}-{stage}-r{job.get("variant", 0)+1}-{digest}'
    if len(job['id']) > 80:
        raise ValueError('题号过长')
    return job

def collect(ws, manifest):
    result, missing = [], []
    for job in manifest['jobs']:
        answer = ws/'read/answers'/(job['id']+'.json')
        if not answer.exists():
            missing.append(job['id']); continue
        try:
            raw = read(answer)
        except (OSError,ValueError):
            raw = dict(error='答卷文件无法解析', text='')
        row = dict(job=job, answer=answer.relative_to(ws).as_posix(), raw=raw)
        try:
            if not isinstance(raw, dict):
                raise ValueError('答卷应为对象')
            if raw.get('error'):
                raise ValueError(str(raw['error']))
            row['value'] = parse(raw.get('text', ''))
        except (ValueError, TypeError, AttributeError) as exc:
            row['error'] = str(exc)
        result.append(row)
    return result, missing
