"""Answer validation and the frozen voting rules."""
from collections import Counter, defaultdict
from copy import deepcopy
from contextlib import nullcontext
import json
import math
import re

import numpy as np

import readers as R
import merge as M
import paper
from merge import AnswerError, plan_answer
import reading_common as C
import reading_records as E


def majority(values, quorum=None):
    if not values:
        return None
    key, n = Counter(C.compact(v) for v in values).most_common(1)[0]
    return json.loads(key) if n >= (quorum or len(values)//2+1) else None


def settle_orientation(options, votes, rule):
    """The outline decides when it separates the directions, otherwise the readers' majority does."""
    first, names, repeats = options[0], {o['choice']: o for o in options}, rule['repeats']
    counts = Counter(v for v in votes if v in names)
    winner, n = counts.most_common(1)[0] if counts else (None, 0)
    picked, half = names.get(winner), repeats / 2
    close = [o for o in options if o['max_error_m'] - first['max_error_m'] <= rule.get('tie_m', 0)]
    chosen = picked if n == repeats or n > half and picked in close else first
    face, doubt = dict(N='北', E='东', S='南', W='西')[chosen['up']], None
    if n > half and chosen is not picked:
        doubt = f'图纸朝向依据不足，多数读图判断与外形不一致，暂按外形取纸面上方朝{face}，请核对'
    elif n < repeats and len(close) > 1:
        doubt = (f'图纸朝向依据不足，有几个方向外形都对得上，'
                 f'{counts[chosen["choice"]]}/{repeats} 次判断为纸面上方朝{face}，请核对')
    return chosen, doubt


def resolve_first(ws, state, rows):
    pk = R.read(ws/'pack/pack.json')
    groups = defaultdict(list)
    for row in rows:
        groups[row['job']['kind'], row['job']['target']].append(row)
    cores, provenance = {}, {}
    for d in pk['drawings']:
        rooms = []
        for (kind, target), items in groups.items():
            if kind != 'core' or target.rsplit(':', 1)[0] != d['id']:
                continue
            runs = [M.snap(M.boxes(r['value']), d) for r in items]
            kept, rejected = M.vote(runs, state['profile']['readers']['core']['quorum'])
            provenance[target] = dict(kept=kept, rejected=rejected)
            for room in kept:
                if not any(M.iou(room['box'], r['box']) > .7 for r in rooms):
                    rooms.append(room)
        cores[d['id']] = rooms
    base_options = R.read(ws/'read/base-options.json')
    opts = base_options['options']
    orientation_votes = [r['value'].get('choice') for r in groups['orientation', base_options['base']]]
    chosen, orientation_doubt = settle_orientation(opts, orientation_votes, state['profile']['readers']['orientation'])
    facts = {r['job']['target']: r['value'] for r in rows if r['job']['kind'] == 'facts'}
    selected = []
    for source, drawings in C.source_drawings(pk).items():
        if len(drawings) == 1:
            selected.append(drawings[0]['id'])
            continue
        votes = [r['value'].get('drawing') for r in groups['source_choice', source]]
        if not votes:
            selected.extend(d['id'] for d in drawings)
            continue
        choice = majority(votes, state['profile']['readers']['source_choice']['quorum'])
        if choice not in {d['id'] for d in drawings}:
            raise AnswerError('同源裁图未形成多数：'+source)
        selected.append(choice)
    resolved = dict(cores=cores, provenance=provenance, facts=facts,
                    base=base_options['base'], ups={base_options['base']: chosen['up']},
                    orientation_votes=orientation_votes, orientation_doubt=orientation_doubt, selected_drawings=selected)
    resolved['building_use']=use_context(rows,state['profile']['readers'].get('building_use',{}).get('quorum',2))
    summary=next((r['value'] for r in rows if r['job']['kind']=='user_summary'),{})
    resolved.update(user_items=summary.get('items',[]),user_bindings=summary.get('bindings',{}))
    R.write(ws/'read/resolved.json', resolved)
    return resolved


def named_floors(ws, pk):
    """Floors that a caption or the user gives a drawing for, with that drawing's file name."""
    from declare import ids
    found={}
    if (ws/'read/resolved.json').exists():
        for did,scope in C.scope_map(pk,R.read(ws/'read/resolved.json')).items():
            try:names=[n for n in ids(scope) if re.fullmatch(r'[BF]\d+|M\d*',n)]
            except (ValueError,TypeError):continue
            image=next(d['image'] for d in pk['drawings'] if d['id']==did)
            for name in names:found.setdefault(name,pk.get('captions',{}).get(image,did))
    return found


def absent_floors(value, candidates, named):
    from declare import ids
    rows=next((c['levels'] for c in candidates if c['choice']==value['choice']),[])
    rows=[*rows,*(r for r in value.get('add') or [] if isinstance(r,dict) and r.get('id'))]
    built={n for r in rows for n in ids(r['id'])}-set(value.get('remove') or [])
    mezzanine=any(n.startswith('M') for n in built)
    candidate = next((c for c in candidates if c['choice']==value['choice']), {})
    skipped = set(candidate.get('skipped_ids',candidate.get('evidence', {}).get('skipped_ids', []) if candidate.get('printed') else []))
    return [n for n in named if n not in built and n not in skipped and not (n.startswith('M') and mezzanine)]


def off_sheet(plan, drawing, last):
    """Boxes use the printed metre grid. A pixel box falls off the sheet and would silently lose its room."""
    x,y,X,Y=paper.frame(drawing)['box'];slack=max(3,.05*max(X-x,Y-y));lost=[]
    for field in ('core','rooms'):
        entries=plan.get(field)
        for name,entry in entries.items() if isinstance(entries,dict) else []:
            if isinstance(entry,list) and len(entry)==5 and all(isinstance(v,(int,float)) for v in entry[1:]):
                a,b,A,B=entry[1:]
                if min(a,A)<x-slack or max(a,A)>X+slack or min(b,B)<y-slack or max(b,B)>Y+slack:lost.append((field,name))
    if lost and not last:
        raise AnswerError(f"房间坐标超出图纸：{'、'.join(str(n) for _,n in lost[:4])}。坐标按图上印的米格写，横 {x:.0f}–{X:.0f}、竖 {y:.0f}–{Y:.0f}，单位米，不用像素")
    for field,name in lost:plan[field].pop(name)
    return ['坐标超出图纸，未采用：'+'、'.join(str(n) for _,n in lost)] if lost else []


def rows_of(value, field, last, example, needed=(), numbers=()):
    """A list of objects whatever wrapper the reader chose. An entry that is no such object is asked once more, then left out."""
    items = value.get(field)
    items = [] if items is None else items if isinstance(items, list) else [items]
    good = []
    for item in items:
        if not isinstance(item, dict) or any(item.get(k) in (None, '') for k in needed):continue
        item = dict(item)
        for key in numbers:
            number = re.fullmatch(r'\s*(-?\d+(?:\.\d+)?)\s*m?\s*', str(item[key])) if key in item else None
            if number:item[key] = float(number[1])
            else:item.pop(key, None)
        good.append(item)
    if len(good) < len(items) and not last:
        raise AnswerError(f'{field} 每项写成对象，例如 {example}')
    value[field] = good


WORDS = dict(orientation=['choice'], align_choice=['choice'], level_choice=['choice'], source_choice=['drawing'],
             building_use=['major_use'], missing_use=['major_use'], plan=['mode', 'major_use'])
ROWS = dict(facts=[('facts', '{"kind":"floor","text":"图上原文"}', ('text',), ())],
            upper=[('operations', '{"drop":["编号"]}', (), ())],
            ground=[('openings', '{"kind":"door","from":3.1,"to":5.0,"height":2.4}', ('kind',), ('from', 'to', 'height'))],
            binding=[('bindings', '{"image":"图号","levels":"F3"}', ('image', 'levels'), ())],
            plan=[('public_regions', '{"role":"circulation.lift_lobby","blocks":[13]}', ('role',), ())],
            level_choice=[('changes', '{"id":"F3","h":3.4}', ('id',), ('h', 'z')),
                          ('add', '{"id":"F3","h":3.4,"z":12.6}', ('id', 'h'), ('h', 'z'))],
            repair=[('level_changes', '{"id":"F3","h":3.4}', ('id',), ())])


def word(value):
    """One word, out of whatever single-item wrapper it came in."""
    while isinstance(value, (list, dict)) and len(value) == 1:
        value = value[0] if isinstance(value, list) else next(iter(value.values()))
    return value.strip() if isinstance(value, str) else str(value) if type(value) in (int, float) else None


def in_shape(kind, value, last):
    """Every field a later step reads has the type that step expects."""
    for field in WORDS.get(kind, []):
        if field in value:
            value[field] = word(value[field])
    if kind in ('orientation', 'align_choice') and not value.get('choice'):
        raise AnswerError('缺 choice，只写选项字母')
    for field, example, needed, numbers in ROWS.get(kind, []):
        if field in value:
            rows_of(value, field, last, example, needed, numbers)
            for item in value[field]:
                item.update({k: word(item[k]) for k in ('kind', 'role', 'image') if k in item})
    for field in ('evidence', 'visible_reason', 'outline', 'layout'):
        if field in value and kind in ('building_use', 'missing_use') and not isinstance(value[field], str):
            said = value.pop(field)
            if field in ('evidence', 'visible_reason') and said:
                value[field] = '；'.join(map(str, said)) if isinstance(said, list) else C.compact(said)
    for item in value.get('openings', []) if kind == 'ground' else []:
        item['kind'] = word(item['kind']) or 'unclear'
    if kind == 'facts':
        for field in ('scope', 'scope_ids', 'building_use'):
            if isinstance(value.get(field), dict):
                value.pop(field)
    for op in value.get('operations', []) if kind == 'upper' else []:
        if 'drop' in op:
            op['drop'] = [w for v in (op['drop'] if isinstance(op['drop'], list) else [op['drop']]) if (w := word(v))]
        for field in ('use', 'as', 'levels'):
            if field in op:
                op[field] = word(op[field])
    if kind == 'upper':
        value['operations'] = [op for op in value.get('operations', []) if op.get('drop') or op.keys()-{'drop'} and None not in op.values()]


def unreadable(plan, last):
    """An entry the landing code cannot interpret is asked once more, then left out alone; it never costs the building."""
    role=M.usable
    def tokens(value):
        try:return bool(list(M.blocks.numbers(value)))
        except ValueError:return False
    def room(spec):
        if isinstance(spec,dict):return role(spec.get('role')) and 'blocks' in spec and tokens(spec['blocks'])
        if not isinstance(spec,list) or len(spec)<2 or not role(spec[0]):return False
        if len(spec)==2:
            return spec[1]=='rest' or isinstance(spec[1],list) and len(spec[1])>2 and all(isinstance(p,list) and len(p)==2 for p in spec[1])
        return len(spec)==5 and all(isinstance(v,(int,float)) for v in spec[1:])
    use=plan.get('use') or {}
    if not isinstance(use,dict):use=plan['use']={'use':use}
    for key in [k for k,v in use.items() if v is None]:use.pop(key)
    bad=[('rooms',name) for name,spec in plan['rooms'].items() if not room(spec)]
    bad+=[('use',key) for key,value in use.items() if not (tokens(key) and role(value))]
    for field in ('drop','join'):
        for value in plan.get(field) or []:
            if not tokens(value):bad.append((field,value))
    if bad and not last:
        raise AnswerError('这几处写法认不出：'+'、'.join(f'{field} 的 {value}' for field,value in bad[:4])+
                          '。rooms 每间写 ["用途代码","rest"]、["用途代码",x,y,X,Y] 或 {"role":"用途代码","blocks":[块号]}，use 写 {"块号":"用途代码"}，join 写 [[块号,块号]]')
    for field,value in bad:
        if isinstance(plan[field],dict):plan[field].pop(value)
        else:plan[field].remove(value)
    return ['写法认不出，未采用：'+'、'.join(str(value) for _,value in bad)] if bad else []


def validate(row, pk, storeys=None, last=False):
    if row['job']['kind']=='unit_count':
        import reading_units
        reading_units.validate(row,pk,last)
        return
    if row['job']['kind'] in ('photo', 'main_entry'):
        import reading_photos
        row['value'] = reading_photos.normalize(row.get('value'), pk, last, row.get('error'))
        return
    if row['job']['kind']=='user_summary':
        # The raw wording stays on record, so a failed summary never stops the building.
        if row.get('error'):row['value']=dict(items=[],bindings={});return
        try:row['value']=E.summary(row['value'],pk)
        except (ValueError,TypeError,KeyError,AttributeError):
            if not last:raise
            row['value']=dict(items=[],bindings={})
        return
    if row.get('error'):
        raise AnswerError(row['error'])
    value = row['value']
    kind = row['job']['kind']
    if isinstance(value, dict) and not isinstance(value.get('uncertain', []), list):
        value['uncertain'] = [value['uncertain']] if value['uncertain'] else []
    if kind == 'upper' and isinstance(value, dict) and 'parts' in value:
        import reading_upper
        reading_upper.normalize(value, pk['bounds'], row['job']['target'])
        return
    if kind == 'level_choice' and isinstance(value, dict):
        for field in ('changes','add'):
            items = value.get(field, [])
            if isinstance(items, dict):
                value[field] = [dict(v,id=k) if isinstance(v,dict) else dict(id=k,h=v) for k,v in items.items()]
        in_shape(kind, value, last)
        for field in ('changes', 'add'):
            value[field] = [dict(row, id=word(row['id'])) for row in value.get(field, []) if word(row['id'])]
        value['add'] = [row for row in value['add'] if row.get('h')]
        from declare import ids
        names = value.get('remove') or []
        names = [n.get('id') if isinstance(n, dict) else n for n in (names if isinstance(names, list) else [names])]
        value['remove'] = [floor for n in names if isinstance(n, str) for floor in ids(n)]
    elif isinstance(value, dict):
        in_shape(kind, value, True if kind == 'plan' else last)
    if kind == 'core':
        M.boxes(value)
    elif not isinstance(value, dict):
        raise AnswerError('答案根节点应为对象')
    elif kind == 'plan':
        drawing = next(d for d in pk['drawings'] if d['id'] == row['job']['target'])
        row['value'] = value = plan_answer(value, drawing)
        before = deepcopy(value['plan']['rooms'])
        outside = off_sheet(value['plan'], drawing, True)
        import reading_entries
        for name,spec in before.items():
            if name not in value['plan']['rooms']:reading_entries.pending(value,name,spec,'坐标超出本图米格')
        value['uncertain'] = [*(value.get('uncertain') or []), *unreadable(value['plan'], True)]
    elif kind == 'level_choice' and value.get('choice') not in ('A', 'B', 'C', 'D'):
        raise AnswerError('层表缺 choice')
    elif kind == 'level_choice' and storeys and not last and (absent := absent_floors(value, *storeys)):
        raise AnswerError('有平面图的楼层在层表里没有：'+'、'.join(f'{n}（{storeys[1][n]}）' for n in absent[:6])+
                          '。先核对是不是把两层并成了一层，或把层号排错；确实是跳号或图注有误，保留原判断并在 uncertain 写明')
    elif kind == 'missing_use' and value.get('major_use') not in C.USES:
        raise AnswerError('缺少可用主要用途')
    elif kind == 'building_use' and value.get('major_use') not in [*C.USES,'mixed']:
        raise AnswerError('缺少可用整栋主要用途')
    elif kind == 'missing_use' and value.get('inherit'):
        alias = value['inherit']
        if isinstance(alias,dict):
            alias = alias.get('image',alias.get('plan'))
        names = {str(v).casefold() for d in pk['drawings'] for v in (d['id'],d['image'],d['file'],R.plan_key(d['id']))}
        # A placement of the same drawing, page1+1-1 or page1+1:1, still names that drawing.
        alias = next((a for a in (alias, re.sub(r'[-:]\d+$', '', alias)) if a.casefold() in names), None) if isinstance(alias,str) else None
        if alias is None and not last:
            raise AnswerError('沿用平面未对应给定图号，需要重问本题')
        value['inherit'] = alias
        if alias is None:
            value.pop('inherit');value.pop('layout',None)
    elif kind == 'source_choice':
        options = {d['id'] for d in pk['drawings'] if d['image'] == row['job']['target']}
        if value.get('drawing') not in options:
            raise AnswerError('裁图必须选择给定图号')
    elif kind == 'repair':
        if value.get('plans') is None:value['plans']={}
        if not isinstance(value.get('plans',{}),dict):
            raise AnswerError('修补 plans 应为按模板键组织的对象')
        target=row['job'].get('plan_key')
        if target and any(key!=target for key in value.get('plans',{})):
            raise AnswerError('本题只修模板 '+target+'，其他模板需要各自证据，不能改到别题')
        for key,patch in list(value['plans'].items()):
            if not isinstance(patch,dict):
                if not last:raise AnswerError('模板 '+str(key)+' 的补丁应为对象')
                value['plans'].pop(key);continue
            for field in ('evidence','uncertain','image','up','anchors'):patch.pop(field,None)
            wrong=[f for f in ('core','rooms','use') if f in patch and not isinstance(patch[f],dict)]
            if patch.get('draft') is not None and not M.usable(patch['draft']):wrong.append('draft')
            if wrong and not last:
                raise AnswerError('、'.join(wrong)+' 写法不对。core、rooms 写 {"房名":["用途代码",x,y,X,Y]}，use 写 {"块号":"用途代码"}，draft 只写一个用途代码；用不上的栏不写')
            for field in wrong:patch.pop(field)
        drawing=next((d for d in pk['drawings'] if R.plan_key(d['id'])==target),None)
        if drawing and isinstance(value['plans'].get(target),dict):
            value['uncertain']=[*(value.get('uncertain') or []),*off_sheet(value['plans'][target],drawing,last)]
        if 'levels' in value:
            value.setdefault('level_changes',value.pop('levels'))
        changes=value.get('level_changes',[])
        if isinstance(changes,dict):
            changes=[dict(v,id=k)for k,v in changes.items()]
            value['level_changes']=changes
        if not isinstance(changes,list):raise AnswerError('level_changes 应为行补丁数组')
        allowed=row['job'].get('level_ids')
        for change in changes:
            if not isinstance(change,dict)or not change.get('id'):
                raise AnswerError('层表补丁缺 id')
            if allowed is not None and change['id']not in allowed:
                raise AnswerError('层表补丁未对应已有层号：'+str(change['id']))
            for field in ('z','h'):
                if field not in change:continue
                try:number=float(change[field])
                except (ValueError,TypeError):raise AnswerError('层表补丁数值不合法：'+field)
                if not math.isfinite(number)or(field=='h'and number<=0):raise AnswerError('层表补丁数值不合法：'+field)
                change[field]=number
    elif kind == 'facts':
        if not isinstance(value.get('facts',[]),list):raise AnswerError('facts 应为事实对象数组')
        sequence = value.get('sequence', [])
        if isinstance(sequence, list):
            from declare import fid
            value['sequence_raw'] = list(sequence)
            aliases = {'B':'B1','B/F':'B1','BASEMENT':'B1','R':'RF','ROOF':'RF',
                       '天台':'RF','屋面':'RF','MEZZANINE':'M','COCKLOFT':'M','MF':'M','M/F':'M'}
            value['sequence'] = [aliases.get(str(v).strip().upper(),fid(v)) for v in sequence]
    elif kind == 'ground':
        openings = value.get('openings', [])
        if isinstance(openings, dict):
            value['openings'] = [openings] if 'kind' in openings else list(openings.values())
        for item in value.get('openings', []):
            if item.get('kind') in ('none', 'unclear'):
                continue
            for field in ('from', 'to', 'height'):
                if isinstance(item.get(field), str) and re.fullmatch(r'-?\d+(?:\.\d+)?(?:\s*m)?',item[field]):
                    item[field] = float(item[field].strip().rstrip('m').strip())
                if not isinstance(item.get(field), (float, int)):
                    if item.get(field) in (None, 'unclear', '不清'):
                        item['observed_kind'] = item['kind']
                        item['kind'] = 'unclear'
                        value.setdefault('uncertain', []).append('开口'+str(item.get('from'))+'的'+field+'不清，保留候选及原观察')
                        break
                    raise AnswerError('首层开口缺可用数值 '+field+'；看不清请标unclear')
    if kind in ('level_choice', 'binding') and isinstance(value, dict):
        for binding in value.get('bindings', []):
            raw_scope = binding.get('levels')
            if isinstance(raw_scope, str):
                clean = re.sub(r'[（(][^()（）]*[）)]', '', raw_scope).strip()
                if clean != raw_scope:
                    binding['levels_raw'] = raw_scope
                    binding['levels'] = clean
            from declare import ids
            names = list(ids(binding.get('levels')))
            if not names or any(not re.fullmatch(r'(?:G|[BF]\d+|M\d*|RF\d*|PH\d*)', name) for name in names):
                raise AnswerError('绑定层号不能归一：'+str(raw_scope))
            alias = binding.get('image')
            options = [d['id'] for d in pk['drawings']
                       if alias in (d['id'], d['image'], d['file'], R.plan_key(d['id']))]
            if len(options) != 1:
                if kind == 'level_choice':
                    value.setdefault('unresolved_bindings', []).append(dict(binding))
                    binding['image'] = None
                    continue
                raise AnswerError('平面别名不能唯一对应图号：'+str(alias))
            binding['image'] = options[0]
        value['bindings'] = [b for b in value.get('bindings', []) if b.get('image')]


def collect_valid(ws, state, name, timing=None):
    m = R.read(ws/'read'/f'{name}.json')
    rows, missing = R.collect(ws, m)
    if missing:
        return rows, missing
    pk = R.read(ws/'pack/pack.json')
    storeys = None
    if (ws/'read/candidates.json').exists():
        storeys = R.read(ws/'read/candidates.json'), named_floors(ws, pk)
    failed = []
    for row in rows:
        try:
            validate(row, pk, storeys)
        except (ValueError, TypeError, KeyError, AttributeError, IndexError) as error:
            row['short_schema'] = isinstance(error, M.PlanAnswerError) or bool(row.get('error'))
            failed.append((row, str(error)))
    retry_path = ws/'read'/f'{name}-schema.json'
    if failed:
        if not retry_path.exists():
            with timing.measure('questions') if timing else nullcontext():
                jobs = []
                for row, error in failed:
                    q = {k: v for k, v in row['job'].items() if k != 'id'}
                    if q['kind'] == 'plan' and row.get('short_schema'):
                        q['text'] += '\n短格式（只用这一种写法，空栏可省略）：{"major_use":"office.general","plan":{"draft":"office.general","use":{"1":"office.general"},"rooms":{"房间":["office.general",0,0,4,4]}}}'
                    q['text'] = '上一答格式无法使用：'+error+'。仅重答本题。\n'+q['text']
                    jobs.append(R.emit(ws, q, state['profile']['transport']['max_tokens'], name+'-schema'))
                R.write(retry_path, dict(jobs=jobs))
        retries, pending = R.collect(ws, R.read(retry_path))
        if pending:
            return rows, pending
        by_request = {(r['job']['kind'], r['job']['target'], r['job']['variant']): r for r in retries}
        lost = []
        for row, error in failed:
            key = (row['job']['kind'], row['job']['target'], row['job']['variant'])
            replacement = by_request[key]
            try:
                validate(replacement, pk, storeys, last=True)
            except (ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
                lost.append((row['job'], str(exc)))
                rows.remove(row)
            else:
                rows[rows.index(row)] = replacement
        # One lost read among several still leaves the others to vote.
        for job, reason in lost:
            if job['kind'] != 'repair' and not any((r['job']['kind'], r['job']['target']) == (job['kind'], job['target']) for r in rows):
                import reading_policy
                reading_policy.unresolved(state, job['kind']+'/'+str(job['target'])+': '+reason,
                    kind='visual' if job['kind'] in ('plan','core','missing_use') else 'hard',
                    plan=R.plan_key(job['target']) if job['kind']=='plan' else None, drawing=job['target'])
    if name == 'beat2':
        import reading_entries
        return reading_entries.collect(ws,state,rows)
    return rows, []


def more_tables(ws, state, rows):
    """No majority on the storey table: the same question goes out again before anything is settled."""
    cfg = state['profile']['readers']['level_choice']
    said = [r for r in rows if r['job']['kind'] == 'level_choice']
    if not said or majority([r['value']['choice'] for r in said], cfg['quorum']) is not None or not cfg.get('extra'):
        return False
    if not (ws/'read/tables.json').exists():
        first = next(j for j in R.read(ws/'read/beat2.json')['jobs'] if j['kind'] == 'level_choice')
        first = {k: v for k, v in first.items() if k != 'id'}
        R.write(ws/'read/tables.json', dict(jobs=[
            R.emit(ws, dict(first, variant=cfg['repeats']+n), state['profile']['transport']['max_tokens'], 'tables')
            for n in range(cfg['extra'])]))
    return True


def table_doubt(rows, levels):
    """Readers who never reached a majority leave an assumption for the user to check, not a repair nobody can make."""
    from declare import ids
    votes = Counter(r['value']['choice'] for r in rows if r['job']['kind'] == 'level_choice')
    if not votes or 2*max(votes.values()) > sum(votes.values()):
        return None
    floors = [n for level in levels for n in ids(level['id']) if not n.startswith(('B', 'R', 'PH', 'UR'))]
    return f'楼层划分有几种读法，暂按地上 {len(floors)} 层，请核对'


def layer_vote(ws, state, rows):
    answers = [r['value'] for r in rows if r['job']['kind'] == 'level_choice']
    cfg = state['profile']['readers']['level_choice']
    candidates = R.read(ws/'read/candidates.json')
    automatic = next((c for c in candidates if c.get('automatic')), None)
    if automatic:
        return deepcopy(automatic['levels']), {}
    votes = Counter(a['choice'] for a in answers)
    if not votes:
        C.unresolved(state, '层表没有读出，暂用备料首选层表，请核定')
    # Candidates are listed in the order the measurements prefer, which settles a tie.
    choice = max(candidates, key=lambda c: votes[c['choice']])['choice']
    selected = next(c for c in candidates if c['choice']==choice)
    if selected.get('evidence'):
        R.write(ws/'read/level-decision.json',dict(choice=choice, automatic=False,
                reason=selected.get('hypothesis'), evidence=selected['evidence'],
                numbering_uncertain=selected.get('numbering_uncertain',[]),
                skipped_ids=selected.get('skipped_ids',selected['evidence'].get('skipped_ids',[]) if selected.get('printed') else [])))
    levels = deepcopy(next(c['levels'] for c in candidates if c['choice'] == choice))
    # Vote changes by row and field, including absence of a requested change.
    for row in levels:
        for field in ('h', 'z'):
            values = [next((c.get(field, row.get(field)) for c in a.get('changes', [])
                            if c.get('id') == row['id']), row.get(field)) for a in answers]
            value = majority(values, cfg['quorum'])
            if value is None and all(isinstance(v, (int, float)) for v in values):
                clusters = [[a, b] for i, a in enumerate(values) for b in values[:i]
                            if abs(a-b) <= cfg['numeric_tolerance_m']]
                if clusters:
                    value = float(np.median(clusters[0]))
            if value is not None:
                row[field] = value
    removed = {name for a in answers for name in a.get('remove', [])
               if sum(name in b.get('remove', []) for b in answers) >= cfg['quorum']}
    levels = [r for r in levels if r['id'] not in removed]
    additions = [r for a in answers for r in a.get('add', [])]
    for name in dict.fromkeys(r['id'] for r in additions):
        entries = [r for r in additions if r['id'] == name]
        value = majority(entries, cfg['quorum'])
        if value is not None and not any(r['id'] == name for r in levels):
            levels.append(value)
    def floor_order(row):
        name = row['id']
        if re.fullmatch(r'B\d+', name):return(-1,-int(name[1:]))
        if name=='G':return(0,0)
        if re.fullmatch(r'M\d*',name):return(1,int(name[1:]or 0))
        if re.fullmatch(r'F\d+',name):return(2,int(name[1:]))
        if name.startswith(('R','PH')):return(3,0)
        return(4,0)
    levels.sort(key=floor_order)
    import joint_levels
    if answers and not joint_levels.stacked(levels):
        tables = []
        for a in answers:
            table = deepcopy(next((c['levels'] for c in candidates if c['choice'] == a['choice']), []))
            edits = {c.get('id'): c for c in a.get('changes', [])}
            for row in table:
                row.update({k: v for k, v in edits.get(row['id'], {}).items() if k in ('h', 'z') and isinstance(v, (int, float))})
            table = [r for r in table if r['id'] not in a.get('remove', [])]
            table += [deepcopy(r) for r in a.get('add', []) if isinstance(r.get('h'), (int, float)) and all(r['id'] != t['id'] for t in table)]
            tables.append(sorted(table, key=floor_order))
        levels = joint_levels.whole_answer(tables, ws) or levels
    bindings = {}
    from declare import ids
    for a in answers:
        for binding in a.get('bindings', []):
            for name in ids(binding['levels']):
                bindings.setdefault(name, []).append(binding['image'])
    bindings = {name: majority(values, cfg['quorum']) for name, values in bindings.items()}
    return levels, {k: v for k, v in bindings.items() if v}


def ground_vote(rows, quorum):
    runs = []
    for row in rows:
        run = []
        for item in row['value'].get('openings', []):
            if item.get('kind') in ('unclear', 'none'):
                continue
            lo, hi = float(item['from']), float(item['to'])
            height = float(item['height'])
            if hi <= lo or height <= 0:
                continue
            run.append((item['kind'], [lo, 0, hi, height]))
        runs.append(run)
    # Same geometric matching as cores, with arbitrary explicit ground labels.
    clusters = []
    for n, run in enumerate(runs):
        used = set()
        for label, box in run:
            matches = [(M.iou(box, c['box']), i) for i, c in enumerate(clusters)
                       if c['label'] == label and n not in c['seen']]
            score, i = max(matches, default=(0, -1))
            if score >= .4:
                c = clusters[i]
                c['seen'].add(n)
                c['boxes'].append(box)
                c['box'] = np.median(c['boxes'], axis=0).tolist()
            else:
                clusters.append(dict(label=label, box=box, boxes=[box], seen={n}))
    return [(c['label'], c['box']) for c in clusters if len(c['seen']) >= quorum]


def use_context(rows, quorum):
    answers=[r['value']for r in rows if r['job']['kind']=='building_use']
    chosen=majority([v.get('major_use')for v in answers],quorum)
    supporting=[v for v in answers if v.get('major_use')==chosen]
    return dict(major_use=chosen or 'unknown.general',
                inferred=any(v.get('inferred',True)for v in supporting),
                evidence=list(dict.fromkeys(str(v.get('evidence',''))for v in supporting)),
                uncertain=[]if chosen and chosen!='unknown.general'else['整栋主要用途未确定，不能强制统一用途'])

