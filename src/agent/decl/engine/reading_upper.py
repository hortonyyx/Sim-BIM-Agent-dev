"""Independent upper-elevation observations, reconciled after the storey vote.

The metre grid decides material, never window dimensions. Scoped candidate
cuts preserve undecided cells; additions use an actual reader's measurements.
"""
import math

import numpy as np
import shapely as sh


KINDS = ('windows', 'curtain', 'solid', 'unclear')


def interval(value):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError('区间须有两个数')
    values = sorted(float(v) for v in value)
    if not all(math.isfinite(v) for v in values) or values[1] <= values[0]:
        raise ValueError('区间须为有限非零数')
    return values


def normalize(value, bounds, side):
    """Bad individual parts abstain. Pixel coordinates are never rescaled."""
    axis = int(side in 'EW')
    x0, x1 = (b[axis] for b in bounds)
    z0, z1 = (b[2] for b in bounds)
    good, doubts = [], []
    parts = value.get('parts', [])
    if not isinstance(parts, list):
        parts = [parts]
    for n, raw in enumerate(parts):
        try:
            p = dict(raw)
            x, z = interval(p['x']), interval(p['z'])
            slack = max(3, .1 * max(x1-x0, z1-z0))
            if x[0] < x0-slack or x[1] > x1+slack or z[0] < z0-slack or z[1] > z1+slack:
                raise ValueError('坐标远超米尺，疑似像素')
            x, z = [max(x0, x[0]), min(x1, x[1])], [max(z0, z[0]), min(z1, z[1])]
            if x[1] <= x[0] or z[1] <= z[0] or p['kind'] not in KINDS:
                raise ValueError('范围在墙外或种类无效')
            item = dict(x=x, z=z, kind=p['kind'], why=str(p.get('why', '')))
            if p['kind'] == 'windows':
                first = interval(p['first'])
                rise, width, pitch = (float(p[k]) for k in ('rise', 'width', 'pitch'))
                if not all(math.isfinite(v) for v in (rise, width, pitch)) or not (
                        rise >= first[1]-first[0] > .08 and pitch >= width > .08
                        and width <= x1-x0+slack and first[0] >= z0-slack and first[1] <= z1+slack):
                    raise ValueError('窗排尺寸无效')
                item.update(first=first, rise=rise, width=width, pitch=pitch)
            good.append(item)
        except (ValueError, TypeError, KeyError, OverflowError):
            doubts.append(f'第 {n+1} 段范围或尺寸无效，保留底稿')
    value['parts'] = good
    # Parts are observations, never a channel for arbitrary legacy edits.
    value.pop('operations', None)
    value.setdefault('uncertain', []).extend(doubts)
    return value


def table(levels):
    from declare import ids
    z, result = 0., []
    for row in levels:
        z = row.get('z', z)
        for name in ids(row['id']):
            result.append(dict(id=name, z=z, h=row['h']))
            z += row['h']
    ground = next((l for l in result if l['id'] == 'G'), result[0])
    return [l for l in result if l['z'] >= ground['z']+ground['h']-1e-6 and l['id'] != ground['id']]


def edges(lo, hi):
    return np.array([lo, *range(math.floor(lo)+1, math.ceil(hi)), hi])


def rectangles(mask, xs, zs):
    """Coalesce identical horizontal runs in adjacent grid rows."""
    active = {}
    for j in range(len(zs)):
        row = mask[j] if j < len(zs)-1 else np.zeros(len(xs)-1, bool)
        changes = np.diff(np.r_[False, row, False].astype(int))
        runs = set(zip(np.where(changes == 1)[0], np.where(changes == -1)[0]))
        for run in list(active):
            if run not in runs:
                yield sh.box(xs[run[0]], zs[active.pop(run)], xs[run[1]], zs[j])
        for run in runs:
            active.setdefault(run, j)


def distance(a, b):
    fields = ('x', 'z', 'first') if a['kind'] == 'windows' else ('x', 'z')
    d = sum(sum(abs(u-v) for u, v in zip(a[k], b[k])) /
            max(1, (a[k][1]-a[k][0]+b[k][1]-b[k][0])/2) for k in fields)
    if a['kind'] == 'windows':
        d += sum(abs(a[k]-b[k])/max(1, (a[k]+b[k])/2) for k in ('rise', 'width', 'pitch'))
    return d


def pieces(shape):
    return [p for p in sh.get_parts(shape) if p.area > .0064]


def opening_rectangles(shape):
    """Exact orthogonal strips, including sub-metre edges and holes."""
    if shape.is_empty:
        return
    x, _, X, _ = shape.bounds
    ys = sorted(set(sh.get_coordinates(shape)[:, 1]))
    for lo, hi in zip(ys, ys[1:]):
        if hi-lo < 1e-7:
            continue
        mid = (lo+hi)/2
        for line in sh.get_parts(shape.intersection(sh.LineString([(x, mid), (X, mid)]))):
            if line.geom_type == 'LineString' and line.length > .08:
                yield sh.box(line.bounds[0], lo, line.bounds[2], hi)


