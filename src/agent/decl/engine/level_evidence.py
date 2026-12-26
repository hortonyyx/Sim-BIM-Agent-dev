"""Printed storey constraints. Texture bands corroborate counts, never heights."""
from collections import defaultdict
from copy import deepcopy
import math
import re


def caption_scopes(pk):
    """Filename/title scopes describe labels, never a physical storey count."""
    out={}
    for source,title in pk.get('captions',{}).items():
        text=str(title)
        if re.search(r'cockloft|mezzanine|夹层|夾層|閣樓|阁楼',text,re.I):out[source]=['M'];continue
        if re.search(r'basement|地库|地庫|地下室',text,re.I):out[source]=['B1'];continue
        if re.search(r'ground|首层|首層|地面层|地面層',text,re.I):out[source]=['G'];continue
        hit=re.search(r'(?:^|[^a-z])(?:f|floors?[-_ ]?)0*(\d+)(?:\s*[-_~至到]\s*f?0*(\d+))?|(?<!\d)(\d+)\s*[-~至到]\s*(\d+)\s*(?:f|楼|樓|层|層)',text,re.I)
        if hit:
            a=int(hit[1] or hit[3]);b=int(hit[2] or hit[4] or a)
            if a<=b:
                out[source]=['F'+str(n) for n in range(a,b+1)]
                for extra in re.findall(r'(?:and|及|和|、|,)\s*[-_ ]?f?0*(\d+)',text,re.I):
                    name='F'+str(int(extra))
                    if name not in out[source]:out[source].append(name)
    return out


def pack_facts(pk):
    """Consume already-read facts and legible caption OCR, never invent text."""
    facts=deepcopy(pk.get('level_facts') or {})
    scopes=caption_scopes(pk)
    for source,labels in pk.get('labels',{}).items():
        if not isinstance(labels,list):continue
        for item in labels:
            if not isinstance(item,(list,tuple)) or not item:continue
            text=str(item[0])
            if not re.search(r'层高|層高|楼高|樓高|净高|淨高|樓底高度|楼底高度|floor.to.floor|clear\s*height',text,re.I):continue
            f=dict(kind='height',quantity='clear_height' if re.search(r'净|淨|樓底|楼底|clear',text,re.I) else 'floor_height',
                   scope_ids=scopes.get(source,[]),text=text)
            if f['scope_ids'] and metres(f) is not None:
                facts.setdefault(source,dict(scope_ids=scopes[source],facts=[])).setdefault('facts',[]).append(f)
    return facts


def names(value):
    from declare import ids
    try:
        return list(ids(value.replace('/', ',') if isinstance(value, str) else value or []))
    except (ValueError, TypeError):
        return []


def number(value):
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def metres(fact):
    """Keep mixed inch fractions (7½ means 7.5), and reject unreadable values."""
    text = str(fact.get('text', '')).translate(str.maketrans({'′': "'", '’': "'", '″': '"'}))
    if '\ufffd' in text or '?' in text:
        return None
    for char, fraction in [('½', '.5'), ('¼', '.25'), ('¾', '.75')]:
        text = text.replace(char, fraction)
    imperial=re.search(r'(\d+(?:\.\d+)?)\s*(?:英尺|呎|尺)\s*(?:[-—]\s*)?(\d+(?:\.\d+)?)?\s*(?:英寸|吋|寸)?',text)
    if imperial:
        return (float(imperial[1])*12+float(imperial[2] or 0))*.0254
    hit = re.search(r"(?<![\d.\-])(\d+(?:\.\d+)?)\s*'\s*[-—]?\s*(\d+(?:\.\d+)?)?\s*\"?", text)
    if hit:
        return (float(hit[1])*12+float(hit[2] or 0))*.0254
    unit = str(fact.get('unit') or '').lower()
    value = number(fact.get('value'))
    if value is None:
        hit = re.search(r'(?<![\d.])([+\-]?\d+(?:\.\d+)?)\s*(mm|毫米|米|m)(?![a-z])', text, re.I)
        if hit:
            value, unit = float(hit[1]), hit[2].lower()
        elif fact.get('kind')=='elevation' and re.fullmatch(r'[+\-]?\d+(?:\.\d+)?',text.strip()):
            value=float(text.strip())
    if value is None:
        return None
    if unit in ('m', '米') or not unit and fact.get('kind') == 'elevation':
        return value
    if unit in ('mm', '毫米'):
        return value/1000
    if unit in ('ft', '英尺', '呎'):
        return value*.3048
    return None


