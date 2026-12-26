"""Pixel-only photo routing and bounded street-entry evidence.

No model transport, building names, filename hints or reference declarations.
Uncertain images keep the drawing path; uncertain observations never create doors.
"""
from collections import defaultdict
from pathlib import Path
import hashlib
import math
import re

import numpy as np
from PIL import Image, ImageOps

import readers as R


PROMPT = ('图一是用户照片，图二是四面首层向上约15米的实景立面（米尺、方位见图）。'
          '判断室外/室内；用共同特征对准一面及一段。只报照片确认的人行门、车道、铺面；玻璃不等于门。'
          '横坐标抄图二米尺，不能从照片像素换算。只认出面就填side_only，对不上填unmatched，量不准填null。'
          '上部看得清时只旁证curtain幕墙或windows墙上开窗。只输出此JSON：'
          '{"view":"outside/inside/unclear","match":"located/side_only/unmatched","side":"S/N/E/W或空",'
          '"span":[米起,米止],"evidence":"两图共同特征",'
          '"openings":[{"kind":"door/driveway/shop","from":米起,"to":米止,"height":米高,"evidence":"确认依据"}],'
          '"upper":"curtain/windows/unclear","uncertain":[]}。没有开口写[]。')
ENTRY_PROMPT = ('首层落地后没有确认的人行入口。图一为四面首层实景及米尺；其后如有首层平面、用户照片均已标明。'
                '主入口在哪一面、米尺几米到几米？须看见门或平面门符号，并用共同特征对准。玻璃不等于门；'
                '认不出就unmatched，认出面量不准就side_only和null，不猜。evidence写明依据哪张图。'
                '只输出{"view":"outside","match":"located/side_only/unmatched","side":"S/N/E/W或空",'
                '"span":[米起,米止],"evidence":"图号及共同特征",'
                '"openings":[{"kind":"door","from":米起,"to":米止,"height":米高,"evidence":"门的依据"}],'
                '"upper":"unclear","uncertain":[]}。没有把握写[]。')


def classify(image):
    """Conservative continuous-tone test, including a photograph's white border.

    Broad tone distribution plus texture/chroma distinguishes photos from ink,
    coloured fills and dark scanned paper. Mixed sheets retain their facts path.
    This is deliberately a high-precision heuristic, not semantic recognition.
    """
    im = ImageOps.exif_transpose(image).convert('RGB')
    im.thumbnail((384, 384))
    a = np.asarray(im)
    # Strip only almost wholly white margins, never an arbitrary central crop.
    mask = np.min(a, axis=2) < 242
    ys = np.flatnonzero(mask.mean(axis=1) > .02)
    xs = np.flatnonzero(mask.mean(axis=0) > .02)
    if len(xs) and len(ys):
        a = a[ys[0]:ys[-1]+1, xs[0]:xs[-1]+1]
    g = np.asarray(Image.fromarray(a).convert('L'))
    hist = np.bincount(g.ravel(), minlength=256) / g.size
    entropy = float(-(hist[hist > 0] * np.log2(hist[hist > 0])).sum())
    white = float((g > 240).mean())
    middle = float(((g > 35) & (g < 225)).mean())
    chroma = float((a.max(2).astype(int)-a.min(2) > 20).mean())
    photo = (entropy > 6.8 and white < .22 and middle > .60 and chroma > .12
             or entropy > 7.4 and white < .12 and middle > .72
             or entropy > 6.5 and white < .40 and middle > .54 and chroma > .10)
    return dict(kind='photo' if photo else 'drawing', entropy=round(entropy, 4),
                white=round(white, 4), middle=round(middle, 4), chroma=round(chroma, 4))


def is_photo(image):
    return classify(image)['kind'] == 'photo'


