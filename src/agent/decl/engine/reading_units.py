"""Floor-scoped printed unit labels, visual repair and durable reconciliation.

Counts select questions, never geometric cuts. Only a located visual answer may
change rooms; an incomplete list cannot turn missing labels into merged rooms.
"""
from collections import defaultdict
from copy import deepcopy
import json
import math
import re

import numpy as np
from PIL import Image, ImageDraw
import shapely as sh

import readers as R
import paper


EXCLUDED = ('shaft.', 'stair.', 'service.', 'circulation.', 'plant.',
            'outdoor.', 'parking.', 'unknown.', 'void.', 'office.duty')
TOKEN = r'(?:[A-Z]{0,2}\d{1,4}[A-Z]?|[A-Z])'
NON_UNIT = re.compile(r'電話|电话|TEL\b|PHONE|FAX|面積|面积|SQ\.?\s*FT|平方米|㎡|磅|負重|负重|NBA|車位|车位|PARKING|CAR\s*PARK|街|路|STREET|ROAD', re.I)


def compact(value):return json.dumps(value,ensure_ascii=False,separators=(',',':'))


def active_drawings(pk,resolved):
    selected=resolved.get('selected_drawings')
    return [d for d in pk.get('drawings',[]) if selected is None or d['id'] in selected]


def labels(text):
    """Read literal identifiers, not a max number. Adjacent ASCII dash is a combined unit.

    Typographic ranges and 至/TO expand; explicit 合并/合併 keeps a range together.
    Parking-shaped P/BL labels are deliberately excluded even in a unit fact.
    """
    result = []
    text = str(text).upper().replace('－', '-')
    if re.search(r'\bBL\d',text) and re.search(r'\bB\d',text):return []
    for clause in re.split(r'[;；\n]', text):
        if NON_UNIT.search(clause) or re.search(r'\bBL\d',clause):continue
        combined = bool(re.search(r'合并|合併|COMBINED|AMALGAMATED|\b(?:WORKSHOP|GODOWN|OFFICE|FLAT)\s+\d+\s+TO\s+\d+', clause))
        clause = re.sub(r'\b(?:UNITS?|OFFICES?|WORKSHOPS?|GODOWNS?|FLATS?|SHOP|NO\.?|G/F)\b', ' ', clause)
        pattern = rf'(?<![A-Z0-9.])({TOKEN})(?:\s*(–|—|~|至|TO\b|-)\s*#?({TOKEN}))?(?![A-Z0-9.])'
        for match in re.finditer(pattern, clause):
            a, sep, b = match.groups()
            if a.startswith(('P', 'BL', 'L')) or (b and b.startswith(('P', 'BL', 'L'))):continue
            if not sep:
                if a not in result:result.append(a)
                continue
            if a.isdigit() and b.isdigit():
                gap = int(b)-int(a)
                if combined or sep == '-' and gap == 1:
                    found = [a+'-'+b]
                elif 0 <= gap <= 200:
                    found = [str(n) for n in range(int(a), int(b)+1)]
                else:continue
            elif len(a) == len(b) == 1 and 'A' <= a <= b <= 'Z':
                found = [a+'-'+b] if combined else list(map(chr, range(ord(a),ord(b)+1)))
            else:found = [a+'-'+b]
            result.extend(v for v in found if v not in result)
    return result


def scope(value):
    from declare import ids
    try:return [v for v in ids(value.replace('/', ',') if isinstance(value,str) else value or [])
                if re.fullmatch(r'G|[BF]\d+|M\d*|RF\d*|PH\d*', v)]
    except (ValueError,TypeError):return []


def identifier(value):
    """An explicitly located combined label is one label, even across 1 TO 5."""
    return isinstance(value,str) and (labels(value)==[value] or bool(re.fullmatch(rf'{TOKEN}-{TOKEN}',value)))


def combined_labels(values):
    values=list(dict.fromkeys(values))
    ranges=[]
    for label in values:
        m=re.fullmatch(r'(\d+)-(\d+)',label)
        if m:ranges.append((int(m[1]),int(m[2]),label))
    def contained(label):
        m=re.fullmatch(r'(\d+)(?:-(\d+))?',label)
        return bool(m and any(other!=label and a<=int(m[1])<=int(m[2] or m[1])<=b for a,b,other in ranges))
    return [label for label in values if not contained(label)]