def collect(facts):
    heights, elevations = defaultdict(list), defaultdict(list)
    clear_heights = defaultdict(list)
    slabs = defaultdict(list)
    sequences, scopes, units, skipped, unit_gaps, sections = [], {}, [], set(), [], []
    for source, answer in facts.items():
        if not isinstance(answer, dict):
            continue
        scopes[source] = names(answer.get('scope_ids'))
        section=answer.get('section')
        if isinstance(section,list) and section and all(isinstance(r,dict) and r.get('relative_height') in ('tall','standard','unclear') for r in section):
            sections.append(dict(source=source,rows=section))
        seq = answer.get('sequence')
        if isinstance(seq, list) and 'G' in seq and len(set(map(str, seq))) == len(seq) and all(
                re.fullmatch(r'G|[BF]\d+|RF\d*|M\d*', str(n)) for n in seq):
            if seq not in sequences:
                sequences.append(seq)
        skipped.update(n for n in names(answer.get('skipped_ids')) if re.fullmatch(r'F\d+', n))
        for f in answer.get('facts') or []:
            if not isinstance(f, dict):
                continue
            if f.get('kind') == 'unit':
                units.append(dict(source=source, text=f.get('text')))
                text = str(f.get('text') or '')
                # A list of unit labels can corroborate omitted storey labels;
                # dimensions, loads and alphanumeric parking IDs cannot.
                if re.fullmatch(r'[\d\s,，、;；]+', text):
                    ns = {int(v) for v in re.findall(r'\d+', text)}
                    if len(ns) >= 6 and min(ns) == 1:
                        unit_gaps.append(sorted(set(range(1,max(ns)+1))-ns))
            clear = f.get('quantity') == 'clear_height' or bool(re.search(r'净高|淨高|净空|淨空|樓底高度|楼底高度|clear\s*height|floor.to.ceiling', str(f.get('text','')), re.I))
            target = slabs if f.get('quantity')=='slab_thickness' else clear_heights if clear else heights if f.get('quantity') == 'floor_height' else elevations if f.get('kind') == 'elevation' else None
            if target is None:
                continue
            value = metres(f)
            if value is None or target is not elevations and value <= 0:
                continue
            for n in names(f.get('scope_ids')):
                target[n].append(dict(value=round(value, 6), source=source, text=f.get('text')))
                thickness=number(f.get('slab_thickness_m'))
                if clear and thickness is not None and thickness>0:
                    slabs[n].append(dict(value=thickness,source=source,text=f.get('text')))
    def unique(table):
        return {n: rows[0]['value'] for n, rows in table.items()
                if max(r['value'] for r in rows)-min(r['value'] for r in rows) <= .01}
    h, e = unique(heights), unique(elevations)
    conflicts = [dict(quantity=k, id=n, observations=rows) for k, t in [('floor_height', heights), ('elevation', elevations)]
                 for n, rows in t.items() if n not in (h if k == 'floor_height' else e)]
    sequence = max(sequences, key=len, default=[])
    nums = [int(n[1:]) for n in sequence if re.fullmatch(r'F\d+', n)]
    if nums:
        skipped.update('F'+str(i) for i in range(1, max(nums)+1) if i not in nums)
    # A printed single floor is stronger than an omitted number in a range.
    explicit = {n for scope in scopes.values() if len(scope) == 1 for n in scope}
    skip_conflicts = sorted(skipped & explicit)
    skipped.difference_update(explicit)
    return dict(heights=h, clear_heights=unique(clear_heights), clear_height_sources=dict(clear_heights),
                slab_thicknesses=unique(slabs),
                elevations=e, height_sources=dict(heights), elevation_sources=dict(elevations),
                conflicts=conflicts, sequence=sequence, skipped=sorted(skipped),
                skip_conflicts=skip_conflicts, scopes=scopes, units=units, unit_gaps=unit_gaps,sections=sections)