def sources(ws, pk):
    """Re-read actual admitted pixels, not intake flags or captions.

    Intake may discard duplicate rasters, retaining the original in image_sources.
    Sources are only taken from the pack's admitted inputs, never directory scans.
    """
    candidates = {s: ws/'pack/raw/images'/s for s in pk.get('reading', {})}
    for doc in pk.get('inputs', []):
        for name in doc.get('files', []):
            if name.startswith('raw/images/'):
                candidates.setdefault(Path(name).name, ws/'pack'/name)
    for name, path in pk.get('image_sources', {}).items():
        if not candidates.get(name, Path()).is_file():
            candidates[name] = Path(path)
    photos = []
    for source, path in candidates.items():
        if not path.is_file():
            continue
        try:
            with Image.open(path) as im:
                result = classify(im)
        except (OSError, ValueError):
            continue  # Not confidently a photo: the old drawing path remains.
        if result['kind'] == 'photo':
            photos.append(dict(id=source, path=str(path),
                               label=pk.get('captions', {}).get(source, source), classification=result))
    return photos


def snapshot(ws, photo):
    folder = ws/'read/assets'
    folder.mkdir(parents=True, exist_ok=True)
    with Image.open(photo['path']) as im:
        im = ImageOps.exif_transpose(im).convert('RGB')
        im.thumbnail((1800, 1800))
        digest = hashlib.sha256(im.tobytes()+str(im.size).encode()).hexdigest()[:20]
        target = folder/('photo-'+digest+'.jpg')
        if not target.exists():
            im.save(target, quality=95)
    return target


def gallery(ws, pk):
    import reading_assets as I
    lo = max(0, pk['bounds'][0][2])
    hi = min(pk['bounds'][1][2], max(lo+15, pk.get('ground_top', lo+4)+8))
    return I.facade_band(ws, pk, lo, hi, 'photo-ground')


def questions(ws, pk):
    photos = sources(ws, pk)
    if not photos:
        return []
    face = gallery(ws, pk)
    return [dict(kind='photo', target=p['id'], text=PROMPT, variant=0,
                 images=[snapshot(ws, p).relative_to(ws).as_posix(), face.relative_to(ws).as_posix()],
                 photo_label=p['label']) for p in photos]


def empty(reason):
    return dict(view='unclear', match='unmatched', side='', span=None, evidence='',
                openings=[], upper='unclear', uncertain=[reason])


def number(value):
    if isinstance(value, bool):
        raise ValueError('数值不能是布尔值')
    if isinstance(value, str):
        value = re.sub(r'\s*(?:米|m)\s*$', '', value.strip())
    value = float(value)
    if not math.isfinite(value):
        raise ValueError('数值须有限')
    return value


