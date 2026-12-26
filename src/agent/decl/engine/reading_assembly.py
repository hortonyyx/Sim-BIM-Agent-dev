"""Compile accepted observations into an editable declaration."""
from collections import defaultdict
from copy import deepcopy
import re

import shapely as sh

import readers as R
import merge as M
import paper
from merge import AnswerError, plan_answer
import reading_common as C
import reading_questions as Q
import reading_votes as V
import reading_records as E
import reading_policy as policy


def settle_blocks(value, plan, drawing):
    """Uses given by block number land on a unit draft. An open floor, or one with no draft, turns them into rooms."""
    rooms, major = plan['rooms'], value.get('major_use')
    known = major not in (None, 'unknown.general', 'mixed')
    rest = any(isinstance(spec, list) and spec and spec[-1] == 'rest' for spec in rooms.values())
    if value.get('mode') != 'open':
        if not plan.get('draft') and not rest and known:
            plan['draft'] = major
        if plan.get('draft') or not plan.get('use'):
            return
    elif not rest and known:
        rooms['主要空间' if '主要空间' not in rooms else '其余空间'] = [major, 'rest']
    numbers = M.blocks.numbers
    taken = {token for spec in rooms.values() if isinstance(spec, dict) and 'blocks' in spec for token in numbers(spec['blocks'])}
    joined = {token: n for n, group in enumerate(plan.get('join') or []) for token in numbers(group)}
    together = defaultdict(list)
    for key, role in (plan.pop('use', None) or {}).items():
        for token in numbers(key):
            if token not in taken:
                together[role, joined.get(token, token)].append(token)
    for (role, _), tokens in together.items():
        rooms['exception_'+tokens[0]] = dict(role=role, blocks=tokens, merge=True)
    plan.pop('draft', None)
    plan.pop('join', None)
    plan['drop'] = [b['id'] for b in drawing.get('blocks', [])]