def above(row):
    return not row['id'].startswith(('B', 'R', 'PH', 'UR'))


def mesh_height(pk, raw):
    hint = pk.get('level_hints') or {}
    roof = next((z for z, why in zip(hint.get('z', []), hint.get('why', [])) if why == '主屋面'), None)
    if roof is None:
        return None
    ground = next((r.get('z', 0) for r in raw if r['id'] == 'G'), 0)
    return roof-ground


def printed_candidate(raw, ev, rise):
    h, e = ev['heights'], ev['elevations']
    if not (h or ev.get('clear_heights') or len(e) >= 2 or ev['skipped'] or ev['sequence']):
        return None
    lookup = {r['id']: r for r in raw}
    seq = [n for n in ev['sequence'] if not n.startswith('B')]
    known = {n for scope in ev['scopes'].values() for n in scope} | set(h) | set(e)
    if not seq:
        seq = [r['id'] for r in raw if above(r)]
    # A mezzanine is a physical storey, even when the geometric detector missed it.
    mezz = sorted(n for n in known if re.fullmatch(r'M\d*',n) and n not in seq)
    for n in reversed(mezz):
        seq.insert(seq.index('G')+1 if 'G' in seq else 0,n)
    highest = max((int(n[1:]) for n in known if re.fullmatch(r'F\d+', n)), default=0)
    seq_high = max((int(n[1:]) for n in seq if re.fullmatch(r'F\d+', n)), default=0)
    seq = [n for n in seq if not n.startswith(('R', 'PH'))]
    seq += ['F'+str(i) for i in range(seq_high+1, highest+1) if 'F'+str(i) not in ev['skipped']]
    seq = [n for n in seq if n not in ev['skipped']]
    rows = []
    for n in seq:
        # When thickness is unknown this is an explicit hypothesis. enrich()
        # and preparation retain the companion thickness instead of calling
        # a clear height a printed floor-to-floor dimension.
        clear=ev.get('clear_heights',{}).get(n)
        thickness=ev.get('slab_thicknesses',{}).get(n,ev.get('slab_hypothesis',.2))
        r = dict(id=n, h=h.get(n, clear+thickness if clear else lookup.get(n, {}).get('h', rise)))
        rows.append(r)
    if not rows:
        return None
    provenance = {r['id']: '图上写明' if r['id'] in h else '拟合' for r in rows}
    provenance.update({n:'净高加假定板厚，待核' for n in ev.get('clear_heights',{}) if n in seq and n not in h})
    provenance.update({n:'净高加图注板厚' for n in ev.get('clear_heights',{}) if n in seq and n in ev.get('slab_thicknesses',{}) and n not in h})
    constraints = []
    anchors = [(i, e[r['id']]) for i, r in enumerate(rows) if r['id'] in e]
    for (i, low), (j, high) in zip(anchors, anchors[1:]):
        span = rows[i:j]
        free = [r for r in span if r['id'] not in h]
        remaining = high-low-sum(r['h'] for r in span if r['id'] in h)
        if high <= low or remaining <= 0 and free or not free and abs(remaining) > .01:
            constraints.append(dict(from_id=rows[i]['id'], to_id=rows[j]['id'], conflict=True, delta_m=round(remaining,6)))
            continue
        # Endpoints constrain a sum; equal division is an explicit hypothesis.
        for r in free:
            r['h'] = round(remaining/len(free), 6)
            provenance[r['id']] = '由两处标高推出'
        constraints.append(dict(from_id=rows[i]['id'], to_id=rows[j]['id'], span_m=round(high-low,6),
                                count=j-i, distribution='未标层高的层暂均分；标高只约束合计'))
    ground = next((r.get('z', 0) for r in raw if r['id'] == 'G'), 0)
    rows[0]['z'] = ground
    roofs = [dict(id=r['id'], h=r['h']) for r in raw if r['id'].startswith(('R','PH'))]
    provenance.update({r['id']:'拟合' for r in roofs})
    return dict(levels=rows+roofs, hypothesis='按图注排地上层；未写明的高度为拟合，不含地库',
                provenance=provenance, elevation_constraints=constraints, printed=True)