def expanded(data):
    z = 0
    for row in data.get('levels', []):
        z = row.get('z', z)
        for name in scope(row['id']):
            yield dict(row, id=name, z=z)
            z += row['h']


def bind_captions(data, pk, resolved):
    """Use an unambiguous explicit caption before asking about missing layouts.

    Never invent floors or override a user's binding. Normal binding already
    handles most captions; this closes only unused drawing ranges.
    """
    import reading_repairs as P
    options = defaultdict(set)
    for drawing in active_drawings(pk,resolved):
        value = resolved.get('user_bindings',{}).get(drawing['id'])
        answer=resolved.get('facts',{}).get(drawing['image'],{})
        value = value or answer.get('scope_ids') or caption_scope(answer.get('scope')) or answer.get('scope')
        for name in scope(value):options[name].add(drawing['id'])
    changes = []
    for row in data.get('levels', []):
        names = scope(row['id'])
        chosen = {next(iter(options[n])) for n in names if len(options[n]) == 1}
        if len(chosen) != 1 or any(len(options[n]) != 1 for n in names):continue
        did = chosen.pop()
        old = P.own_image(data['plans'],row['plan'])
        key = next((k for k,p in data['plans'].items() if p.get('image') == did),None)
        if not key or old == did:continue
        # A conflicting real plan needs a decision; a borrowed core isn't one.
        if old and did not in resolved.get('user_bindings',{}):continue
        changes.append(dict(levels=names, before=row['plan'], after=key, reason='图注明确适用楼层，补用已有平面'))
        row['plan'] = key
    return changes


def caption_scope(text):
    """Literal Chinese floor ranges, without guessing from file-name numbers."""
    text=str(text or '')
    numerals='一二三四五六七八九'
    def number(raw):
        if raw.isdigit():return int(raw)
        if raw=='十':return 10
        if '十' in raw:
            a,b=raw.split('十');return (numerals.index(a)+1 if a else 1)*10+(numerals.index(b)+1 if b else 0)
        return numerals.index(raw)+1
    match=re.search(r'([一二三四五六七八九十\d]+)\s*(?:至|到|–|—|-)\s*([一二三四五六七八九十\d]+)[楼樓层層]',text)
    if match:
        a,b=map(number,match.groups())
        if 0<a<=b<=200:return f'F{a}-F{b}'
    return None


def expected(data, pk, resolved):
    by_floor = defaultdict(list)
    for drawing in active_drawings(pk,resolved):
        answer = resolved.get('facts',{}).get(drawing['image'],{})
        for fact in answer.get('facts', []):
            if not isinstance(fact,dict) or fact.get('kind') != 'unit':continue
            found = labels(fact.get('text',''))
            if not found:continue
            names = scope(fact.get('scope_ids') or answer.get('scope_ids') or resolved.get('user_bindings',{}).get(drawing['id'])
                          or caption_scope(answer.get('scope')) or answer.get('scope'))
            if not names:continue
            for name in names:
                by_floor[name].append(dict(labels=found, drawing=drawing['id'], text=fact['text']))
    return by_floor


def polygon(outline):
    return sh.Polygon(outline['outer'], outline.get('holes', []))


def floor_spaces(published, level):
    """Published floor labels win over pre-regularisation declaration heights."""
    floors = [f for f in published.get('floors',[]) if f.get('label') == level['id']]
    if not floors:return []
    elevations = {l['id']:l['z'] for l in published.get('levels',[])}
    mids = [elevations[f['level']]+f['height']/2 for f in floors]
    rows = []
    for space in published.get('spaces', []):
        sections = [s for s in space.get('sections',[]) if any(s['z']-.001 <= z < s['z']+s['height']-.001 for z in mids)]
        if not sections:continue
        region = sh.union_all([polygon(s['outline']) for s in sections])
        if region.is_empty or region.area < .01:continue
        rows.append(dict(name=space.get('name',''), role=space.get('function','unknown.general'),
                         outline=sh.geometry.mapping(region), space_id=space['id']))
    return rows


def countable(row):
    return bool(row['role']) and not row['role'].startswith(EXCLUDED) and not row.get('fragment',False)