def assemble(ws, state, rows):
    pk = R.read(ws/'pack/pack.json')
    resolved = R.read(ws/'read/resolved.json')
    selected = []
    for source, drawings in C.source_drawings(pk).items():
        votes = [r['value'].get('drawing') for r in rows if r['job']['kind']=='source_choice' and r['job']['target']==source]
        if votes:
            chosen = V.majority(votes, state['profile']['readers']['source_choice']['quorum'])
            if chosen not in {d['id'] for d in drawings}:
                policy.unresolved(state, '同源裁图选择未达到多数：'+source+'，暂用首选裁图', drawing=source)
                chosen = drawings[0]['id']
            selected.append(chosen)
        else:
            selected.extend(d['id'] for d in drawings if d['id'] in resolved.get('selected_drawings',[x['id']for x in pk['drawings']]))
    resolved['selected_drawings'] = selected
    all_drawings = {d['id']:d for d in pk['drawings']}
    pk = C.active_pack(pk, resolved)
    groups = defaultdict(list)
    for row in rows:
        groups[row['job']['kind'], row['job']['target']].append(row)
    resolved['major_uses']={did:groups['plan',did][0]['value'].get('major_use')for did in selected if groups['plan',did]}
    for did, options in resolved['alignment'].items():
        votes = [r['value'].get('choice') for r in groups['align_choice', did]]
        n = state['profile']['readers']['align_choice']['repeats']
        if len(votes) == n and len(set(votes)) == 1:
            resolved['ups'][did] = next((o['up'] for o in options if o['choice'] == votes[0]), options[0]['up'])
    levels, bindings = V.layer_vote(ws, state, rows)
    if (ws/'read/level-decision.json').exists():
        resolved['level_skipped_ids'] = R.read(ws/'read/level-decision.json').get('skipped_ids', [])
    for row in rows:
        if row['job']['kind'] == 'binding':
            from declare import ids
            for binding in row['value'].get('bindings', []):
                for name in ids(binding['levels']):
                    bindings.setdefault(name, binding['image'])
    scopes = C.scope_map(pk, resolved)
    from declare import ids
    for did, scope in scopes.items():
        try:
            for name in ids(scope):
                if did in resolved.get('user_bindings',{}):bindings[name]=did
                else:bindings.setdefault(name, did)
        except (ValueError, TypeError):
            pass
    plans, uncertainties = {}, []
    for d in pk['drawings']:
        did = d['id']
        items = groups['plan', did]
        if items:
            value = items[0]['value']
        else:
            policy.unresolved(state, '平面 '+did+' 分区未读出，保留已确认核心及未定主要空间', plan=R.plan_key(did), drawing=did)
            value = dict(plan=dict(rooms={'主要空间':['unknown.general','rest']}))
        p = deepcopy(value['plan'])
        rooms = p.setdefault('rooms', {})
        settle_blocks(value, p, d)
        for i, region in enumerate(value.get('public_regions', [])):
            rooms['public_'+str(i)] = ([region['role'], *region['box']] if 'box' in region
                                      else dict(role=region['role'], blocks=region['blocks'], merge=True))
        p['image'], p['up'] = did, resolved['ups'][did]
        p.setdefault('drop', [])
        for block in d.get('blocks', []):
            if not block.get('hint'):
                continue
            poly = paper.geometry(paper.matrix(paper.frame(d)), sh.Polygon(block['outer']))
            if any(poly.intersection(sh.box(*r['box'])).area > .5*poly.area
                   for r in resolved['cores'][did]):
                p['drop'].append(block['id'])
        core = {}
        for n, room in enumerate(resolved['cores'][did]):
            target = rooms if room['role'] in ('toilet', 'plant') else core
            target[f'read_{did}_{room["role"]}_{n}'] = [M.ROLES[room['role']], *room['box']]
        p['core'] = core
        # Reader consensus fixes the paper-to-world transform. The compiler may
        # snap walls to this drawing, but must not independently shift it again.
        c = next(c for c in d['candidates'] if not c.get('mirror') and paper.up(c) == p['up'])
        x, y, X, Y = d['bbox_px']
        uv = [[x, y], [X, y], [x, Y]]
        p['anchors'] = [[*a, *b] for a, b in zip(uv, paper.project(paper.matrix(c), uv))]
        try:
            p = plan_answer(dict(plan=p,major_use=value.get('major_use')), d)['plan']
        except ValueError as error:
            # One floor plan that does not fit together keeps its cores; the rest of the building goes on.
            policy.unresolved(state, '平面 '+did+' 分区没能合进来：'+str(error), plan=R.plan_key(did), drawing=did)
            p.update(use={}, join=[], rooms={k:v for k,v in p['rooms'].items() if k.startswith('read_')})
            p['rooms']['主要空间'] = [value.get('major_use') or 'unknown.general', 'rest']
        plans[R.plan_key(did)] = p
    z = 0
    placed = defaultdict(list)
    for level in levels:
        z = level.get('z', z)
        did = bindings.get(level['id'])
        if did in resolved['cores']:
            level['plan'] = R.plan_key(did)
        else:
            segment = segment_at_height(resolved['missing_segments'],z,level['id'].startswith(('R','PH')))
            if segment:placed[segment['id']].append(level['id'])
            source_rows = groups['missing_use', segment['id']] if segment else []
            if not source_rows:
                policy.unresolved(state, '楼层 '+level['id']+' 没有分区或无图用途答案，请核定用途', plan='t_'+level['id'])
            answer = source_rows[0]['value'] if source_rows else dict(major_use='unknown.general')
            alias = answer.get('inherit')
            if isinstance(alias,str) and alias not in all_drawings:
                matches = [d['id'] for d in pk['drawings'] if alias.casefold() in {
                    str(v).casefold() for v in (d['id'],d['image'],d['file'],R.plan_key(d['id']))}]
                if len(matches)!=1:
                    raise AnswerError('沿用平面别名不能唯一归一：'+alias)
                answer = dict(answer,inherit=matches[0])
            if answer.get('inherit') in all_drawings:
                source_image = all_drawings[answer['inherit']]['image']
                chosen = next((d['id'] for d in pk['drawings'] if d['image']==source_image), None)
                if chosen:
                    answer = dict(answer, inherit=chosen)
            key = 't_'+level['id']
            resolved.setdefault('plan_uses', {})[key] = answer.get('major_use')
            source = R.plan_key(answer['inherit']) if answer.get('inherit') in resolved['cores'] else None
            if source and answer.get('layout') == 'same':
                p = {'$ref': source}
                # A full reference preserves toilets/plant as well as shafts.
                # Replace the inherited major rest only when the model changes use.
                old=next((r['value'].get('major_use')for r in groups['plan',answer['inherit']]),None)
                if answer['major_use']!=old:
                    p.update(major_use_override(plans[source],old,answer['major_use']))
            else:
                p = dict(rooms={'主要空间': [answer['major_use'], 'rest']})
                if source:
                    p['core'] = source
                    # Preserve ordinary service rooms in their original paper frame.
                    source_plan = plans[source]
                    p.update(image=source_plan['image'], up=source_plan['up'], anchors=source_plan['anchors'])
                    p['rooms'].update({k: v for k, v in source_plan['rooms'].items() if k.startswith('read_')})
            if answer.get('outline'):
                p['outline'] = answer['outline']
            if level['id'].startswith(('R', 'PH')):
                p['outline']=p.get('outline','mesh@'+str(round(z+level['h']*.5,3)))
                if answer['major_use']=='void.general':
                    p=dict(outline=p['outline'],rooms={})
                    if source:p['core']=source
            plans[key] = p
            level['plan'] = key
        level.pop('inferred', None)
        z += level['h']
    facades = defaultdict(list)
    for (kind, target), items in groups.items():
        if kind == 'ground':
            side = target.split(':')[0]
            for label, box in V.ground_vote(items, state['profile']['readers']['ground']['quorum']):
                lo, _, hi, height = box
                if label == 'door':
                    op = dict(door=[lo, hi], height=height)
                elif label in ('driveway', 'loading', 'shutter'):
                    field = 'open' if label == 'driveway' else 'loading'
                    op = {field: [lo, hi], 'height': height, 'purpose': label}
                elif label in ('window', 'shop_glass'):
                    op = dict(window=[0, height], **{'from': lo, 'to': hi, 'width': hi-lo, 'pitch': hi-lo+1})
                else:
                    continue
                op['levels'] = 'G'
                facades[side].append(op)
        elif kind == 'upper':
            observed = [item['value'] for item in items if 'parts' in item['value']]
            if observed or '"parts"' in state['profile']['prompts']['upper']:
                import reading_upper
                operations, doubts = reading_upper.reconcile(
                    observed, R.read(ws/'pack/rows.json'), pk['bounds'], target,
                    levels, state['profile']['readers']['upper']['repeats'], pk.get('ground_top'))
                facades[target].extend(operations)
                uncertainties.extend(doubts)
            upper = [l['id'] for l in levels if l['id'] != 'G']
            for item in items:
                for op in item['value'].get('operations', []):
                    if any(k in op for k in ('door', 'open', 'loading')):
                        uncertainties.append(dict(path='upper/'+target, reason='上部题越界读首层', detail=op))
                        continue
                    facades[target].append(dict(op, levels=op.get('levels', upper)))
    for row in rows:
        for issue in row['value'].get('entry_issues', []) if isinstance(row['value'], dict) else []:
            uncertainties.append(dict(path=row['job']['kind']+'/'+row['job']['target']+'/'+issue['path'],
                reason=issue['reason']+'。改法：'+issue['action'], code=issue['code'], status=issue['status'], source=row['answer']))
        for doubt in row['value'].get('uncertain', []) if isinstance(row['value'], dict) else []:
            uncertainties.append(dict(path=row['job']['kind']+'/'+row['job']['target'], reason=doubt,
                                      source=row['answer']))
    # Segments were asked by height; the voted table decides which floors they are.
    for segment in resolved['missing_segments']:
        segment['levels'] = placed[segment['id']]
    resolved['table_doubt'] = V.table_doubt(rows, levels)
    data = dict(levels=levels, plans=plans, facades=dict(facades),**E.records(pk,resolved,rows,state['profile'],levels))
    built = {n for level in levels for n in ids(level['id'])}
    for did, scope in scopes.items():
        try:
            absent = [n for n in ids(scope) if n not in built and re.fullmatch(r'[BF]\d+', n)]
        except (ValueError, TypeError):
            continue
        if absent:
            image = next(d['image'] for d in pk['drawings'] if d['id'] == did)
            data['guesses'].append(E.human(f"{pk.get('captions',{}).get(image,did)} 写明是 {E.floors_text(ids(scope))} 的平面，按外观分层没有 {E.floors_text(absent)}，请核对层数", state['profile']))
    import reading_units
    caption_changes = reading_units.bind_captions(data, pk, resolved)
    if caption_changes:R.write(ws/'read/unit-caption-bindings.json',caption_changes)
    data, unused = C.active_templates(data)
    import storey_physics
    storey_physics.apply_decks(data, pk, uncertainties)
    import level_evidence as L
    uncertainties.extend(L.audit(levels, resolved['facts'], scopes, data['plans'],pk))
    if (ws/'read/level-decision.json').exists():
        uncertainties.extend(dict(path='levels/numbering',reason=n) for n in R.read(ws/'read/level-decision.json').get('numbering_uncertain',[]))
    if (ws/'read/level-decision.json').exists() and R.read(ws/'read/level-decision.json').get('automatic'):
        decision = R.read(ws/'read/level-decision.json')
        data.setdefault('facts', []).append(dict(say=decision['reason'], source='图注层高与网格主屋面对照'))
    if not any(p.get('image') for p in data['plans'].values()) and pk['drawings']:
        R.write(ws/'read/coverage-error.json', dict(reason='全部有图分区答案未被层表使用', unused=unused))
        C.unresolved(state, '全部有图分区答案未使用，请核定楼层绑定；见 read/coverage-error.json')
    import reading_photos
    reading_photos.apply(ws, data, rows, uncertainties, state)
    R.write(ws/'building.json', data)
    R.write(ws/'uncertainties.json', uncertainties)
    R.write(ws/'read/resolved.json', resolved)
    R.write(ws/'read/unused-templates.json', unused)
    return data