def normalize(value, pk, last=False, error=None):
    from merge import AnswerError
    if error or not isinstance(value, dict):
        if not last:
            raise AnswerError(error or '照片答案应为对象')
        return empty('照片或入口补问答卷不可用，待核对')
    v = dict(value)
    aliases = {'外景':'outside', '室外':'outside', 'exterior':'outside',
               '室内':'inside', '内景':'inside', 'interior':'inside',
               '已定位':'located', '仅方位':'side_only', '对不上':'unmatched',
               '南':'S', '北':'N', '东':'E', '西':'W'}
    for key in ('view', 'match', 'side', 'upper'):
        text = str(v.get(key, '')).strip()
        v[key] = aliases.get(text, text.upper() if key == 'side' else text.lower())
    if v['view'] not in ('outside', 'inside', 'unclear') or v['match'] not in ('located', 'side_only', 'unmatched'):
        if not last:
            raise AnswerError('view写outside/inside/unclear，match写located/side_only/unmatched')
        return empty('照片或入口补问分类写法认不出，待核对')
    v['upper'] = v['upper'] if v['upper'] in ('curtain', 'windows') else 'unclear'
    v['evidence'] = v.get('evidence') if isinstance(v.get('evidence'), str) else ''
    doubts = v.get('uncertain') or []
    v['uncertain'] = doubts if isinstance(doubts, list) else [str(doubts)]
    side = v['side']
    bounds = pk['bounds']
    axis = int(side in ('E', 'W'))
    low, high = bounds[0][axis], bounds[1][axis]
    def span(a, b):
        a, b = number(a), number(b)
        if not low <= a < b <= high:
            raise ValueError('横坐标越界或倒置；按图二米尺，不能用像素')
        return [a, b]
    try:
        if v['match'] in ('located', 'side_only') and side not in R.SIDES:
            raise ValueError('已认出立面须给S/N/E/W')
        if v['match'] == 'located':
            v['span'] = span(*v.get('span', []))
            if not v['evidence'].strip():
                raise ValueError('定位须写两图共同特征')
        else:
            v['span'] = None
    except (ValueError, TypeError) as exc:
        if not last:
            raise AnswerError(str(exc))
        v['match'] = 'side_only' if side in R.SIDES else 'unmatched'
        v['span'] = None
        v['uncertain'].append(str(exc)+'，未放置开口')
    entries = v.get('openings', [])
    if isinstance(entries, dict):
        entries = [entries] if 'kind' in entries else list(entries.values())
    if not isinstance(entries, list):
        if not last:
            raise AnswerError('openings写对象数组，没有写[]')
        entries = []
        v['uncertain'].append('开口格式不可用，待核对')
    good = []
    for item in entries:
        try:
            if not isinstance(item, dict) or item.get('kind') not in ('door', 'driveway', 'shop'):
                raise ValueError('开口kind写door/driveway/shop')
            item = dict(item)
            # A visible door with only a side is still useful review evidence.
            if v['match'] == 'located':
                name = {'door':'人行门', 'driveway':'车道', 'shop':'铺面'}[item['kind']]
                # The question allows null: a seen but unmeasured opening is review evidence, not a bad answer.
                if item.get('from') is None or item.get('to') is None:
                    v['uncertain'].append(f"看见{name}，在{side}面 {v['span'][0]:g}–{v['span'][1]:g} 米之间，"
                                          '位置量不准，未放置')
                    continue
                a, b = span(item.get('from'), item.get('to'))
                top = min(12, pk.get('ground_top', 8)-max(0, bounds[0][2]))
                if item.get('height') is None:
                    h = min(top, 2.5 if item['kind'] == 'door' else 4)
                    v['uncertain'].append(f'{side}面 {a:g}–{b:g} 米{name}的高度照片上量不出，暂按 {h:g} 米')
                else:
                    h = number(item['height'])
                if not 0 < h <= top:
                    raise ValueError('开口高度超出首层')
                if a < v['span'][0] or b > v['span'][1]:
                    raise ValueError('开口超出已对准的照片段')
                if not isinstance(item.get('evidence'), str) or not item['evidence'].strip():
                    raise ValueError('开口须写门扇、通道或铺面确认依据')
                item.update({'from':a, 'to':b, 'height':h})
            good.append(item)
        except (ValueError, TypeError) as exc:
            if not last:
                raise AnswerError(str(exc))
            v['uncertain'].append(str(exc)+'，该开口未放置')
    v['openings'] = good
    return v


def ground_solids(rows, quorum):
    """Only an explicit wall observation can veto a photo; absence is not wall."""
    grouped = defaultdict(list)
    for row in rows:
        if row['job']['kind'] != 'ground':
            continue
        entries = row['value'].get('openings', [])
        if isinstance(entries, dict):entries = [entries] if 'kind' in entries else list(entries.values())
        for item in entries if isinstance(entries, list) else []:
            if not isinstance(item, dict):continue
            label = item.get('kind')
            if label not in ('solid', 'wall', '实墙') and not (label == 'none' and re.search(
                    r'实墙|實牆|实体墙|實體牆|solid\s+wall|blank\s+wall', str(item.get('evidence', '')), re.I)):
                continue
            try:
                lo, hi = number(item['from']), number(item['to'])
            except (KeyError, ValueError, TypeError):
                # A segment-level explicit wall assertion still vetoes within that segment.
                match = re.search(r'"interval"\s*:\s*\[([^]]+)\]', row['job'].get('text', ''))
                if not match:
                    continue
                try:lo, hi = map(float, match[1].split(','))
                except ValueError:continue
            grouped[row['job']['target'].split(':')[0]].append((lo, hi, row['job'].get('variant', 0)))
    return grouped


def wall_conflict(solids, side, lo, hi, quorum):
    return len({vote for a, b, vote in solids.get(side, []) if min(b, hi)-max(a, lo) > .05}) >= quorum


def ground_level(op):
    from declare import ids
    try:return 'G' in ids(op.get('levels', '*'))
    except (ValueError, TypeError):return False