def audit(data, published, pk, resolved):
    import reading_repairs as P
    claims = expected(data,pk,resolved)
    result = []
    for level in expanded(data):
        sources = claims.get(level['id'], [])
        if not sources:continue
        competing=[dict(source=d['image'],labels=s['labels'],text=s['text']) for s in sources
                   for d in pk['drawings'] if d['id']==s['drawing']]
        did = P.own_image(data['plans'],level['plan'])
        sources = [s for s in sources if s['drawing'] == did]
        if not sources:continue
        found = list(dict.fromkeys(v for s in sources for v in s['labels']))
        found=combined_labels(found)
        if not found:continue
        rooms = floor_spaces(published,level)
        areas=sorted(sh.geometry.shape(r['outline']).area for r in rooms if countable(r))
        # A sub-metre clipping remnant is not another tenant. Small real shops
        # remain countable: the cutoff scales down on a floor of small units.
        cutoff=min(3.,.08*float(np.median(areas))) if areas else 0
        for room in rooms:
            if countable(room) and sh.geometry.shape(room['outline']).area<cutoff:room['fragment']=True
        identities={}
        for r in rooms:
            if not countable(r):continue
            match=re.search(r'（单元 ([^）]+)）',r['name'])
            identity=('label',match[1]) if match else ('space',r['space_id'])
            identities[identity]=True
        n = len(identities)
        drawing = next(d for d in pk['drawings'] if d['id'] == did)
        podium = level['id'] == 'G' or bool(re.search('PODIUM|裙[楼樓]',str(pk.get('captions',{}).get(drawing['image'],'')), re.I))
        delta = len(found)-n
        result.append(dict(level=level['id'], plan_key=level['plan'], drawing=did, labels=found,
                           actual=n, delta=delta, rooms=rooms, podium=podium,
                           sources=competing,
                           ask=bool(delta and (not podium or abs(delta)>=max(3,.3*len(found))))))
    return result


def current(ws):
    paths = [ws/'building.json',ws/'out/building.json',ws/'pack/pack.json',ws/'read/resolved.json']
    if not all(p.exists() for p in paths):return []
    rows=audit(*(R.read(p) for p in paths))
    evidence=ws/'read/unit-evidence.json'
    for record in R.read(evidence) if evidence.exists() else []:
        answer=record['value']
        if answer['status']!='清楚' or not answer['observed']:continue
        reread=[p['label'] for p in answer['observed'] if p['kind']=='unit']
        not_units={p['label'] for p in answer['observed'] if p['kind']!='unit'}
        for row in rows:
            if row['level']!=record['level']:continue
            # A shorter read may still have missed labels. It never erases
            # the original evidence or makes the room target smaller.
            labels=list(dict.fromkeys([*row['labels'],*reread]))
            row['labels']=[label for label in combined_labels(labels) if label not in not_units]
            row['delta']=len(row['labels'])-row['actual']
    return rows


def asked(ws):
    return {j['target'] for path in (ws/'read').glob('repair[0-9]*.json')
            if isinstance((m:=R.read(path)),dict) for j in m.get('jobs',[]) if j['kind']=='unit_count'}


def pending(ws):
    done = asked(ws)
    return any(row['ask'] and row['level'] not in done for row in current(ws))


def transforms(data, drawing, key):
    import reading_repairs as P
    plan = P.evidence_plan(data['plans'],key)
    candidate = paper.select(drawing,plan,{},[])
    # Anchors preserve the exact registration used by the declaration compiler.
    anchors = plan.get('anchors')
    world = paper.matrix(candidate)
    if anchors and len(anchors)>=3:
        pts = np.asarray(anchors,float)
        fit = np.linalg.lstsq(np.c_[pts[:,:2],np.ones(len(pts))],pts[:,2:],rcond=None)[0].T
        world = np.vstack([fit,[0,0,1]])
    return paper.matrix(paper.frame(drawing)) @ np.linalg.inv(world)