def enrich(choices, pk, raw, facts):
    # Keep preparation's genuinely different phase/datum hypotheses when the
    # later reader asks for choices. Recreating only the first JSON table and
    # deleting a seam would otherwise silently discard the second proposal.
    prepared=pk.get('level_drafts') or []
    if prepared:
        hypotheses=[dict(levels=deepcopy(t['levels']),hypothesis=t['reason'],
                         provenance={r['id']:'备料拟合，待读图' for r in t['levels']}) for t in prepared[:2]]
        choices=[*hypotheses,*choices[:1]]
        for i,c in enumerate(choices):c['choice']='ABCD'[i]
    ev = collect(facts)
    ev['terraces']=[dict(source=source,scope=names(f.get('scope_ids') or a.get('scope_ids')),text=f.get('text'))
                    for source,a in facts.items() for f in a.get('facts',[]) if isinstance(f,dict) and re.search(r'FLAT ROOF|平台|露台',str(f.get('text','')),re.I)]
    numbering_support = None
    maximum = max((int(n[1:]) for scope in ev['scopes'].values() for n in scope if re.fullmatch(r'F\d+',n)), default=0)
    physical = sum(bool(re.fullmatch(r'F\d+',r['id'])) for r in raw)
    for gaps in ev['unit_gaps']:
        gaps = [i for i in gaps if i <= maximum]
        if maximum > physical and len(gaps) == maximum-physical and gaps:
            numbering_support = dict(unit_missing_numbers=gaps, highest_caption=maximum, geometric_upper_count=physical,
                                     status='单位缺号与楼号和物理层数差额相同；跳号候选待读图选择')
            ev = dict(ev, skipped=sorted(set(ev['skipped']) | {'F'+str(i) for i in gaps}))
            break
    rise = (pk.get('level_hints') or {}).get('rise') or raw[0]['h']
    printed = printed_candidate(raw, ev, rise)
    if printed:
        if numbering_support:
            printed['numbering_support'] = numbering_support
        # Four choices are the reader contract. Keep three geometric alternatives.
        choices = choices[:3]
        choices.append(dict(printed, choice='ABCD'[len(choices)]))
        if set(ev.get('clear_heights',{}))-set(ev.get('slab_thicknesses',{})):
            companion=printed_candidate(raw,dict(ev,slab_hypothesis=.3),rise)
            printed['hypothesis']='图注净高加0.20m板厚假设；板厚待核'
            companion['hypothesis']='图注净高加0.30m板厚假设；板厚待核'
            choices=choices[:2]+[dict(printed,choice='C'),dict(companion,choice='D')]
    ranges = [s for s in ev['scopes'].values() if len(s)>1 and all(re.fullmatch(r'F\d+', n) for n in s)]
    # Only range captions can locate the first repeated plan. A named single
    # floor alone does not claim a standard floor starts there.
    start = min((min(s, key=lambda n:int(n[1:])) for s in ranges), key=lambda n:int(n[1:]), default=None)
    active = bool(printed or ev['conflicts'] or ev['skip_conflicts'] or start)
    if not active:
        import storey_physics
        return storey_physics.constrain(choices, pk, raw, ev)
    total = mesh_height(pk, raw)
    bands = pk.get('storeys') or []
    band = max(bands, key=lambda b:b.get('bands',0), default={})
    band_start = (band.get('z') or [None])[0]
    for c in choices:
        z, positions = 0, {}
        for r in c['levels']:
            z = r.get('z', z)
            positions[r['id']] = z
            z += r['h']
        main = [r for r in c['levels'] if above(r)]
        height = sum(r['h'] for r in main)
        matched = sum(abs(r['h']-ev['heights'][r['id']]) <= .03*ev['heights'][r['id']]
                      for r in main if r['id'] in ev['heights'])
        c['evidence'] = dict(floor_count=len(main), upper_count=sum(r['id'].startswith('F') for r in main),
                             window_rows=[dict(z=b.get('z'), count=b.get('bands'), kind=b.get('kind'), sides=b.get('sides')) for b in bands],
                             standard_caption_lowest=start, standard_candidate_z=positions.get(start),
                             regular_band_start_z=band_start,
                             standard_band_delta_m=round(positions[start]-band_start,6) if start in positions and band_start is not None else None,
                             printed_height_matches=matched, printed_height_count=sum(not n.startswith('B') for n in ev['heights']),
                             above_height_m=round(height,6), mesh_main_roof_height_m=total,
                             mesh_delta_m=round(height-total,6) if total else None,
                             mesh_delta_percent=round(100*(height-total)/total,4) if total else None,
                             skipped_ids=ev['skipped'], numbering_conflicts=ev['skip_conflicts'], unit_number_evidence=ev['units'],
                             numbering_support=numbering_support,
                             conflicts=ev['conflicts'])
        c.setdefault('provenance', {r['id']:'拟合' for r in c['levels']})
        c['basement_note'] = dict(printed_ids=sorted({n for n in ev['sequence'] if n.startswith('B')}|
                                                   {n for ns in ev['scopes'].values() for n in ns if n.startswith('B')}),
                                  confidence='低；独立记录，地下层高度不得从地上推断')
        complete = printed is not None and c.get('printed') and all(r['id'] in ev['heights'] for r in main)
        known = {n for scope in ev['scopes'].values() for n in scope if not n.startswith(('B','R','PH'))}
        if (complete and total and abs(height-total)/total < .02-1e-12 and not ev['conflicts']
                and not ev['skip_conflicts'] and known <= {r['id'] for r in main}
                and not any(t.get('conflict') for t in c.get('elevation_constraints',[]))):
            c['automatic'] = True
            c['decision_reason'] = f'地上 {len(main)} 层层高全部图上写明；合计 {height:.4f}m，网格主屋面 {total:.4f}m，差 {100*abs(height-total)/total:.3f}% < 2%；代码直接采用'
    import storey_physics
    return storey_physics.constrain(choices, pk, raw, ev)