def window_positions(p, windows, floors):
    """Anchor to measured rows, then to storeys, finally to a fixed rise."""
    rise = p['rise']
    anchors = []
    for old in windows:
        x,z,X,Z = old.bounds
        if (min(X,p['x'][1])-max(x,p['x'][0]) > .5*min(X-x,p['x'][1]-p['x'][0])
                and p['z'][0] <= (z+Z)/2 <= p['z'][1]):
            anchors.append((z,Z,max(x,p['x'][0]),min(X,p['x'][1])))
    groups = []
    for a,b,x,X in sorted(set(anchors)):
        if groups and abs(a-np.median([v[0] for v in groups[-1]])) < .35:
            groups[-1].append((a,b,x,X))
        else: groups.append([(a,b,x,X)])
    # Isolated staggered service windows are kept, but must not seed a full
    # main row across the segment. Measure union coverage, not facet copies.
    support = [sh.union_all([sh.box(x,0,X,1)for _,_,x,X in g]).area for g in groups]
    rows = [tuple(np.median(np.array(g)[:,:2],axis=0)) for g,s in zip(groups,support)
            if s >= .7*max(support)]
    if rows:
        result = list(rows)
        for (a,b),(c,d) in zip(rows,rows[1:]):
            if c-a < 1.5*rise: continue
            n = max(2, int(math.floor((c-a)/rise+.5)))
            result.extend((a+(c-a)*j/n,b+(d-b)*j/n) for j in range(1,n))
        a,b = rows[0]
        while a-rise >= p['z'][0]-.001:
            a,b = a-rise,b-rise
            result.append((a,b))
        a,b = rows[-1]
        while a+rise < p['z'][1]:
            a,b = a+rise,b+rise
            result.append((a,b))
        return sorted(result)
    h = float(np.median([l['h'] for l in floors]))
    if .75*h <= rise <= 1.25*h:
        first = next((l for l in floors if l['z'] <= p['first'][0] < l['z']+l['h']),
                     min(floors,key=lambda l:abs(l['z']-p['first'][0])))
        lo,hi = (v-first['z'] for v in p['first'])
        return [(l['z']+lo,l['z']+hi) for l in floors
                if l['z']+hi > p['z'][0] and l['z']+lo < p['z'][1]]
    bottom,top = p['first']
    start = max(0,math.ceil((p['z'][0]-top)/rise))
    stop = min(2000,math.ceil((p['z'][1]-bottom)/rise))
    return [(bottom+j*rise,top+j*rise) for j in range(start,stop)]