PROMPT = '''按本层原图核对单元，不为凑数切房。图一是本层原图米格；图二在同一原图上叠出当前分间，U是单元，S是厕所、机房、走廊等，C是不可修改的核心筒。数字是底稿索引，不是图上单元号。
请逐个定位原图单元号，找出哪间有两个以上号、真实分界在哪，哪些分间其实同一个号。合并单元算一间；漏读号不能反过来强迫合并。电话、面积、街号、车位号不算；核心筒、公共走廊、厕所、机房不算单元。不能借别层的图补本层。
只输出这一种JSON：{"status":"清楚","observed":[{"label":"图上编号","point":[横米,竖米],"kind":"unit"}],"changes":[{"sources":["U1"],"units":[{"label":"图上单元号","polygon":[[横米,竖米],[横米,竖米],[横米,竖米]]}],"non_units":[]}],"reason":"原图可见分界及改动理由"}。
observed列本层能定位的号，可纠正事实题漏读；kind只写unit（独立单元）、parking（车位）、platform（露天平台产权号）、service（公共辅助设施）。后面三种须在reason写明原图辨认依据，只排除明确认出的非单元号，漏读不等于非单元。changes只列确有原图依据的改动；sources列图二被替换的全部分间编号，units列其正确分间闭合外环（不重复首点），覆盖原分间，不侵占核心筒。相同号的几块要合并时把全部sources列一起；拆两户须各给号和真实边界。误算为单元的公共走廊、厕所、机房等写到non_units，每项只写{"role":"用途代码","polygon":[[横米,竖米],...]}，没有则空数组；units与non_units合计覆盖原分间。只确认号码而分界无误时changes为空。没有把握仅答{"status":"看不清","observed":[],"changes":[],"reason":"具体哪几号或哪道线看不清"}。仅当sources列出两份实际资料、数量互相矛盾且另一份依据明显更足时，status写资料冲突，observed与changes均为空，reason逐份照抄source并说明为什么另一份更足；仅对本图没把握仍写看不清。'''


def questions(ws, state, number):
    import reading_common as C
    data=R.read(ws/'building.json');pk=R.read(ws/'pack/pack.json');done=asked(ws);jobs=[]
    for row in current(ws):
        if not row['ask'] or row['level'] in done:continue
        drawing=next(d for d in pk['drawings'] if d['id']==row['drawing'])
        transform=transforms(data,drawing,row['plan_key'])
        items=[];numbers=defaultdict(int)
        with Image.open(ws/'pack'/drawing['file']) as source:
            original=source.convert('RGB');marked=original.copy();draw=ImageDraw.Draw(marked)
            inverse=np.linalg.inv(paper.matrix(paper.frame(drawing)))
            for room in row['rooms']:
                region=paper.geometry(transform,sh.geometry.shape(room['outline']))
                prefix='C' if room['role'].startswith(('shaft.','stair.')) else 'U' if countable(room) else 'S'
                numbers[prefix]+=1;label=prefix+str(numbers[prefix])
                color={'C':'#555555','S':'#006aaa','U':'#c00022'}[prefix]
                for part in sh.get_parts(region):
                    if part.geom_type!='Polygon':continue
                    for ring in (part.exterior,*part.interiors):draw.line([tuple(p) for p in paper.project(inverse,ring.coords)],fill=color,width=3)
                pos=paper.project(inverse,[[region.representative_point().x,region.representative_point().y]])[0]
                draw.text(tuple(pos),label,fill=color,font=C.FONT,stroke_width=1,stroke_fill='white')
                items.append(dict(room,index=label,outline=sh.geometry.mapping(region)))
            folder=ws/'read/assets';folder.mkdir(parents=True,exist_ok=True)
            clean=folder/f'unit-{row["level"]}-original.png';overlay=folder/f'unit-{row["level"]}-rooms.png'
            # Same pixels, extent and metre grid on both views.
            import prepare
            box=paper.frame(drawing)['box']
            prepare.plot(original,paper.frame(drawing),box,limit=2100).save(clean)
            prepare.plot(marked,paper.frame(drawing),box,limit=2100).save(overlay)
        context=dict(level=row['level'],printed_labels=row['labels'],current_units=row['actual'],sources=row['sources'],
                     rooms=[dict(index=r['index'],name=r['name'],role=r['role']) for r in items])
        job=dict(kind='unit_count',target=row['level'],variant=0,plan_key=row['plan_key'],
                 text=PROMPT+'\n'+compact(context),images=[p.relative_to(ws).as_posix() for p in (clean,overlay)],
                 unit_rooms=items,unit_labels=row['labels'],drawing=row['drawing'],unit_sources=row['sources'])
        jobs.append(R.emit(ws,job,state['profile']['transport']['max_tokens'],f'fix{number}'))
    return jobs


