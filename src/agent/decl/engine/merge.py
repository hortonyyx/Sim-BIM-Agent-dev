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
            for token in blocks.numbers(value):
                uses.setdefault(token, key)
        else:
            uses[key] = value
    if isinstance(plan.get('use'), dict):
        plan['use'] = uses
    plan['rooms'] = rooms
    if 'draft' in plan and not usable(plan['draft']):
        plan.pop('draft')


def one_rest(plan, major):
    """Only one use can fill what is left over. The others have their place elsewhere in the answer, or nowhere."""
    rooms, draft = plan['rooms'], plan.get('draft')
    rests = [name for name, spec in rooms.items() if isinstance(spec, list) and len(spec) == 2 and spec[1] == 'rest'
             and is_role(spec[0]) and spec[0] != 'unknown.general']
    roles = {rooms[name][0] for name in rests}
    filler = next((r for r in (draft, major, 'circulation.general' if draft else None) if r in roles), None)
    if len(roles) < 2 or filler is None:
        return
    groups = plan.get('join') if isinstance(plan.get('join'), list) else []
    placed = [v for v in plan['use'].values()] if isinstance(plan.get('use'), dict) else []
    public = [name for name in rests if rooms[name][0] != (draft or major)]
    for name in rests:
        role = rooms[name][0]
        if role == filler:
            continue
        rooms.pop(name)
        group = next((g for g in groups if isinstance(g, dict) and name in (g.get('role'), g.get('name'))), None)
        if group is None and len(groups) == len(public) and all(isinstance(g, list) for g in groups):
            group = groups[public.index(name)]
        tokens = list(blocks.numbers(group.get('blocks') if isinstance(group, dict) else group)) if group else []
        if role in placed:
            continue
        if tokens:
            rooms[name] = dict(role=role, blocks=tokens, merge=True)
        else:
            plan.setdefault('placeless', []).append(name)


def plan_answer(value, drawing):
    if not isinstance(value, dict):
        raise AnswerError('分区答案必须是对象')
    result = deepcopy(value)
    plan = result.get('plan')
    if plan is None and any(k in result for k in ('rooms', 'draft', 'use')):
        plan = {k: result.pop(k) for k in list(result) if k in ('rooms', 'draft', 'use', 'drop', 'join')}
        result['plan'] = plan
    if not isinstance(plan, dict):
        raise AnswerError('缺少 plan 对象；需要重问本题')
    rooms = plan.get('rooms', {})
    if isinstance(rooms, str):
        rooms = {'主要空间': [rooms, 'rest']}
    if isinstance(rooms, list) and all(isinstance(v, dict) and v.get('name') for v in rooms):
        if len({v['name'] for v in rooms}) != len(rooms):
            raise AnswerError('房名重复，需要重问本题')
        rooms = {v['name']: {k:x for k,x in v.items() if k!='name'} for v in rooms}
    if isinstance(rooms, list):
        # Rooms listed without a name are numbered; [name, role, ...] is the same thing in one row.
        listed, rooms = rooms, {}
        for n, room in enumerate(listed, 1):
            if isinstance(room, list) and len(room) > 1 and isinstance(room[0], str) and not is_role(room[0]) and room[0] not in rooms:
                rooms[room[0]] = room[1:]
            elif isinstance(room, list) and room and is_role(room[0]) or isinstance(room, dict) and is_role(room.get('role')):
                rooms[f'房间{n}'] = room
            else:
                raise AnswerError('rooms 不能机械转换；需要重问本题')
    if not isinstance(rooms, dict):
        raise AnswerError('rooms 不能机械转换；需要重问本题')
    plan['rooms'] = rooms
    one_form(plan)
    one_rest(plan, result.get('major_use'))
    if plan.get('placeless'):
        result['placeless'] = plan.pop('placeless')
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
            identifiers = list(blocks.numbers(spec['blocks']))
            if not identifiers or not isinstance(spec.get('role'), str):
                raise AnswerError('块引用缺块号或用途，需要重问本题')
            if any(i not in index for i in identifiers):
                raise AnswerError('引用了不存在的块，需要重问本题')
            unique = []
            for token in identifiers:
                if token in claimed and claimed[token] != spec['role']:
                    raise AnswerError('块 ' + token + ' 用途冲突，需要重问本题')
                if token not in claimed:
                    unique.append(token)
                    claimed[token] = spec['role']
            if unique:
                normalized[name] = dict(spec, blocks=unique)
        else:
            normalized[name] = spec
    plan['rooms'] = normalized
    rests={name:spec for name,spec in normalized.items()if isinstance(spec,list)and len(spec)==2 and spec[1]=='rest'}
    known={spec[0]for spec in rests.values()if isinstance(spec[0],str)and spec[0]!='unknown.general'}
    if len(known)>1:
        raise AnswerError('余空间用途冲突，需要重问本题')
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
    if result.get('major_use')in(None,'unknown.general') and isinstance(plan.get('draft'), str):
        result['major_use'] = plan['draft']
    return result