INSTRUCTION = ('各候选 evidence 是事实对照，provenance 逐行区分图上写明、由两处标高推出和拟合。'
               '层数与窗排数分别核对，一层可有两排窗，两层可共一片玻璃。'
               '尺寸标注和剖面用于高度，网格用于主屋面总高与轮廓，贴图和照片只数层、认窗带。'
               '核对图注最低标准层在各候选的标高与规律窗带起点。'
               '图上写明的数只在资料矛盾且另一边依据明显更足时才可不照，并说明理由。'
               '最高楼号大于实际层数时先查小剖面序列和单位号的明确跳号证据，不默认连续。'
               '可用 changes 的 id 保留楼号并用 remove/add 改行；明确的 skipped_ids 可写在答案中。'
               '先联合标高差、露出平屋面、总高、窗排和小剖面的高矮关系试物理层数，不能把楼号差当层数。标准层与稳定窗排应相差不超过5%，余高给有依据的裙楼相邻高层。'
               'joint_checks逐项列出标高差、露出平屋面和窗排的数值差；只有无法共同满足时才按窗排保留标准层并列出冲突。'
               '跳号位置没有证据时优先考虑4、13、14，保留连续范围图，必须写进待核对；不能为楼号拉伸层高。'
               '净高须加板厚；板厚未标时保留不同板厚的候选，不把净高直接写成层高。'
               '地库及夹层有图就列出，未标高度独立待核，不从地上均分。'
               '首层按主要临街入口门槛，并注明面向和依据；各街面不等高须保留另一基准。'
               '楼板应落在相邻窗排间，不切门洞、店面或招牌下玻璃；店面连招牌横披算同层。')