def normalize(row, pk, last=False):
    from merge import AnswerError
    value=row.get('value')
    if row.get('error') or not isinstance(value,dict):raise AnswerError('单元核数答案须为规定JSON对象')
    if set(value)!={'status','observed','changes','reason'} or value['status'] not in ('清楚','看不清','资料冲突'):
        raise AnswerError('单元核数仅收status、observed、changes、reason；status写清楚、看不清或有真实来源的资料冲突')
    if not isinstance(value['reason'],str) or not isinstance(value['observed'],list) or not isinstance(value['changes'],list):
        raise AnswerError('单元核数字段类型不合规定')
    if value['changes'] and not value['reason'].strip():raise AnswerError('改动须写原图分界依据')
    if value['status']=='看不清':
        if value['observed'] or value['changes']:raise AnswerError('看不清不能附带改房方案')
        return
    if value['status']=='资料冲突':
        sources={s['source']:s for s in row['job'].get('unit_sources',[])}
        if value['observed'] or value['changes'] or len(sources)<2 or len({len(s['labels']) for s in sources.values()})<2 or any(s not in value['reason'] for s in sources):
            raise AnswerError('资料冲突须有两份实际来源、不同数量，并在reason逐份写明来源及为何另一份依据更足；不得改几何')
        return
    drawing=next(d for d in pk['drawings'] if d['id']==row['job']['drawing'])
    x,y,X,Y=paper.frame(drawing)['box'];seen=set();located={}
    for item in value['observed']:
        if not isinstance(item,dict) or set(item)!={'label','point','kind'} or item['kind'] not in ('unit','parking','platform','service'):raise AnswerError('observed每项只写label、point和kind')
        label=item['label'];point=item['point']
        if not (identifier(label) or item['kind']=='parking' and isinstance(label,str) and re.fullmatch(TOKEN,label)) or label in located:raise AnswerError('单元号不能重复或写成范围')
        if not isinstance(point,list) or len(point)!=2 or any(type(v) not in (float,int) or not math.isfinite(v) for v in point):raise AnswerError('位置须写两个有限米数')
        if not x-.5<=point[0]<=X+.5 or not y-.5<=point[1]<=Y+.5:raise AnswerError('单元号位置超出图纸米格')
        located[label]=sh.Point(point)
        if item['kind']!='unit' and not value['reason'].strip():raise AnswerError('排除非单元号须写原图辨认依据')
    index={r['index']:r for r in row['job']['unit_rooms']};used=set()
    for change in value['changes']:
        if not isinstance(change,dict) or set(change)!={'sources','units','non_units'} or not isinstance(change['sources'],list) or not change['sources'] or not isinstance(change['units'],list) or not isinstance(change['non_units'],list) or not (change['units'] or change['non_units']):
            raise AnswerError('changes每项须为sources、units和non_units数组')
        names=change['sources']
        if any(not isinstance(n,str) or n not in index or n.startswith('C') or n in used for n in names) or len(set(names))!=len(names):raise AnswerError('sources重复、不存在或侵占核心筒')
        used.update(names);old=sh.union_all([sh.geometry.shape(index[n]['outline']) for n in names]);polys=[]
        for unit in change['units']:
            if not isinstance(unit,dict) or set(unit)!={'label','polygon'}:raise AnswerError('units只写label和polygon')
            label=unit['label']
            if not isinstance(label,str) or label not in located or label in seen or next(p['kind'] for p in value['observed'] if p['label']==label)!='unit':raise AnswerError('改动单元必须有唯一定位号')
            raw=unit['polygon']
            if not isinstance(raw,list) or len(raw)<3 or any(not isinstance(p,list) or len(p)!=2 or any(type(v) not in (float,int) or not math.isfinite(v) for v in p) for p in raw):raise AnswerError('分界须为有限米坐标多边形')
            region=sh.Polygon(raw)
            if not region.is_valid or region.area<.1 or not region.buffer(.3).covers(located[label]):raise AnswerError('分界无效或不包含该单元号')
            if old.intersection(region).area < .85*region.area:raise AnswerError('新分界超出所选分间')
            seen.add(label);polys.append(region.intersection(old))
        for item in change['non_units']:
            if not isinstance(item,dict) or set(item)!={'role','polygon'} or not isinstance(item['role'],str) or not item['role'].startswith(('circulation.','service.','plant.','parking.','outdoor.','office.duty','unknown.','void.')):
                raise AnswerError('non_units只收有明确用途的公共或辅助空间')
            from merge import usable
            if not usable(item['role']):raise AnswerError('辅助空间用途不在词表内')
            raw=item['polygon']
            if not isinstance(raw,list) or len(raw)<3 or any(not isinstance(p,list) or len(p)!=2 or any(type(v) not in (float,int) or not math.isfinite(v) for v in p) for p in raw):raise AnswerError('辅助空间分界须为有限米坐标多边形')
            region=sh.Polygon(raw)
            if not region.is_valid or region.area<.1 or old.intersection(region).area<.85*region.area:raise AnswerError('辅助空间无效或超出所选分间')
            polys.append(region.intersection(old))
        union=sh.union_all(polys)
        if old.difference(union).area>max(.3,.03*old.area) or sum(p.area for p in polys)-union.area>max(.2,.005*old.area):raise AnswerError('改动须覆盖原分间且不能互相重叠')
        # Lower counts require located evidence of the same printed unit across
        # the removed partition, not merely fewer labels in the facts read.
        if len(change['units']) < sum(countable(index[n]) for n in names) and not value['reason'].strip():raise AnswerError('合并须写原图依据')