def cut_glass(ops, lo, hi):
    """Make a photo door's room in explicit G glazing, preserving upper floors."""
    from declare import ids
    result = []
    for op in ops:
        if not isinstance(op, dict) or not ground_level(op) or not any(k in op for k in ('window', 'curtain')):
            result.append(op);continue
        a, b = op.get('from', -1e8), op.get('to', 1e8)
        if b <= lo or a >= hi:
            result.append(op);continue
        others = [n for n in ids(op['levels']) if n != 'G']
        if others:result.append(dict(op, levels=others))
        for x, y in ((a, min(lo, b)), (max(hi, a), b)):
            if y-x > .05:
                piece = dict(op, levels='G', **{'from':x, 'to':y})
                if 'window' in piece:
                    piece.update(width=min(piece['width'], y-x), pitch=max(piece['pitch'], min(piece['width'], y-x)))
                result.append(piece)
    return result


def add_review(data, doubts, reason, source, **detail):
    entry = dict(path='photo/'+source, reason=reason, source=source, **detail)
    if entry not in doubts:doubts.append(entry)
    text = source+'：'+reason
    if text not in data.setdefault('guesses', []):data['guesses'].append(text)


def apply(ws, data, rows, doubts, state=None):
    photo_rows = [r for r in rows if r['job']['kind'] in ('photo', 'main_entry')]
    if not photo_rows:
        return
    profile = (state or {}).get('profile', {})
    quorum = profile.get('readers', {}).get('ground', {}).get('quorum', 2)
    solids = ground_solids(rows, quorum)
    # Follow-up has the same veto evidence as the original second beat.
    if not solids and (ws/'read/beat2.json').exists():
        original, _ = R.collect(ws, R.read(ws/'read/beat2.json'))
        solids = ground_solids([r for r in original if isinstance(r.get('value'), dict)], quorum)
    evidence_path = ws/'read/photo-evidence.json'
    evidence = R.read(evidence_path) if all(r['job']['kind'] == 'main_entry' for r in photo_rows) and evidence_path.exists() else []
    for row in photo_rows:
        value, job = row['value'], row['job']
        source = job.get('photo_label', '主入口补问')
        record = dict(kind=job['kind'], source=source, photo=job['target'], images=job['images'],
                      answer=row.get('answer'), observation=value, placed=[])
        evidence.append(record)
        if value.get('upper') in ('curtain', 'windows') and value.get('view') == 'outside':
            material = '玻璃幕墙' if value['upper'] == 'curtain' else '墙上开窗'
            add_review(data, doubts, '上部照片一票旁证为'+material+'；本次未据此改变上部立面，待核对', source,
                       side=value.get('side'), evidence=value.get('evidence'))
        for reason in value.get('uncertain', []):
            add_review(data, doubts, str(reason), source)
        if value.get('view') != 'outside' or value.get('match') != 'located':
            why = ('室内或内外未定，未放置外门' if value.get('view') != 'outside'
                   else '只认出立面方向，米段未定，未放置开口' if value.get('match') == 'side_only'
                   else '照片与立面对不上，未放置开口')
            add_review(data, doubts, why+'，待核对', source, observation=value)
            continue
        side = value['side']
        for item in value.get('openings', []):
            lo, hi, height = item['from'], item['to'], item['height']
            if wall_conflict(solids, side, lo, hi, quorum):
                add_review(data, doubts, f'{side}面 {lo:g}–{hi:g}米照片开口与首层题明确实墙冲突，未放置，待核对',
                           source, observation=item, evidence=value['evidence'])
                continue
            ops = data.setdefault('facades', {}).setdefault(side, [])
            if not isinstance(ops, list):
                add_review(data, doubts, '立面引用未展开，未放置照片开口，待核对', source);continue
            kind = item['kind']
            key = {'door':'door', 'driveway':'open', 'shop':'window'}[kind]
            existing = next((op for op in ops if isinstance(op, dict) and key in op and ground_level(op) and (
                min(op[key][1], hi)-max(op[key][0], lo) >= .6*min(hi-lo, op[key][1]-op[key][0])
                if key != 'window' else abs(op.get('from', -1e8)-lo) < .3 and abs(op.get('to', -1e8)-hi) < .3)), None)
            if existing is not None:
                citation = '照片 '+source+'：'+item['evidence']
                if citation not in existing.get('purpose', ''):
                    existing['purpose'] = (existing.get('purpose', '')+'；'+citation).lstrip('；')
                record['placed'].append(dict(item, status='已有同类开口，照片佐证'));continue
            purpose = {'door':'人行入口', 'driveway':'车道', 'shop':'铺面玻璃'}[kind]+'；照片 '+source+'：'+item['evidence']
            if kind in ('door', 'driveway'):
                ops[:] = cut_glass(ops, lo, hi)
                op = {key:[lo, hi], 'height':height, 'levels':'G', 'purpose':purpose}
            else:
                op = dict(window=[0, height], levels='G', purpose=purpose,
                          **{'from':lo, 'to':hi, 'width':hi-lo, 'pitch':hi-lo+1})
            ops.append(op)
            record['placed'].append(dict(item, status='已补入首层', operation=op))
    R.write(evidence_path, evidence)


