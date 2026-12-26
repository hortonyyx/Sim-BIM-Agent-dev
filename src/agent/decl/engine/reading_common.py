"""Shared drawing coordinates, candidates and compact context."""
from collections import defaultdict
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
import re

import numpy as np
from PIL import Image, ImageFont

import readers as R
import paper
import prepare

FONT = ImageFont.truetype('msyh.ttc', 22)
USES = [row['code'] for row in R.read(R.ENGINE/'room_types.json')['types']
        if row['code'].endswith('.general') and not row['code'].startswith(('stair.','shaft.','service.'))]
USES += ['circulation.lobby','circulation.open_deck']


def unresolved(state, message):
    notes = state.setdefault('unresolved', [])
    if message not in notes:
        notes.append(message)


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def baseline_drawing(pk):
    ground=[d for d in pk['drawings']if re.search(r'ground|首层|首層|地面|g/?f\b',str(pk.get('captions',{}).get(d['image'],'')),re.I)]
    return (ground or paper.primary(pk))[0]


def options(d,pk,ws):
    choices=[]
    for c in d['candidates']:
        if c.get('mirror'):continue
        scales=np.linalg.norm(paper.matrix(c)[:2,:2],axis=0)
        if min(scales)<.78*max(scales):continue
        choices.append((paper.up(c),float((c.get('residual_m')or[99,99])[-1])))
    choices=sorted(dict(choices).items(),key=lambda p:p[1])
    if not choices:choices=[(paper.up(d['candidates'][0]),99.)]
    choices=[p for p in choices if p[1]<=max(.6,3*choices[0][1]+.15)]
    labels=defaultdict(list);x,y,X,Y=d['bbox_px']
    with Image.open(ws/'pack'/d['file'])as im:w,h=d.get('size')or im.size
    for text,u,v in pk.get('labels',{}).get(d['image'],[]):
        if u is None or v is None or not re.search(r'道|街|路|徑|里|坊|\b(?:ROAD|STREET|RD|ST|AVENUE|LANE|PATH|DRIVE)\b',text,re.I):continue
        distances={'top':(y-v*h)/h,'bottom':(v*h-Y)/h,'left':(x-u*w)/w,'right':(u*w-X)/w};edge=max(distances,key=distances.get)
        if distances[edge]<=-.03:continue
        labels[edge].append(text)
    result=[]
    for n,(up,error)in enumerate(choices):
        order='NESW';i=order.index(up);edges=dict(top=up,right=order[(i+1)%4],bottom=order[(i+2)%4],left=order[(i+3)%4])
        result.append(dict(choice='ABCD'[n],up=up,max_error_m=error,edges=edges,
                           printed_labels=[dict(text=t,edge=e,face=edges[e])for e,ts in labels.items()for t in ts]))
    return result


@lru_cache(maxsize=1)
def mesh_at(path):return prepare.MeshObservation(Path(path))


def active_templates(data):
    result=deepcopy(data);wanted=set();queue=[l['plan']for l in result.get('levels',[])if'plan'in l]
    while queue:
        key=queue.pop()
        if key in wanted or key not in result.get('plans',{}):continue
        wanted.add(key);p=result['plans'][key]
        queue += [p[f]for f in('core','$ref')if isinstance(p.get(f),str)]
    removed={k:v for k,v in result.get('plans',{}).items()if k not in wanted}
    result['plans']={k:v for k,v in result.get('plans',{}).items()if k in wanted}
    return result,removed


def compressed_levels(levels):
    result = []
    z = 0
    for row in levels:
        z = row.get('z', z)
        result.append([row['id'], round(z, 3), round(row['h'], 3)])
        z += row['h']
    return result


def raw_levels(ws):
    md = (ws/'pack/pack.md').read_text('utf-8-sig')
    line = next((l for l in md.splitlines() if l.startswith('{"levels":')), None)
    if not line:
        raise ValueError('备料没有层表候选；请重新备料')
    from declare import ids
    levels = []
    for row in json.loads(line)['levels']:
        for n, name in enumerate(ids(row['id'])):
            value = dict(row, id=name)
            if n:
                value.pop('z', None)
            levels.append(value)
    return levels