def validate(row, pk, last=False):
    """An unusable answer counts as an unclear read. Asked again, a real reader spent half a minute and said unclear;
    a count still far off goes to the closing session, which can look closer."""
    try:normalize(row,pk,last)
    except (ValueError,TypeError,KeyError,IndexError) as error:
        row.pop('error',None)
        row['value']=dict(status='看不清',observed=[],changes=[],reason='答卷无法使用，未改分间：'+str(error))


def apply(ws, data, rows):
    import reading_repairs as P
    evidence=[]
    unit_rows=[r for r in rows if r['job'].get('kind')=='unit_count']
    reusable=set()
    def inherits(at,key):
        seen=set()
        while at in data['plans'] and at not in seen:
            if at==key:return True
            seen.add(at);at=data['plans'][at].get('$ref')
        return False
    for key in {r['job']['plan_key'] for r in unit_rows}:
        targets={l['id'] for l in expanded(data) if inherits(l['plan'],key)}
        replies=[r for r in unit_rows if r['job']['plan_key']==key]
        signatures={compact(r['value']) for r in replies}
        if targets<={r['job']['target'] for r in replies} and len(signatures)==1:reusable.add(key)
    for row in rows:
        job=row['job']
        if job.get('kind')!='unit_count':continue
        value=row['value'];record=dict(level=job['target'],job=job['id'],value=value,answer=row['answer'],applied=False)
        evidence.append(record)
        if value['status']!='清楚':continue
        # No edits and no usable positions is a true no-op.
        if not value['changes'] and not value['observed']:continue
        rooms=deepcopy(job['unit_rooms']);index={r['index']:r for r in rooms};changed=set();added=[]
        for change in value['changes']:
            source=sh.union_all([sh.geometry.shape(index[n]['outline']) for n in change['sources']])
            major=max((index[n] for n in change['sources'] if countable(index[n])),key=lambda r:sh.geometry.shape(r['outline']).area,default=None)
            if major is None and change['units']:continue
            changed.update(change['sources'])
            for unit in change['units']:
                region=sh.Polygon(unit['polygon']).intersection(source)
                for n,part in enumerate(sh.get_parts(region)):
                    if part.geom_type=='Polygon' and part.area>.01:added.append(dict(index='N'+str(len(added)),role=major['role'],name='单元 '+unit['label']+(f' 分块{n+1}' if n else ''),outline=sh.geometry.mapping(part)))
            for item in change['non_units']:
                for part in sh.get_parts(sh.Polygon(item['polygon']).intersection(source)):
                    if part.geom_type=='Polygon' and part.area>.01:added.append(dict(index='N'+str(len(added)),role=item['role'],name='核图辅助空间',outline=sh.geometry.mapping(part)))
        # Record positions in names only where one label identifies one room.
        named=False
        for room in rooms:
            if not countable(room) or room['index'] in changed:continue
            region=sh.geometry.shape(room['outline'])
            hits=[p['label'] for p in value['observed'] if p['kind']=='unit' and region.contains(sh.Point(p['point']))]
            if len(hits)==1:
                room['name']='单元 '+hits[0];named=True
        if not changed and not named:continue
        key=job['plan_key'];original=data['plans'][key];plan=deepcopy(P.evidence_plan(data['plans'],key))
        if key not in reusable:plan['core']=key
        elif original.get('$ref') and 'core' not in original:plan['core']=original['$ref']
        # Materialise only this floor; shared, already correct floors retain their template.
        for field in ('$ref','draft','use','drop','join','split'):plan.pop(field,None)
        plan['rooms']={}
        for room in [r for r in rooms if r['index'] not in changed]+added:
            if room['index'].startswith('C'):continue
            for n,part in enumerate(sh.get_parts(sh.geometry.shape(room['outline']))):
                if part.geom_type!='Polygon':continue
                name=room['name'] if room['name'].startswith('单元 ') else room['index']+' '+room['name']
                if n:name+=' 分块'+str(n+1)
                while name in plan['rooms']:name+=' 续'
                plan['rooms'][name]=[room['role'],paper.project(np.eye(3),list(part.exterior.coords)[:-1])]
                # Interior rings are preserved by the unchanged cores and smaller service rooms.
        plan['why']='单元核数：按原图修复分户，沿用已落地边界'
        new_key=key if key in reusable else 'unit_'+job['target'];data['plans'][new_key]=plan
        levels=[]
        for level in data['levels']:
            names=scope(level['id'])
            if job['target'] not in names:levels.append(level);continue
            for n,name in enumerate(names):
                item=dict(level,id=name)
                if n:item.pop('z',None)
                if name==job['target']:item['plan']=new_key
                levels.append(item)
        data['levels']=levels
        record['applied']=True
    if evidence:
        path=ws/'read/unit-evidence.json';old=R.read(path) if path.exists() else []
        by_job={r['job']:r for r in old+evidence};R.write(path,list(by_job.values()))


