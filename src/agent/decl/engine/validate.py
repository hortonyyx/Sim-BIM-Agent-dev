"""基础检查改自 io-1221/format/trial/claude_check.py，新增整包和几何检查见下。"""
def validate(D):
    import overlay
    from pathlib import Path
    import json, os, re, collections
    TOL = 0.002
    def load(n):
        p = os.path.join(D, n); return json.loads(Path(p).read_bytes()) if os.path.exists(p) else None
    B, M, E, P = (load(n) for n in ('building.json', 'materials.json', 'evidence.json', 'datapackage.json'))
    bad = collections.OrderedDict()
    def no(k, x): bad.setdefault(k, []).append(x)
    # 文件头
    heads = {n: {k: d.get(k) for k in ('format', 'model', 'revision', 'package')} for n, d in (('building', B), ('materials', M), ('evidence', E))}
    for n, d in (('building', B), ('materials', M), ('evidence', E)):
        if d.get('file') != n: no('文件头 file 不对', n)
    if len({json.dumps(h, sort_keys=True) for h in heads.values()}) != 1: no('文件头不一致', heads)
    if not re.fullmatch(r'\d+(\.\d+)*', str(heads['building']['revision'])) or not isinstance(heads['building']['revision'], str): no('版本号写错', heads['building']['revision'])
    for k in ('model', 'revision', 'package'):
        if not P or P.get(k) != B.get(k): no('清单和三份对不上', (k, P.get(k)))
    if P and not P.get('created'): no('清单没写生成时间', P.get('name'))
    for n, d, ks in (('building', B, 'parts levels floors spaces groups escalators faces openings facades shades roof_areas'), ('materials', M, 'entries regions patches openings shades'), ('evidence', E, 'records assumptions conflicts')):
        for k in ks.split():
            if k not in d: no('最外层的列表没写', (n, k))
    # ID
    ids = {}
    def add(kind, rows):
        for r in rows or []:
            i = r.get('id')
            if i is None: no('没有 ID', (kind, str(r)[:60])); continue
            if i in ids: no('ID 重复', (i, ids[i], kind))
            ids[i] = kind
    for k in ('parts', 'levels', 'floors', 'spaces', 'groups', 'faces', 'openings', 'facades', 'shades', 'roof_areas', 'escalators'): add(k, B.get(k))
    R = {}
    for f in B['faces']:
        add('regions', f['regions'])
        if [r['id'] for r in f['regions']] != [f"{f['id']}.{k}" for k in range(1, len(f['regions']) + 1)]: no('区域编号不是面加序号', f['id'])
        for r in f['regions']: R[r['id']] = (r, f)
    add('entries', M['entries'])
    add('patches', M.get('patches'))
    for k in ('records', 'assumptions', 'conflicts'): add('evidence.' + k, E.get(k))
    def ref(where, i, *kinds):
        if ids.get(i) not in kinds: no('指不到', (where, i, ids.get(i)))
    for f in B['floors']: ref('floor.part', f['part'], 'parts'); ref('floor.level', f['level'], 'levels')
    for s in B['spaces']: [ref('space.floors', x, 'floors') for x in s['floors']]
    for g in B.get('groups', []): [ref('group.spaces', x, 'spaces') for x in g['spaces']]
    for f in B['faces']: ref('face.space', f['space'], 'spaces')
    for i, (r, f) in R.items():
        if r['boundary'] == 'space':
            a = r.get('adjacent'); ref('adjacent', a, 'regions')
            if a in R and R[a][0].get('adjacent') != i: no('两侧没有互指', (i, a))
            if a in R and bool(R[a][0].get('open')) != bool(r.get('open')): no('两侧开敞不同', (i, a))
        elif 'adjacent' in r: no('不该有 adjacent', i)
        if 'facade' in r: ref('region.facade', r['facade'], 'facades')
        elif r['boundary'] == 'outdoor' and f['kind'] == 'wall' and r.get('open'): no('朝外的墙没有立面', i)
    for o in B['openings']: [ref('opening.regions', x, 'regions') for x in o['regions']]
    for s in B.get('shades', []): ref('shade.on', s['on'], 'floors', 'facades', 'regions')
    for a in B.get('roof_areas', []): [ref('roof_area.regions', x, 'regions') for x in a['regions']]
    import records
    for conflict in records.roof_conflicts(B):no('屋面用途重叠',conflict)
    def roof(i): return i in R and R[i][1]['kind'] == 'ceiling' and R[i][0]['boundary'] == 'outdoor'
    for a in B.get('roof_areas', []): [no('没挂在屋面上', (a['id'], x)) for x in a['regions'] if not roof(x)]
    for x in B.get('shades', []):
        if x['on'] in R and not roof(x['on']): no('没挂在屋面上', (x['id'], x['on']))
    for o in B['openings']:
        a = R[o['regions'][0]][0].get('adjacent') if o['regions'][0] in R else None
        if sorted(o['regions']) != sorted([o['regions'][0]] + ([a] if a else [])): no('开口的两侧没写对', (o['id'], o['regions']))
    on = {s['id']: s['floors'] for s in B['spaces']}
    for k in B.get('escalators', []):
        for e in k['ends']:
            ref('escalator.space', e['space'], 'spaces'); ref('escalator.floor', e['floor'], 'floors')
            if e['floor'] not in on.get(e['space'], []): no('扶梯一头的空间不在那一层', (k['id'], e))
        if len(k['ends']) != 2 or len({e['floor'] for e in k['ends']}) != 2: no('扶梯要接两层', k['id'])
    ent = {e['id'] for e in M['entries']}
    for i, v in M['regions'].items():
        ref('material.region', i, 'regions'); [no('指不到', ('material', i, x)) for x in v.values() if x not in ent]
    for k in ('openings', 'shades'):
        for i, x in M.get(k, {}).items():
            ref('material.' + k, i, k)
            if x not in ent: no('指不到', ('material', i, x))
    for c in E.get('conflicts', []) + E.get('assumptions', []):
        for x in c.get('refs', []):
            if x.get('input') not in {r['name'] for r in (P or {}).get('resources', []) + (P or {}).get('omitted', [])}: no('依据指不到资料', (c['id'], x.get('input')))
    for i, (r, f) in R.items():
        m = M['regions'].get(i, {})
        if r.get('open'):
            if m: no('没有实体却有材料', i)
        a = r.get('adjacent')
        if a in R and M['regions'].get(a, {}).get('body') != m.get('body'): no('两侧主体不同', (i, a))
    for r in M.get('patches', []):
        ref('patch.region', r['region'], 'regions')
        if r['slot'] not in ('body', 'exterior') or r['entry'] not in ent: no('局部换料写错', r['id'])
    inputs = {r['name'] for r in (P or {}).get('resources', [])} | {r['name'] for r in (P or {}).get('omitted', [])}
    seen = {}
    for r in E['records']:
        for t in r['targets']:
            if t != 'site' and t not in ids: no('依据指不到对象', (r['id'], t))
            if (t, r['field']) in seen: no('同一字段两条依据', (t, r['field'], seen[t, r['field']], r['id']))
            seen[t, r['field']] = r['id']
        for x in r.get('refs', []) + [y for z in r.get('rejected', []) for y in z.get('refs', [])]:
            if x.get('input') not in inputs: no('依据指不到资料', (r['id'], x.get('input')))
        if r['basis'] == 'user' and r['confidence'] != 5: no('用户设定的不是 5', r['id'])
        if r['basis'] == 'observed' and not r.get('refs'): no('观察没写出处', r['id'])
    # 代号和必有字段
    RT = json.loads(Path(__file__).with_name('room_types.json').read_bytes())
    FUN = {t['code'] for t in RT['types']}; GRP = {c.split('.')[0] for c in FUN}
    MAT = set('concrete masonry light_partition sandwich metal timber finish planting glass_clear glass_tinted glass_reflective glass_opaque translucent other unknown'.split())
    def code(where, v, ok):
        if v not in ok: no('代号不在表里', (where, v))
    def need(where, r, *keys):
        for k in keys:
            if r.get(k) in (None, '', []): no('缺必有字段', (where, r.get('id'), k))
    need('site', B['site'], 'y_axis_azimuth', 'zero_level')
    need('building', {'id': 'name', **B}, 'name')
    for r in B['parts']: need('part', r, 'name'); [code('part.uses', x, GRP) for x in r.get('uses', [])]
    for r in B['levels']: need('level', r, 'z')
    for r in B['floors']: need('floor', r, 'label', 'height', 'outline')
    for r in B['spaces']:
        need('space', r, 'name', 'floors', 'function', 'sections'); code('function', r['function'], FUN)
        mix = r.get('mix', [])
        for x in mix: code('mix', x['function'], FUN)
        if mix and (r['function'] not in [x['function'] for x in mix] or sum(x.get('share', 0) for x in mix) > 1.001): no('几种用途写错', r['id'])
    for r in B.get('groups', []): code('group.kind', r['kind'], {'suite', 'fire_compartment'})
    for f in B['faces']:
        code('face.kind', f['kind'], {'wall', 'floor', 'ceiling'}); need('face', f, 'polygon', 'regions')
        for r in f['regions']: code('boundary', r['boundary'], {'space', 'outdoor', 'ground', 'unknown'})
    for o in B['openings']:
        code('opening.kind', o['kind'], {'window', 'door', 'void', 'louver'}); need('opening', o, 'regions', 'polygon')
        if 'motion' in o: code('motion', o['motion'], set('side_hung top_hung bottom_hung sliding pivot other'.split()))
    for o in B['openings']:
        if 'operable_share' in o and not (o.get('operable') is True and 0 < o['operable_share'] <= 1): no('可开的占多少写错', o['id'])
    for r in B.get('facades', []): need('facade', r, 'baseline', 'ground_line')
    for r in B.get('shades', []): need('shade', r, 'polygon', 'on'); code('shade.kind', r['kind'], {'slab', 'fin', 'rail', 'screen', 'skin'})
    for r in B.get('roof_areas', []): code('roof.use', r['use'], set('equipment terrace green pool parking other'.split()))
    for r in M['entries']:
        code('material', r['category'], MAT)
        if 'properties' in r or ('stated' in r and not (isinstance(r['stated'], list) and r['stated'] and all(isinstance(x, str) and x.strip() for x in r['stated']))): no('写明的性能要照原文写成一句句', r['id'])
    use = {x for v in M['regions'].values() for k, x in v.items() if k == 'body'}; ext = {v['exterior'] for v in M['regions'].values() if 'exterior' in v}
    for r in M['entries']:
        if r['category'] == 'unknown': continue
        if r['id'] in use and 'thickness' not in r: no('主体没有厚度', r['id'])
        if r['id'] in ext and 'tone' not in r: no('外表没有深浅', r['id'])
    for i, o in ((o['id'], o) for o in B['openings']):
        schematic = all(R[x][0].get('open') for x in o['regions'] if x in R)
        if i not in M['openings'] and o['kind'] != 'void' and not schematic: no('开口没有材料', (i, o['kind']))
    semi = {s['id'] for s in B['spaces'] if s.get('semi_outdoor')}
    for i, (r, f) in R.items():
        out = r['boundary'] == 'outdoor' or (r.get('adjacent') in R and R[r['adjacent']][1]['space'] in semi)
        if out and not r.get('open') and 'exterior' not in M['regions'].get(i, {}): no('朝外的区域没有外表', i)
        if not out and 'exterior' in M['regions'].get(i, {}): no('不朝外却写了外表', i)
        if out and f['kind'] == 'wall' and not r.get('open') and 'facade' not in r: no('朝外的墙没有立面', i)
    for r in E['records']: code('basis', r['basis'], {'observed', 'derived', 'inferred', 'user'}); code('confidence', r['confidence'], {1, 2, 3, 4, 5}); need('evidence', r, 'targets', 'field')
    have = set(seen); unk = {e['id'] for e in M['entries'] if e['category'] == 'unknown'}
    def want(t, *fields):
        for f in fields:
            if (t, f) not in have: no('缺依据', (t, f))
    want('site', *[k for k in B['site']])
    for r in B['parts']: want(r['id'], 'floors', *[k for k in ('uses', 'year_built') if k in r])
    for r in B['floors']: want(r['id'], 'height')
    for r in B['spaces']: want(r['id'], 'geometry', 'function', *[k for k in ('mix', 'ceiling_height') if k in r])
    for r in B['openings']: want(r['id'], 'geometry', *[k for k in ('operable', 'motion', 'operable_share') if k in r])
    for r in B.get('escalators', []): want(r['id'], 'ends')
    for r in B.get('shades', []): want(r['id'], 'geometry', *[k for k in ('open_ratio',) if k in r])
    for r in B.get('facades', []): want(r['id'], 'ground_line')
    for r in B.get('roof_areas', []): want(r['id'], 'use')
    for i, v in M['regions'].items(): want(i, *[k for k, x in v.items() if x not in unk])
    for r in M['entries']:
        if 'stated' in r: want(r['id'], 'stated')
        if 'thickness' in r: want(r['id'], 'thickness')
    for r in E['records']:
        if r['field'] == 'stated' and r['basis'] not in ('observed', 'user'): no('写明的性能不能是推断的', r['id'])
    for i, x in {**M.get('openings', {}), **M.get('shades', {})}.items():
        if x not in unk: want(i, 'material')
    # 几何
    def sub(a, b): return [a[0]-b[0],a[1]-b[1],a[2]-b[2]]
    def cross(a, b): return [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]
    def dot(a, b): return a[0]*b[0]+a[1]*b[1]+a[2]*b[2]
    def vec(ring):
        n = [0, 0, 0]
        for a, b in zip(ring, ring[1:] + ring[:1]):
            c = cross(sub(a, ring[0]), sub(b, ring[0])); n = [x + y / 2 for x, y in zip(n, c)]
        return n
    def rings(p): return [p['outer']] + p.get('holes', [])
    vectors={}
    def pvec(p):
        if id(p) in vectors:return vectors[id(p)]
        n = [0, 0, 0]
        for r in rings(p): n = [x + y for x, y in zip(n, vec(r))]
        vectors[id(p)]=n
        return n
    def ln(v): return dot(v, v) ** .5
    def key(p): return tuple(round(x / TOL) for x in p)
    def near(a, b): return ln(sub(a, b)) <= TOL
    bys = collections.defaultdict(list); tiny = 0
    for f in B['faces']:
        n = pvec(f['polygon']); A = ln(n); bys[f['space']].append(f)
        if A < 1e-6: no('面没有面积', f['id']); continue
        u = [x / A for x in n]; o = f['polygon']['outer'][0]
        for r in rings(f['polygon']):
            for a, b in zip(r, r[1:] + r[:1]):
                if ln(sub(a, b)) < 0.01 - 1e-9: no('边短于 0.01 m', f['id'])
                if abs(dot(sub(a, o), u)) > TOL: no('面不平', (f['id'], round(abs(dot(sub(a, o), u)), 4)))
        parts = [r.get('polygon') or f['polygon'] for r in f['regions']]
        if len(parts) > 1 and any('polygon' not in r for r in f['regions']): no('多块区域缺多边形', f['id'])
        s = sum(dot(pvec(p), u) for p in parts)
        if abs(s - A) > max(0.01, A * 1e-3): no('区域没铺满', (f['id'], round(A, 3), round(s, 3)))
        if any(dot(pvec(p), u) <= 0 for p in parts): no('区域方向反了', (f['id'],[p['outer'][:6] for p in parts if dot(pvec(p),u)<=0]))
        tiny += sum(1 for p in parts if ln(pvec(p)) < 1e-4)
    def poly(i): r, f = R[i]; return r.get('polygon') or f['polygon']
    for i, (r, f) in R.items():
        a = r.get('adjacent')
        if a in R and i < a:
            x, y = pvec(poly(i)), pvec(poly(a))
            if ln([p + q for p, q in zip(x, y)]) > max(0.01, ln(x) * 1e-3): no('对面两块形状不同', (i, a, round(ln(x), 3), round(ln(y), 3)))
    # 封闭：把边在共线点处打断后，正反各出现一次
    for s in B['spaces']:
        fs = bys.get(s['id'], []); pts = {}
        if not fs: no('空间没有面', s['id']); continue
        E2 = []
        for f in fs:
            for r in rings(f['polygon']):
                for p in r: pts[key(p)] = p
                E2 += list(zip(r, r[1:] + r[:1]))
        cnt = collections.Counter(); P2 = list(pts.values())
        # 闭合的原边成对抵消，只有端点分段不同才需逐点打断。
        pairs=collections.Counter((tuple(a),tuple(b)) for a,b in E2)
        for a, b in E2:
            if pairs[tuple(a),tuple(b)]==pairs[tuple(b),tuple(a)]:continue
            d = sub(b, a); L = ln(d); cut = [(0, a), (1, b)]
            for p in P2:
                t = dot(sub(p, a), d) / L / L
                if TOL / L < t < 1 - TOL / L and ln(sub(p, [x + t * y for x, y in zip(a, d)])) <= TOL: cut.append((t, p))
            cut.sort(key=lambda z: z[0])
            for (_, p), (_, q) in zip(cut, cut[1:]): cnt[key(p), key(q)] += 1
        miss = sum(1 for (p, q), c in cnt.items() if cnt.get((q, p), 0) != c)
        if miss: no('空间没封闭', (s['id'], miss))
        V = sum(dot(f['polygon']['outer'][0], pvec(f['polygon'])) for f in fs) / 3
        def a2(p): return sum(abs(sum(x0*y1-x1*y0 for (x0, y0), (x1, y1) in zip(r, r[1:]+r[:1]))/2) * (1 if k == 0 else -1) for k, r in enumerate(rings(p)))
        W = sum(a2(c['outline']) * c['height'] for c in s['sections'])
        if V <= 0: no('法线朝里', s['id'])
        # 坡顶的高度取包住它的，面围出的只会更小
        slope = any(1e-3 < abs(pvec(f['polygon'])[2]) / ln(pvec(f['polygon'])) < 1 - 1e-5 for f in fs)
        if V > 0 and (V - W > max(0.05, W * 2e-3) or (not slope and W - V > max(0.05, W * 2e-3))): no('面围出的体积和轮廓乘高不同', (s['id'], round(V, 2), round(W, 2)))
    # 开口落在区域里
    def inside(p, poly3, u):
        k = max(range(3), key=lambda z: abs(u[z])); ax = [z for z in range(3) if z != k]; x, y = p[ax[0]], p[ax[1]]; c = False
        for r in rings(poly3):
            for a, b in zip(r, r[1:] + r[:1]):
                d = sub(b, a); t = max(0, min(1, dot(sub(p, a), d) / max(dot(d, d), 1e-12)))
                if ln(sub(p, [m + t * n for m, n in zip(a, d)])) <= TOL: return True
                (x1, y1), (x2, y2) = (a[ax[0]], a[ax[1]]), (b[ax[0]], b[ax[1]])
                if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1: c = not c
        return c
    for o in B['openings']:
        for i in o['regions']:
            if i not in R: continue
            q = poly(i); n = pvec(q); u = [x / ln(n) for x in n]
            for p in o['polygon']['outer']:
                if abs(dot(sub(p, q['outer'][0]), u)) > TOL or not inside(p, q, u): no('开口出了区域', (o['id'], i)); break
    # 开口朝向、重叠，以及扣掉开口以后还有没有实体
    from shapely.geometry import Polygon
    def flat(p, u):
        k = max(range(3), key=lambda z: abs(u[z])); ax = [z for z in range(3) if z != k]
        return Polygon([[q[i] for i in ax] for q in p['outer']], [[[q[i] for i in ax] for q in h] for h in p.get('holes', [])]), 1 / abs(u[k])
    at = collections.defaultdict(list)
    for o in B['openings']:
        if o['regions'][0] in R and dot(pvec(o['polygon']), pvec(poly(o['regions'][0]))) <= 0: no('开口方向和第一块区域不一致', o['id'])
        for i in o['regions']: at[i].append(o)
    for i, (r, f) in R.items():
        n = pvec(poly(i)); A = ln(n); u = [x / A for x in n] if A > 1e-9 else [0, 0, 1]; q = [(o['id'], *flat(o['polygon'], u)) for o in at[i]]
        if len(q)>=8:
            import shapely as sh
            shapes=[row[1] for row in q]
            pairs=sh.STRtree(shapes).query(shapes).T
            candidates=sorted((int(a),int(b)) for a,b in pairs if a>b)
        else:candidates=((a,b) for a in range(len(q)) for b in range(a))
        for a,b in candidates:
            if overlay.intersection(q[a][1],q[b][1]).area * q[a][2] > 0.001: no('开口重叠', (i, q[b][0], q[a][0]))
        if r.get('open'): continue
        full = at[i] and A - sum(x.area * k for _, x, k in q) <= max(0.01, A * 1e-3); body = 'body' in M['regions'].get(i, {})
        if not full and not body: no('有实体没有主体材料', i)
        if full and body: no('被门窗占满了还写主体', i)
    for h in M.get('patches', []):
        if h['region'] in R:
            q = poly(h['region']); n = pvec(q); u = [x / ln(n) for x in n]
            if any(not inside(p, q, u) for p in h['polygon']['outer']): no('局部换料出了区域', h['id'])
    # 文字表：条目指得到出处，写明的数对得上，对不上的有说明
    T = load(os.path.join('inputs', 'user_text.json')); WHAT = set('floors_above floors_below height floor_height area rooms lifts parking other'.split())
    items = {i['id']: i for i in (T or {}).get('items', [])}; told = {x for c in E.get('conflicts', []) for x in c.get('items', [])}
    for x in told - set(items): no('冲突指不到条目', x)
    if T:
        said = {q['id'] for q in T['said']}; gone = {x for i in items.values() for x in i.get('replaces', [])}
        if len(items) != len(T['items']) or len(said) != len(T['said']): no('ID 重复', 'user_text')
        for i in items.values():
            code('item.nature', i['nature'], {'fact', 'request', 'guess'}); c = i.get('check')
            if not i.get('from') and not i.get('refs'): no('条目没有出处', i['id'])
            for x in i.get('from', []): x in said or no('条目指不到原话', (i['id'], x))
            for x in i.get('refs', []): x.get('input') in inputs or no('条目指不到资料', (i['id'], x.get('input')))
            for x in i.get('replaces', []): x in items or no('取代的条目不存在', (i['id'], x))
            if not c: continue
            code('check.what', c.get('what'), WHAT)
            for x in c.get('where', []): ref('check.where', x, 'parts', 'floors', 'spaces')
            if i['nature'] == 'guess': no('猜测不该拿来核', i['id'])
    if bad:raise ValueError(str({k:(len(v),v[:2]) for k,v in bad.items()}))
    return B,M,E,P,T