def reconcile(values, records, bounds, side, levels, repeats=3, ground_top=None):
    floors = table(levels)
    if not floors:
        return [], []
    axis = int(side in 'EW')
    xs = edges(bounds[0][axis], bounds[1][axis])
    zs = edges(max(bounds[0][2], min(l['z'] for l in floors)), bounds[1][2])
    if len(zs) < 2:
        return [], []
    cx, cz = np.meshgrid((xs[:-1]+xs[1:])/2, (zs[:-1]+zs[1:])/2)
    shape = cx.shape
    ballots, owners, observations = [], [], []
    for value in values:
        value = normalize(dict(value, uncertain=list(value.get('uncertain') or [])), bounds, side)
        parts = value['parts']
        # The asked boundary was provisional. Extend only the immediately
        # adjacent observation across a small newly exposed upper-floor gap.
        floor_top = min(l['z'] for l in floors)
        if ground_top is not None and 0 < ground_top-floor_top <= 1.5:
            for p in parts:
                if abs(p['z'][0]-ground_top) <= .35:
                    p['z'] = [floor_top,p['z'][1]]
        labels, owner = np.zeros(shape, int), np.full(shape, -1, int)
        for n, p in enumerate(parts):
            hit = (cx >= p['x'][0]) & (cx < p['x'][1]) & (cz >= p['z'][0]) & (cz < p['z'][1])
            conflict = hit & (labels != 0) & (labels != KINDS.index(p['kind'])+1)
            fresh = hit & (labels == 0)
            labels[fresh], owner[fresh] = KINDS.index(p['kind'])+1, n
            labels[conflict], owner[conflict] = 4, -1
        ballots.append(labels)
        owners.append(owner)
        observations.append(parts)
    quorum = max(2, repeats//2+1)
    votes = np.array(ballots) if ballots else np.zeros((0, *shape), int)
    decided = np.zeros(shape, int)
    for k in (1, 2, 3):
        decided[(votes == k).sum(0) >= quorum] = k
    unanimous = (votes == 3).sum(0) >= max(3, repeats)
    doubts = [dict(path='upper/'+side, reason='米格未过半，保留底稿',
                   x=[p.bounds[0], p.bounds[2]], z=[p.bounds[1], p.bounds[3]])
              for p in rectangles(decided == 0, xs, zs)]
    regions = {k: sh.union_all(list(rectangles(decided == k, xs, zs))) for k in (1, 2, 3)}
    solid3 = sh.union_all(list(rectangles(unanimous, xs, zs)))
    operations, kept, kept_windows = [], [], []
    domain = sh.box(xs[0], zs[0], xs[-1], zs[-1])
    # Each box, including a copy on a depth-specific facet, is checked alone.
    # A scoped drop removes only this rectangle, not its siblings or a new row.
    for record in records:
        if record.get('side') != side:
            continue
        for box in record.get('boxes', []):
            if box['kind'] not in ('window', 'band', 'curtain'):
                continue
            p = sh.box(box['x'][0], box['z'][0], box['x'][1], box['z'][1]).intersection(domain)
            if p.is_empty:
                continue
            cuts = solid3 if box['kind'] in ('window', 'band') else sh.GeometryCollection()
            if box['kind'] == 'curtain':
                against = regions[1].union(regions[3])
                if p.intersection(against).area > p.area/2:
                    cuts = p.difference(regions[2])
            removed = p.intersection(cuts)
            for rect in opening_rectangles(removed):
                a, b, c, d = rect.bounds
                operations.append(dict(drop=[record['id']], x=[a, c], z=[b, d], levels=[l['id'] for l in floors]))
            retained = pieces(p.difference(removed))
            kept.extend(retained)
            if box['kind'] in ('window', 'band'):
                kept_windows.extend(retained)
    baseline = sh.union_all(kept)
    # The existing texture measurements may be a few decimetres away from
    # an independent ruler reading. That is agreement, not a missing row.
    nearby = baseline.buffer(.4, join_style=2)
    # Each cell picks the medoid of the agreeing readings. A reader cannot
    # outvote the other ballots by splitting the same area into many parts.
    chosen = {}
    for j, i in zip(*np.where((decided == 1) | (decided == 2))):
        kind = decided[j, i]
        options = [(r, int(owners[r][j, i])) for r in range(len(ballots))
                   if ballots[r][j, i] == kind and owners[r][j, i] >= 0]
        winner = min(options, key=lambda a: (sum(distance(observations[a[0]][a[1]], observations[b[0]][b[1]]) for b in options), a))
        chosen.setdefault(winner, np.zeros(shape, bool))[j, i] = True
    additions = sh.GeometryCollection()
    def add(rect, kind, rise=None):
        nonlocal additions
        if kind == 1 and rect.intersection(nearby).area >= .5*rect.area:
            return
        cover = baseline.union(additions)
        if kind == 1 and rise:
            x, z, X, Z = rect.bounds
            # A ruler's repeated phase can drift while the texture detector
            # still has the precise window. Match the nearest row within
            # less than half a repeat, and keep its horizontal coverage.
            aligned = []
            for old in kept_windows:
                a, b, c, d = old.bounds
                if min(X, c) > max(x, a) and abs((b+d-z-Z)/2) < .4*rise:
                    aligned.append(sh.box(a, z, c, Z))
            cover = cover.union(sh.union_all(aligned))
        missing = rect.difference(cover)
        if missing.area < .5*rect.area:
            return
        for strip in opening_rectangles(missing):
            a, b, c, d = strip.bounds
            if c-a < .08 or d-b < .08:
                continue
            for l in floors:
                low, high = max(b, l['z']), min(d, l['z']+l['h'])
                if high-low < .08:
                    continue
                op = dict(levels=[l['id']], mask='opening', **{'from':a, 'to':c})
                if kind == 1:
                    op.update(window=[low-l['z'], high-l['z']], width=c-a, pitch=c-a, fit=False)
                else:
                    op.update(curtain=True, glass_z=[low-l['z'], high-l['z']])
                operations.append(op)
            additions = additions.union(strip)
    for (r, n), mask in chosen.items():
        p = observations[r][n]
        accepted = sh.union_all(list(rectangles(mask, xs, zs)))
        if p['kind'] == 'curtain':
            for rect in rectangles(mask, xs, zs):
                add(rect.intersection(sh.box(p['x'][0], p['z'][0], p['x'][1], p['z'][1])), 2)
            continue
        count = min(2000, max(0, math.floor((p['x'][1]-p['x'][0]-p['width']+.001)/p['pitch'])+1))
        for bottom,top in window_positions(p,kept_windows,floors):
            lo, hi = max(p['z'][0], bottom), min(p['z'][1], top)
            if hi <= lo:
                continue
            for col in range(count):
                x = p['x'][0]+col*p['pitch']
                rect = sh.box(x, lo, min(p['x'][1], x+p['width']), hi)
                # Retain measured edges inside the accepted cells; boundary
                # clipping must never add glass in an undecided cell.
                if rect.intersection(accepted).area > rect.area/2:
                    add(rect.intersection(accepted), 1, p['rise'])
    return operations, doubts