def finish_review(ws, reply):
    checks=current(ws)
    if not checks:return reply
    evidence=R.read(ws/'read/unit-evidence.json') if (ws/'read/unit-evidence.json').exists() else []
    notes=[]
    for row in checks:
        if not row['delta']:continue
        answer=next((r['value'] for r in reversed(evidence) if r['level']==row['level']),{})
        located={v['label'] for v in answer.get('observed',[]) if v['kind']=='unit'}
        missing=[v for v in row['labels'] if v not in located]
        groups=[]
        if located:
            data=R.read(ws/'building.json');pk=R.read(ws/'pack/pack.json')
            drawing=next(d for d in pk['drawings'] if d['id']==row['drawing'])
            transform=transforms(data,drawing,row['plan_key'])
            matched=set()
            for room in row['rooms']:
                if not countable(room):continue
                region=paper.geometry(transform,sh.geometry.shape(room['outline']))
                hits=[p['label'] for p in answer['observed'] if p['kind']=='unit' and region.buffer(.1).covers(sh.Point(p['point']))]
                matched.update(hits)
                if len(hits)>1:groups.append('同间含号 '+'、'.join(hits))
            missing=list(dict.fromkeys([*missing,*(v for v in located if v not in matched)]))
        detail='、'.join(missing) if missing else '无未定位号'
        if groups:detail+='；'+'；'.join(groups)
        text=f"{row['level']} 单元号待核对：图上读到 {len(row['labels'])} 个号，现有 {row['actual']} 间，差 {row['delta']:+d}；尚未核实 {detail}"
        if answer.get('reason'):text+='；'+answer['reason']
        notes.append(dict(path='unit_count/'+row['level'],reason=text,labels=row['labels'],unverified=missing))
        # Large confirmed shortfalls retain the user's must-fix rule. A short
        # weak read cannot make a larger floor fail or force a merge.
        confirmed=answer.get('status')=='清楚' and set(row['labels'])<=located and not re.search('漏|局部|部分|不全',answer.get('reason',''))
        if not row['podium'] and answer.get('status')!='资料冲突' and abs(row['delta'])>2 and (row['delta']>0 or confirmed):
            reply.setdefault('errors',[]).append(text);reply['passed']=False
    R.write(ws/'read/unit-counts.json',[{k:v for k,v in r.items() if k!='rooms'} for r in checks])
    if notes:
        path=ws/'uncertainties.json';doubts=R.read(path) if path.exists() else []
        doubts=[v for v in doubts if not str(v.get('path','')).startswith('unit_count/')]+notes
        R.write(path,doubts)
        reply['review']=list(dict.fromkeys([*reply.get('review',[]),*(v['reason'] for v in notes)]))
    return reply