def has_entry(published):
    """Count pedestrian doors to outdoors at the ground floor, not internal doors or driveways."""
    ground = next((f for f in published.get('floors', []) if f.get('label') == 'G'), None)
    if not ground:
        return False
    bottom = next((l['z'] for l in published.get('levels', []) if l['id'] == ground.get('level')), 0)
    top = bottom+ground.get('height', 4)
    outside = {r['id'] for f in published.get('faces', []) for r in f.get('regions', []) if r.get('boundary') == 'outdoor'}
    for op in published.get('openings', []):
        polygon = op.get('polygon', {}).get('outer', [])
        if (op.get('kind') == 'door' and outside.intersection(op.get('regions', [])) and polygon
                and bottom-.1 <= min(p[2] for p in polygon) < top-.1):
            return True
    return False


def needs_entry(ws):
    path = ws/'out/building.json'
    return not has_entry(R.read(path)) if path.exists() else True


def entry_pending(ws):
    if not needs_entry(ws):
        return False
    return not any(j['kind'] == 'main_entry' for p in (ws/'read').glob('repair[0-9]*.json')
                   if isinstance((m := R.read(p)), dict) for j in m.get('jobs', []))


def entry_questions(ws, state, number):
    if not entry_pending(ws):
        return []
    import reading_repairs as P
    pk = R.read(ws/'pack/pack.json')
    data = R.read(ws/'building.json')
    images = [gallery(ws, pk)]
    ground = next((l for l in data.get('levels', []) if l['id'] == 'G'), {})
    effective = P.evidence_plan(data.get('plans', {}), ground.get('plan'))
    drawing = next((d for d in pk.get('drawings', []) if d['id'] == effective.get('image')), None)
    labels = ['图一：四面首层实景']
    if drawing:
        images.append(ws/'pack'/drawing['file']);labels.append('图二：首层平面')
    for photo in sources(ws, pk):
        images.append(snapshot(ws, photo));labels.append('图'+str(len(images))+'：照片 '+photo['label'])
    job = dict(kind='main_entry', target='all', variant=0, text=ENTRY_PROMPT+'\n'+'；'.join(labels),
               images=[p.resolve().relative_to(ws).as_posix() for p in images])
    return [R.emit(ws, job, state['profile']['transport']['max_tokens'], f'fix{number}')]


def apply_entry(ws, data, rows, state=None):
    rows = [r for r in rows if r['job'].get('kind') == 'main_entry']
    if not rows:return
    path = ws/'uncertainties.json'
    doubts = R.read(path) if path.exists() else []
    apply(ws, data, rows, doubts, state)
    R.write(path, doubts)


def finish_review(ws, reply):
    """Review evidence is non-blocking and included in the terminal response."""
    path = ws/'uncertainties.json'
    doubts = R.read(path) if path.exists() else []
    review = [d['source']+'：'+d['reason'] for d in doubts if str(d.get('path', '')).startswith('photo/')]
    if needs_entry(ws):review.append('首层尚无确认的人行入口，主入口位置待核对')
    if review:
        reply['review'] = list(dict.fromkeys([*reply.get('review', []), *review]))
    return reply