def level_candidates(ws, facts):
    pk = R.read(ws/'pack/pack.json')
    raw = raw_levels(ws)
    # Alternative cuts are hypotheses for visual selection, never corrections.
    main = [r for r in raw if not r['id'].startswith(('R', 'PH'))]
    roof = [r for r in raw if r not in main]
    rise = pk.get('level_hints', {}).get('rise') or float(np.median([r['h'] for r in main]))
    choices = []
    for merge_count in range(min(3, len(main))):
        seq = deepcopy(main)
        for _ in range(min(merge_count, 1)):
            # Offer removal of the least-supported close lower seam. The model
            # may reject all such merges or change a different row explicitly.
            pairs = [(abs(seq[i]['h']+seq[i+1]['h']-rise), i)
                     for i in range(min(len(seq)-1, max(2, len(main)//4)))]
            if not pairs:
                break
            _, i = min(pairs)
            seq[i]['h'] += seq[i+1]['h']
            seq.pop(i+1)
        if merge_count == 2 and len(seq)>2:
            seq[-2]['h'] += seq[-1]['h']
            seq.pop()
        floor_number = 0
        for row in seq:
            if re.fullmatch(r'F\d+', row['id']):
                floor_number += 1
                row['id'] = f'F{floor_number}'
            row.pop('plan', None)
        choices.append(dict(choice='ABCD'[len(choices)], levels=seq+deepcopy(roof),
                            hypothesis=['原候选标高线','移除一条低区候选标高线',
                                        '分别移除一条低区及高区候选标高线'][merge_count]))
    sequences, heights = [], defaultdict(list)
    named_floors = set()
    from declare import ids
    for answer in facts.values():
        scope=answer.get('scope_ids')or[]
        if isinstance(scope,str):scope=scope.replace('/',',')
        for name in ids(scope):
            if re.fullmatch(r'F\d+',name):named_floors.add(int(name[1:]))
        sequence = answer.get('sequence', [])
        if isinstance(sequence, list) and 'G' in sequence and all(
                re.fullmatch(r'(?:G|[BF]\d+|RF\d*|M\d*)', str(v)) for v in sequence):
            if sequence not in sequences:
                sequences.append(sequence)
        for fact in answer.get('facts', []):
            if fact.get('quantity') != 'floor_height':
                continue
            text = str(fact.get('text', '')).replace('′', "'").replace('’', "'").replace('″', '"')
            text = text.replace('½', '.5').replace('¼', '.25').replace('¾', '.75')
            match = re.search(r"(\d+(?:\.\d+)?)\s*'\s*[-—]?\s*(\d+(?:\.\d+)?)?", text)
            height = None
            if match:
                height = (float(match[1])+float(match[2] or 0)/12)*.3048
            elif fact.get('unit') in ('m', '米') and isinstance(fact.get('value'), (float, int)):
                height = float(fact['value'])
            if height is None:
                continue
            for name in ids(fact.get('scope_ids') or []):
                heights[name].append(height)
    if sequences:
        sequence = max(sequences, key=len)
        lookup = {r['id']: r for r in raw}
        literal = []
        ground_z = next((r.get('z', 0) for r in raw if r['id']=='G'), 0)
        for name in sequence:
            row = deepcopy(lookup.get(name, dict(id=name, h=rise)))
            row.pop('plan', None)
            values = heights.get(name, [])
            if values and max(values)-min(values)<.01:
                row['h'] = round(float(np.mean(values)), 6)
            if name == 'G':
                row['z'] = ground_z
            elif name.startswith('B'):
                row['z'] = ground_z-row['h']*int(name[1:])
                row['inferred'] = True
            else:
                row.pop('z', None)
            literal.append(row)
        literal += [r for r in deepcopy(roof) if r['id'] not in sequence]
        choices.append(dict(choice='ABCD'[len(choices)], levels=literal, hypothesis='literal section sequence; unspecified heights remain hypotheses'))
    elif named_floors and max(named_floors) != sum(bool(re.fullmatch(r'F\d+',r['id']))for r in main):
        maximum = max(named_floors)
        lookup = {r['id']:r for r in main}
        fixed = [deepcopy(r)for r in main if not re.fullmatch(r'F\d+',r['id'])]
        total = sum(r['h']for r in main)-sum(r['h']for r in fixed)
        upper = [deepcopy(lookup.get('F'+str(i),dict(id='F'+str(i),h=rise)))for i in range(1,maximum+1)]
        factor = total/sum(r['h']for r in upper)
        for row in upper:
            row['h'] = round(row['h']*factor,6)
            row.pop('z',None)
            row.pop('plan',None)
        for row in fixed:row.pop('plan',None)
        choices.append(dict(choice='ABCD'[len(choices)],levels=fixed+upper+deepcopy(roof),
                            hypothesis='假设最高已见平面恰为顶层，重分配层高保持总高；图名本身不证明没有更高楼层'))
    elif not named_floors and len(main) > 3:
        # A closed plant volume may contain several facade divisions without
        # intermediate floors. Offer it for visual selection, never force it.
        seq = deepcopy(main[:-2])
        seq[-1]['h'] += sum(r['h'] for r in main[-2:])
        for row in seq:
            row.pop('plan', None)
        choices.append(dict(choice='ABCD'[len(choices)], levels=seq+deepcopy(roof), hypothesis='移除顶部两条候选标高线；空间性质需看图判断'))
    import level_evidence
    return level_evidence.enrich(choices, pk, raw, facts)


def relevant_facts(facts, kinds):
    result = {}
    for source, value in facts.items():
        result[source] = {k:value.get(k) for k in ('scope','scope_ids','sequence','building_use')}
        result[source]['facts'] = [f for f in value.get('facts', [])
                                   if isinstance(f,dict) and f.get('kind') in kinds]
        result[source]['uncertain'] = value.get('uncertain', [])
    return result


def source_drawings(pk):
    groups = defaultdict(list)
    for d in pk['drawings']:
        groups[d['image']].append(d)
    return groups


def active_pack(pk, resolved):
    selected = resolved.get('selected_drawings')
    if selected is None:
        return pk
    return dict(pk, drawings=[d for d in pk['drawings'] if d['id'] in selected])


def scope_map(pk, resolved):
    import level_evidence as L
    skipped = set(L.collect(resolved['facts'])['skipped']) | set(resolved.get('level_skipped_ids', []))
    result = {}
    for d in pk['drawings']:
        facts = resolved['facts'].get(d['image'], {})
        value = resolved.get('user_bindings',{}).get(d['id']) or facts.get('scope_ids') or facts.get('scope')
        if isinstance(value, str) and re.fullmatch(r'[GBFMRPH\d,，、/\s–—~至-]+', value):
            value = value.replace('/', ',')
        if skipped.intersection(L.names(value)) and d['id'] not in resolved.get('user_bindings', {}):
            value = [n for n in L.names(value) if n not in skipped]
        result[d['id']] = value
    return result