def recount(ws, audit):
    """The closing session redraws rooms after the reading made its own check. Count again, so that a change with no
    effect does not pass for a repair. The session and the notes learn of it; delivery is never held back."""
    if not audit.get('published') or not (ws/'read/closeout.json').exists():return
    path=ws/'uncertainties.json'
    if path.exists():
        doubts=R.read(path);kept=[v for v in doubts if not str(v.get('path','')).startswith('unit_count/')]
        if kept!=doubts:R.write(path,kept)
    reply=finish_review(ws,dict(errors=[],review=[]))
    audit['unit_mismatch']=reply['errors']
    audit['review']=list(dict.fromkeys([*audit.get('review',[]),*reply['review']]))


def plan_names(value):
    """Keep a label only when the plan answer actually supplied its location."""
    plan=value.get('plan',{})
    rooms=plan.get('rooms')
    if not isinstance(rooms,dict):return
    for name,spec in list(rooms.items()):
        if not isinstance(spec,dict):continue
        label=spec.get('unit_label')
        if not identifier(label) or not any(k in spec for k in ('box','blocks')):continue
        target='单元 '+label
        if target in rooms:continue
        rooms[target]={k:v for k,v in spec.items() if k!='unit_label'};rooms.pop(name)


def published_name(source_name, default):
    match=re.search(rf'(?:^|:)单元\s+({TOKEN}(?:-{TOKEN})?)(?=\s|_|$)',source_name)
    return default+'（单元 '+match[1]+'）' if match and identifier(match[1]) else default


def prepare_rooms(plans):
    """Keep every piece when a materialised outline separates at a millimetre seam.

    The existing snapper accepts single polygons. Core declarations and all
    plans outside this unit repair remain untouched.
    """
    for key,plan in plans.items():
        if not materialized(key,plan):continue
        rooms=plan.get('rooms',{})
        for name,(role,region) in list(rooms.items()):
            if region is None or region.geom_type=='Polygon':continue
            rooms.pop(name)
            for n,part in enumerate(sh.get_parts(region),1):
                if part.geom_type=='Polygon' and part.area>.000001:
                    target=name if n==1 else name+' 分块'+str(n)
                    while target in rooms:target+=' 续'
                    rooms[target]=(role,part)


def fixed_rooms(key, plan):
    """These are already landed coordinates, not another freehand observation."""
    return set(plan.get('rooms',{})) if materialized(key,plan) else set()


def materialized(key,plan):
    return str(plan.get('raw',plan).get('why','')).startswith('单元核数：')


def coupling_plans(plans):
    """A scoped copy borrows its original core; it contributes no extra core vote."""
    return {key:p for key,p in plans.items() if not (key.startswith('unit_') and materialized(key,p))}


def alignment_view(building):
    """Preserve drawing support counts when one floor gets a room-only copy.

    Choosing a different reference drawing merely because a shared template
    became four scoped templates would move unrelated floors' cores.
    """
    from types import SimpleNamespace
    levels=[]
    for level in building.levels:
        key=level['template'];plan=building.plans.get(key,{})
        source=plan.get('raw',{}).get('core')
        if key.startswith('unit_') and materialized(key,plan) and isinstance(source,str):
            levels.append(dict(level,template=source))
        else:levels.append(level)
    return SimpleNamespace(plans=building.plans,levels=levels,stats=building.stats,review=building.review)


def support_counts(building):
    from collections import Counter
    return Counter(l['template'] for l in alignment_view(building).levels)


def save_only(ws, before, data, rows, number, conflicts):
    """A unit-only reply cannot renormalise unrelated old declarations."""
    if not rows or any(r['job'].get('kind')!='unit_count' for r in rows):return False
    if data!=before:R.write(ws/'building.json',data)
    R.write(ws/f'read/repair{number}-conflicts.json',conflicts)
    return True