def audit(levels, facts, scopes=None, plans=None, pack=None):
    ev = collect(facts)
    issues = []
    lookup = {r['id']:r for r in levels}
    if pack:
        import storey_physics
        z=0
        for row in levels:
            z=row.get('z',z)
            spacing=storey_physics.spacing(pack,z+row['h']/2)
            repeated=sum(abs(r['h']-row['h'])<.01 for r in levels)>=3
            if spacing and spacing['stable'] and repeated and row['id'].startswith('F') and row['id'] not in ev['heights'] and abs(row['h']/spacing['rise']-1)>.05:
                issues.append(dict(path='levels/'+row['id'],reason='重复层层高与稳定窗排间距相差超过5%',height_m=row['h'],window_rise_m=spacing['rise']))
            z+=row['h']
    z, anchors = 0, []
    for row in levels:
        z = row.get('z', z)
        if row['id'] in ev['elevations']:
            anchors.append((row['id'], z, ev['elevations'][row['id']]))
        z += row['h']
    for (low, local_low, printed_low), (high, local_high, printed_high) in zip(anchors, anchors[1:]):
        span = printed_high-printed_low
        if span <= 0 or abs((local_high-local_low)-span) > .03*span:
            issues.append(dict(path='levels/'+low+'-'+high, reason='层间总高与两处图注标高之差相差超过3%或标高矛盾',
                               printed_span_m=span, selected_span_m=round(local_high-local_low,6)))
    for n, observations in ev['height_sources'].items():
        if n not in lookup and not n.startswith('B'):
            issues.append(dict(path='levels/'+n, reason='图上写明层高的楼层未落到层表', observations=observations))
        for obs in observations:
            if n in lookup and abs(lookup[n]['h']-obs['value'])/obs['value'] > .03:
                issues.append(dict(path='levels/'+n, reason='层高与图上写明相差超过3%', printed_m=obs['value'], selected_m=lookup[n]['h'], source=obs['source']))
    for n,value in ev.get('clear_heights',{}).items():
        if n in lookup and lookup[n]['h']<=value+.01:
            issues.append(dict(path='levels/'+n,reason='图注明确为净高，层高还须加板厚',clear_height_m=value,selected_m=lookup[n]['h']))
    for conflict in ev['conflicts']:
        issues.append(dict(path='levels/'+conflict['id'], reason='图上写明的数互相矛盾', observations=conflict['observations']))
    for source, scope in (scopes or ev['scopes']).items():
        ns = names(scope)
        wanted = [n for n in ns if n not in ev['skipped'] and re.fullmatch(r'[BF]\d+|G|RF\d*|M\d*',n)]
        missing = [n for n in wanted if n not in lookup]
        if missing:
            issues.append(dict(path='levels/coverage', reason='图上写明的楼层图未落到层表', source=source, absent=missing))
        if plans is not None and wanted and not any(lookup.get(n,{}).get('plan') in plans and plans[lookup[n]['plan']].get('image') == source for n in wanted if n in lookup):
            issues.append(dict(path='levels/coverage',reason='图上写明的楼层图未被任何一层使用',source=source))
    return issues
