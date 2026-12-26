"""Merge independent declarations with provenance and explicit unresolved conflicts."""
from collections import Counter, defaultdict
from copy import deepcopy
import math
import re

import numpy as np
import shapely as sh
from scipy.optimize import linear_sum_assignment


ROLES = dict(stair='stair.general', lift='shaft.lift', shaft='shaft.general',
             toilet='service.toilet', plant='plant.general')


import blocks

def iou(a, b):
    both = max(0, min(a[2], b[2])-max(a[0], b[0]))*max(0, min(a[3], b[3])-max(a[1], b[1]))
    area = (a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-both
    return both/max(area, 1e-9)

def boxes(value):
    rows = value.get('rooms', []) if isinstance(value, dict) else value
    if not isinstance(rows, list):
        raise ValueError('rooms 应为数组')
    result = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 5:
            raise ValueError('房间应为 [用途,x,y,X,Y]')
        role = row[0]
        if role in ROLES.values():
            role = next(k for k,v in ROLES.items() if v == role)
        if role not in ROLES:
            raise ValueError('房间用途不在协议内')
        b = list(map(float, row[1:]))
        if not all(math.isfinite(x) for x in b) or b[2] <= b[0] or b[3] <= b[1]:
            raise ValueError('房间坐标应有限、正向且非零')
        result.append((role, b))
    return result

def lines(p):
    for ring in (p.exterior, *p.interiors):
        q = list(ring.coords)
        for a,b in zip(q, q[1:]):
            for d in (0, 1):
                if abs(a[d]-b[d]) < 1e-6:
                    yield d, a[d], *sorted((a[1-d], b[1-d]))

def kind(role):
    return 'stair' if role.startswith('stair') else 'shaft' if role.startswith(('shaft','lift')) else 'toilet' if role in ('service.toilet','toilet') else None

def snap(rooms, drawing):
    """Use the existing wall fitter in drawing coordinates before voting."""
    import paper
    import align
    sheet = paper.matrix(paper.frame(drawing))
    candidate = drawing['candidates'][0]
    transform = sheet @ np.linalg.inv(paper.matrix(candidate))
    walls = drawing.get('rails') or list(align._remap(candidate.get('walls', []), transform[:2]))
    signs = []
    for block in drawing.get('blocks', []):
        role = kind(block.get('suggestion', ''))
        if role:
            p = paper.geometry(sheet, sh.Polygon(block['outer'], block.get('holes', [])))
            if p.area > .7*p.envelope.area:
                signs.append((role, p))
    items = {str(i):(ROLES[role], sh.box(*b)) for i,(role,b) in enumerate(rooms)}
    moved = lean(items, walls, (), signs)
    return [(r, [float(moved.get(str(i), {}).get((j%2,b[j]), b[j])) for j in range(4)])
            for i,(r,b) in enumerate(rooms)]

def vote(runs, need=None):
    """One observation per run and cluster; deterministic majority and median."""
    need = need or (len(runs)//2+1)
    clusters = []
    for n, run in enumerate(runs):
        if not clusters:
            clusters.extend([dict(observations=[(n,r,b)]) for r,b in run]); continue
        costs = np.array([[iou(np.median([b for _,_,b in c['observations']],axis=0), b)
                           if (r == Counter(x[1] for x in c['observations']).most_common(1)[0][0]
                               or {r, Counter(x[1] for x in c['observations']).most_common(1)[0][0]} <= {'lift','shaft'})
                           else 0 for r,b in run] for c in clusters])
        assigned = set()
        if run and costs.size:
            ci, ri = linear_sum_assignment(-costs)
            for c,i in zip(ci,ri):
                if costs[c,i] >= .35:
                    clusters[c]['observations'].append((n,*run[i])); assigned.add(i)
        for i,(r,b) in enumerate(run):
            if i not in assigned:
                clusters.append(dict(observations=[(n,r,b)]))
    kept, rejected = [], []
    for c in clusters:
        obs = c['observations']
        counts = Counter(r for _,r,_ in obs)
        role, support = sorted(counts.items(),key=lambda v:(-v[1],v[0]))[0]
        rec = dict(role=role, box=np.median([b for _,_,b in obs], axis=0).round(4).tolist(),
                   support=len(obs), votes=len(runs), role_votes=dict(counts), observations=obs)
        # A coordinate majority without a role majority remains a conflict, not a guessed room.
        if len(obs) >= need and support >= need:
            kept.append(rec)
        else:
            rejected.append(rec)
    return kept, rejected



def lean(items,refs,fixed=(),signs=()):
    """手写的房间，有的读得准，有的普遍偏半米。先量一遍偏多少，准的不动。
    偏的先认符号：压着图上认出的同类楼梯、井道，就用它的边；其余整道墙挪到最近的墙线。
    返回每间各条边的新位置 {房间:{(方向,原位置):新位置}}。"""
    edges=defaultdict(list)
    held=defaultdict(list)
    for name,(role,p) in items.items():
        if p is None:continue
        for d,v,l,h in lines(p):(held if name in fixed else edges)[d,v].append((l,h,name))
    # 首尾相连的算一道墙，一起动；隔开的只是碰巧同一个数，各挪各的。
    runs=[]
    for (d,v),spans in edges.items():
        part=[]
        for span in sorted(spans):
            if part and span[0]>max(h for _,h,_ in part)+.3:
                runs.append((d,v,part))
                part=[]
            part.append(span)
        runs.append((d,v,part))
    def near(d,v,spans,reach,cover,cost):
        found=[]
        for axis,t,a,b in refs:
            if axis!=d or abs(t-v)>reach:continue
            share=sum(max(0,min(b,h)-max(a,l)) for l,h,_ in spans)/max(.1,sum(h-l for l,h,_ in spans))
            if share>=cover:found.append((share-cost*abs(t-v),t))
        return max(found)[1] if found else None
    gaps=[abs(t-v) for d,v,spans in runs for s in spans if (t:=near(d,v,[s],.75,.5,2)) is not None]
    if len(gaps)<6 or np.median(gaps)<.12:return {}
    reach=min(1,4*np.median(gaps))
    pairs=[]
    for name,(role,p) in items.items():
        if p is None or name in fixed or p.area<.95*p.envelope.area:continue
        same=[(p.intersection(q).area,(i,),q) for i,(what,q) in enumerate(signs) if what==kind(role)]
        # 一个框盖住好几块同类符号，就按合起来的外框认。
        inside=[(i,q) for both,i,q in same if both>=.5*q.area]
        if len(inside)>1:
            whole=sh.union_all([q for _,q in inside]).envelope
            same.append((p.intersection(whole).area,sum((i for i,_ in inside),()),whole))
        for both,i,q in same:
            share=both/(p.area+q.area-both)
            if share>=.1:pairs.append((share,name,i,q.bounds))
    pins={}
    seen=set()
    for _,name,used,bounds in sorted(pairs,reverse=True):
        if seen&{name,*used}:continue
        seen|={name,*used}
        for n,(v,t) in enumerate(zip(items[name][1].bounds,bounds)):pins.setdefault((name,n%2,v),t)
    moves=[]
    for d,v,spans in runs:
        if any(min(b,h)-max(a,l)>-.3 for a,b,_ in held[d,v] for l,h,_ in spans):
            moves.append(None)
            continue
        pin=[(h-l,pins[name,d,v]) for l,h,name in spans if (name,d,v) in pins]
        if pin:
            moves.append(max(pin)[1])
            continue
        size=min(items[name][1].bounds[d+2]-items[name][1].bounds[d] for *_,name in spans)
        moves.append(near(d,v,spans,reach if size>=1.2 else min(reach,.45*size),.5 if len(spans)==1 else .3,.6))
    # 挪完把哪间压掉一半以上，就放回它那个方向的墙。
    while True:
        out=defaultdict(dict)
        for (d,v,spans),t in zip(runs,moves):
            if t is not None:
                for *_,name in spans:out[name][d,v]=float(t)
        bad={(name,d) for name,at in out.items() for d in (0,1)
             if at.get((d,items[name][1].bounds[d+2]),items[name][1].bounds[d+2])-at.get((d,items[name][1].bounds[d]),items[name][1].bounds[d])
                <.5*(items[name][1].bounds[d+2]-items[name][1].bounds[d])}
        if not bad:return dict(out)
        for n,(d,v,spans) in enumerate(runs):
            if any((name,d) in bad for *_,name in spans):moves[n]=None

class AnswerError(ValueError):
    pass


class PlanAnswerError(AnswerError):
    """No readable plan field remains; the retry needs the minimal schema."""


def acknowledge_candidate_uses(value, job):
    """Translate explicit local decisions into the corresponding native fields."""
    value = deepcopy(value)
    key = job.get('plan_key')
    patch = value.get('plans', {}).get(key, {})
    explicit_use=patch.get('use',{})
    if isinstance(explicit_use,dict):
        kept=[str(token)for token,role in explicit_use.items()if role is not None]
        if kept:patch['drop_remove']=list(dict.fromkeys([*patch.get('drop_remove',[]),*kept]))
    if job.get('primary_uses_draft')and 'draft'not in patch and isinstance(patch.get('rooms'),dict):
        roles={r[0]for r in patch['rooms'].values()if isinstance(r,list)and len(r)==2 and r[1]=='rest'and r[0]!='unknown.general'}
        if len(roles)==1:patch['draft']=next(iter(roles))
    for token in job.get('candidate_ids', []):
        for field in ('core', 'rooms'):
            entry = patch.get(field, {}).get(str(token)) if isinstance(patch.get(field), dict) else None
            role = entry[0] if isinstance(entry, list) and entry else entry.get('role') if isinstance(entry,dict) else None
            if isinstance(role,str):
                patch.setdefault('use', {}).setdefault(str(token), role)
    return value

def is_role(value):
    return isinstance(value, str) and re.fullmatch(r'[a-z_]+\.[a-z_]+', value) is not None


def usable(value):
    """A use the landing code knows. The mode names of the question are not uses."""
    from declare import role_name
    if not isinstance(value, str) or value in ('units', 'open', 'mixed'):
        return False
    try:
        return bool(role_name(value))
    except ValueError:
        return False


def one_form(plan):
    """Readers write the same room in several unmistakable ways; bring them to one form before checking."""
    rooms = {}
    for name, spec in plan['rooms'].items():
        entries = spec if isinstance(spec, list) and spec and all(isinstance(v, dict) for v in spec) else [spec]
        for n, entry in enumerate(entries, 1):
            if isinstance(entry, list) and len(entry) == 2 and is_role(entry[0]) and entry[1] != 'rest':
                where = entry[1] if isinstance(entry[1], list) else [entry[1]]
                if where and all(isinstance(v, (str, int)) for v in where) and (len(where) != 4 or isinstance(where[0], str)):
                    entry = dict(role=entry[0], blocks=where, merge=True)
            rooms[name if len(entries) == 1 else name+str(n)] = entry
    uses = {}
    for key, value in plan['use'].items() if isinstance(plan.get('use'), dict) else []:
        if is_role(key) and isinstance(value, dict) and 'blocks' in value:
            rooms.setdefault(key, dict(value, role=value.get('role', key)))
        elif is_role(key) and isinstance(value, (list, str, int)) and not is_role(value):
            try:tokens = list(blocks.numbers(value))
            except (ValueError, TypeError):
                plan.setdefault('unreadable', []).append('use.'+key)
                tokens = []
            for token in tokens:
                uses.setdefault(token, key)
        else:
            uses[key] = value
    if isinstance(plan.get('use'), dict):
        plan['use'] = uses
    plan['rooms'] = rooms
    if 'draft' in plan and not usable(plan['draft']):
        plan.pop('draft')


def one_rest(plan, major, force=False):
    """Conflicting remainders need a main use; never invent a location for one."""
    rooms = plan['rooms']
    rests = {n: v for n, v in rooms.items() if isinstance(v, list) and len(v) == 2 and v[1] == 'rest'}
    roles = {v[0] for v in rests.values() if usable(v[0]) and v[0] != 'unknown.general'}
    if len(roles) <= 1 and not force:
        return
    for name, spec in rests.items():
        if not usable(major) or spec[0] != major:
            rooms.pop(name)
            plan.setdefault('placeless', []).append(name)


def plan_answer(value, drawing):
    if not isinstance(value, dict):
        raise PlanAnswerError('分区答案必须是对象')
    result = deepcopy(value)
    plan = result.get('plan')
    if plan is None and any(k in result for k in ('rooms', 'draft', 'use', 'major_use')):
        plan = {k: result.pop(k) for k in list(result) if k in ('rooms', 'draft', 'use', 'drop', 'join')}
        result['plan'] = plan
    if not isinstance(plan, dict):
        if usable(result.get('major_use')):
            plan = result['plan'] = {}
        else:
            raise PlanAnswerError('缺少 plan 对象；需要重问本题')
    notes = result.setdefault('uncertain', [])
    def skipped(where):
        notes.append('未采用：'+str(where))
        result.setdefault('entry_issues', []).append(dict(path=str(where), code='answer_entry', status='待核对',
            reason='分区答卷该条未采用：'+str(where), action='对照原图核用途和块号；rooms 用 [用途,x,y,X,Y]，use 用 {块号:用途}，draft 只写主要用途代码'))
    if 'major_use' in result and not usable(result['major_use']):
        result.pop('major_use')
        skipped('major_use')
    if 'use' in plan and not isinstance(plan['use'], dict):
        plan['use'] = {}
        skipped('use')
    if 'join' in plan and not isinstance(plan['join'], list):
        plan['join'] = []
        skipped('join')
    import reading_units
    reading_units.plan_names(result)
    rooms = plan.get('rooms', {})
    if isinstance(rooms, str):
        rooms = {'主要空间': [rooms, 'rest']}
    if isinstance(rooms, list) and all(isinstance(v, dict) and v.get('name') for v in rooms):
        rooms = {str(v['name'])+'_'+str(n) if sum(w['name']==v['name'] for w in rooms)>1 else str(v['name']): {k:x for k,x in v.items() if k!='name'} for n,v in enumerate(rooms)}
    if isinstance(rooms, list):
        # Rooms listed without a name are numbered; [name, role, ...] is the same thing in one row.
        listed, rooms = rooms, {}
        for n, room in enumerate(listed, 1):
            if isinstance(room, list) and len(room) > 1 and isinstance(room[0], str) and not is_role(room[0]) and room[0] not in rooms:
                rooms[room[0]] = room[1:]
            elif isinstance(room, list) and room and is_role(room[0]) or isinstance(room, dict) and is_role(room.get('role')):
                rooms[f'房间{n}'] = room
            else:
                skipped('rooms 第 '+str(n)+' 条')
    if not isinstance(rooms, dict):
        skipped('rooms')
        rooms = {}
    plan['rooms'] = rooms
    if isinstance(plan.get('draft'), (list, dict)) and usable(result.get('major_use')):
        plan['draft'] = result['major_use']
        notes.append('draft 写成块号表或对象，按 major_use')
        result.setdefault('entry_issues', []).append(dict(path='draft', code='answer_entry', status='待核对',
            reason='draft 写成块号表或对象，按 major_use', action='核对主要用途；如不符，draft 改成对应的一个用途代码'))
    one_form(plan)
    for where in plan.pop('unreadable', []):skipped(where)
    import reading_entries as entries
    original_rests={v[0] for v in plan['rooms'].values() if isinstance(v,list) and len(v)==2 and v[1]=='rest' and usable(v[0]) and v[0]!='unknown.general'}
    entries.prepare(result, drawing)
    before_rest = deepcopy(plan['rooms'])
    one_rest(plan, result.get('major_use'),force=len(original_rests)>1)
    for name in plan.pop('placeless', []):
        entries.pending(result,name,before_rest[name],'几种其余空间用途冲突，缺单独位置')
    rooms = plan['rooms']
    normalized = {}
    claimed = {}
    index = {str(b['id']): b for b in drawing.get('blocks', [])}
    for name, spec in rooms.items():
        if isinstance(spec, dict):
            role = spec.get('role', spec.get('function'))
            if role and 'box' in spec and set(spec) <= {'role', 'function', 'box'}:
                box = spec['box']
                if isinstance(box, list) and len(box)==4 and all(isinstance(v, (float,int)) for v in box):
                    spec = [role, *box]
                elif isinstance(box, list) and all(isinstance(v, list) and len(v)==2 for v in box):
                    spec = [role, box]
            elif role and 'blocks' in spec and 'role' not in spec:
                spec = dict(spec, role=role)
                spec.pop('function', None)
        if isinstance(spec, list) and len(spec) == 2 and isinstance(spec[1], list) and len(spec[1]) == 4 and all(isinstance(v, (float, int)) for v in spec[1]):
            spec = [spec[0], *spec[1]]
        if isinstance(spec, dict) and 'blocks' in spec:
            try:
                identifiers = list(blocks.numbers(spec['blocks']))
            except (ValueError, TypeError):
                identifiers = []
            if not identifiers or not usable(spec.get('role')):
                entries.pending(result,name,spec,'缺块号或用途')
                continue
            missing = [i for i in identifiers if i not in index]
            if missing:skipped('rooms.'+str(name)+' 不存在的块 '+','.join(missing))
            identifiers = [i for i in identifiers if i in index]
            unique = []
            for token in identifiers:
                if token in claimed and claimed[token] != spec['role']:
                    skipped('rooms.'+str(name)+' 块 '+token+' 用途冲突，保留先前用途')
                    continue
                if token not in claimed:
                    unique.append(token)
                    claimed[token] = spec['role']
            if unique:
                normalized[name] = dict(spec, blocks=unique)
            elif not identifiers:
                entries.pending(result,name,spec,'块号不在本图中')
        else:
            normalized[name] = spec
    plan['rooms'] = normalized
    rests={name:spec for name,spec in normalized.items()if isinstance(spec,list)and len(spec)==2 and spec[1]=='rest'}
    known={spec[0]for spec in rests.values()if usable(spec[0])and spec[0]!='unknown.general'}
    if len(known)>1:
        raise AssertionError('one_rest did not normalize remainders')
    if len(known)==1:
        role=next(iter(known))
        for name,spec in rests.items():
            if spec[0]=='unknown.general':normalized.pop(name)
        if result.get('major_use')==role and plan.get('draft')=='unknown.general':plan['draft']=role
        if not plan.get('draft')and result.get('major_use')in(None,'unknown.general'):result['major_use']=role
    if isinstance(plan.get('join'), list) and plan['join'] and all(isinstance(v,(str,int)) for v in plan['join']):
        plan['join'] = [plan['join']]
    if isinstance(plan.get('join'), list):
        plan['join'] = [g for g in (g.get('blocks') if isinstance(g, dict) else g for g in plan['join']) if g]
    if 'drop' in plan and not isinstance(plan['drop'], list):
        plan['drop'] = [plan['drop']]
    if isinstance(plan.get('use'), dict):
        for key, role in list(plan['use'].items()):
            try:tokens = list(blocks.numbers(key))
            except (ValueError, TypeError):tokens = []
            present = [t for t in tokens if t in index]
            if not usable(role) or not present or len(present) != len(tokens):
                plan['use'].pop(key)
                skipped('use.'+str(key))
                if usable(role):
                    for t in present:plan['use'][t] = role
                    if not present:entries.pending(result,str(key),dict(role=role),'use 的块号不能定位')
    # Invalid rows are bookkeeping, never a reason to throw away usable fields.
    for name, spec in list(plan['rooms'].items()):
        if not valid_room(spec):
            plan['rooms'].pop(name)
            entries.pending(result,name,spec,'写法认不出位置')
    for field in ('drop', 'join'):
        if field not in plan:continue
        good = []
        for entry in plan[field]:
            try:tokens = list(blocks.numbers(entry))
            except (ValueError, TypeError):tokens = []
            present = [t for t in tokens if t in index]
            if present == tokens and tokens:good.append(entry)
            else:
                skipped(field+'.'+str(entry))
                if present:good.append(present if field == 'join' else ','.join(present))
        plan[field] = good
    if not (usable(result.get('major_use')) or usable(plan.get('draft')) or plan.get('use') or plan['rooms']):
        raise PlanAnswerError('主要用途、draft、use、rooms 均无法读取')
    if result.get('major_use')in(None,'unknown.general') and isinstance(plan.get('draft'), str):
        result['major_use'] = plan['draft']
    return result


def valid_room(spec):
    if isinstance(spec, dict):
        return usable(spec.get('role')) and bool(spec.get('blocks'))
    if not isinstance(spec, list) or len(spec) < 2 or not usable(spec[0]):return False
    if len(spec) == 2:
        if spec[1] == 'rest':return True
        points = spec[1]
        return isinstance(points, list) and len(points) >= 3 and all(
            isinstance(p, list) and len(p) == 2 and all(type(v) in (int,float) and math.isfinite(v) for v in p) for p in points)
    return len(spec) == 5 and all(type(v) in (int,float) and math.isfinite(v) for v in spec[1:]) and spec[3] > spec[1] and spec[4] > spec[2]