def coverage_request(ws, state, rows):
    levels, bindings = V.layer_vote(ws, state, rows)
    resolved = R.read(ws/'read/resolved.json')
    pk = R.read(ws/'pack/pack.json')
    known = set(resolved['cores'])
    scope_known = [v for v in C.scope_map(pk, resolved).values() if v and re.fullmatch(r'(?:G|[BF]\d+|RF)(?:[-–](?:G|[BF]\d+|RF))?', str(v))]
    inherited = [r['value'].get('inherit') for r in rows if r['job']['kind'] == 'missing_use']
    if any(d in known for d in bindings.values()) or scope_known or any(d in known for d in inherited):
        return None
    profile = state['profile']
    profile['prompts'].setdefault('binding', '代码发现：有图分区答案全部未绑定楼层，会丢失梯井厕。图一是可用平面，图二立面。请按事实、外形退台与相邻高度，指定有图平面能沿用的楼层范围。无明确层号可推断并标inferred，屋顶及无证据地下层不要强套。输出{"bindings":[{"image":"图号","levels":"范围"}],"inferred":true,"evidence":[],"uncertain":[]}。只处理这处缺口，不重写分区。')
    profile['readers'].setdefault('binding', dict(repeats=1))
    plans = [dict(id=d['id'], major_use=next((r['value'].get('major_use') for r in rows
                 if r['job']['kind']=='plan' and r['job']['target']==d['id']), None)) for d in pk['drawings']]
    a = R.assets(ws)
    gallery = R.montage([a[1][d['id']]['annotated'] for d in pk['drawings']], ws/'read/assets/binding-options.jpg', 2400)
    q = Q.question(ws, profile, 'binding', 'coverage', [gallery, a[2]['elevations']],
                 dict(plans=plans, levels=C.compressed_levels(levels), facts=resolved['facts']))
    return Q.manifest(ws, 'binding', [q], state)


def segment_at_height(segments,z,roof=False):
    """The asked segment at this height; a floor that moved between segments takes the nearest one of its kind."""
    matches=[s for s in segments if s['z'][0]-.1<=z<s['z'][1]+.1]
    if matches:return min(matches,key=lambda s:abs(s['z'][0]-z))
    alike=[s for s in segments if str((s.get('levels') or ['F'])[0]).startswith(('R','PH'))==roof]
    return min(alike,key=lambda s:max(s['z'][0]-z,z-s['z'][1]),default=None)



def major_use_override(plan, old, new):
    """Apply an explicit new primary use while preserving unrelated exceptions."""
    patch={}
    if 'draft'in plan:patch['draft']=new
    if isinstance(plan.get('use'),dict):
        uses={key:new for key,role in plan['use'].items() if role==old}
        if uses:patch['use']=uses
    rooms={}
    for name,spec in plan.get('rooms',{}).items():
        if isinstance(spec,list)and spec and spec[0]==old:rooms[name]=[new,*deepcopy(spec[1:])]
        elif isinstance(spec,dict)and spec.get('role')==old:rooms[name]=dict(deepcopy(spec),role=new)
    if not rooms and 'draft'not in patch:rooms['主要空间']=[new,'rest']
    if rooms:patch['rooms']=rooms
    return patch

