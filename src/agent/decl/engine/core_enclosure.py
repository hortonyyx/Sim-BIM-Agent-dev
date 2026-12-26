"""Recover unclaimed circulation inside a measured core, never inside a room.

All distances use the compiler's world metre frame. Only the primary-use
remainder can be reassigned, after explicit claims and planar regularization.
"""
import json
from pathlib import Path

import numpy as np
import shapely as sh


DEFAULTS = dict(enabled=True, link_m=3.5, gap_m=3.0, notch_m=1.0,
                wall_search_m=1.0, wall_cover=.65, shell_occupancy=.55,
                min_hubs=2, thin_m=.35, min_area_m2=.12, contact_m=.75,
                min_edge_m=.01)


def configure(b, ws):
    """Read the frozen reader configuration, including on a later manual build."""
    path = Path(ws)/'read/state.json'
    profile = json.loads(path.read_bytes()).get('profile', {}) if path.is_file() else {}
    b.core_enclosure = {**DEFAULTS, **profile.get('core_enclosure', {})}


def parts(g):
    # Boolean intersections can repeat a vertex a few ulps apart. Such an edge
    # has no geometry, but can produce a zero-normal face during publication.
    from rescue import grid
    return [q for p in sh.get_parts(g) if p.geom_type == 'Polygon' and p.area > 1e-8
            for q in sh.get_parts(grid(p)) if q.geom_type == 'Polygon' and q.area > 1e-8]


def hall(role):
    from declare import role_name
    return role_name(role) in ('corridor', 'lobby')


def hub(role):
    from declare import core_use
    return core_use(role) in ('stairwell', 'lift')


def short_edges(g, cfg):
    """The existing compiler rejects edges below a centimetre."""
    found = set()
    for p in sh.get_parts(g):
        if p.geom_type != 'Polygon':
            continue
        for ring in (p.exterior, *p.interiors):
            xy = list(ring.coords)
            for a, z in zip(xy, xy[1:]):
                if sh.Point(a).distance(sh.Point(z)) < cfg['min_edge_m']-1e-9:
                    found.add(tuple(sorted((tuple(a), tuple(z)))))
    return found


def groups(cells, plan, cfg, local_core=None):
    from declare import role_name
    from access import unit
    units = [p for role, p in plan['rooms'].values() if p is not None
             and unit(dict(role=role))]
    seeds = []
    for name, c in cells.items():
        r, p = c['role'], c['p']
        if c['core'] and local_core is not None and name not in local_core:
            continue
        if not (hub(r) or r.startswith(('shaft.', 'plant.')) or role_name(r) == 'restroom'):
            continue
        # Toilets enclosed in an explicitly bounded unit cannot grow a core.
        if not hub(r) and any(u.covers(p.representative_point()) for u in units):
            continue
        seeds.append((name, c))
    unseen = set(range(len(seeds)))
    while unseen:
        todo = [min(unseen)]
        unseen.remove(todo[0])
        component = []
        while todo:
            i = todo.pop()
            component.append(seeds[i])
            near = [j for j in sorted(unseen) if seeds[i][1]['p'].distance(seeds[j][1]['p']) <= cfg['link_m']]
            unseen.difference_update(near)
            todo.extend(near)
        if sum(hub(c['role']) for _, c in component) >= cfg['min_hubs']:
            yield component


def measured_shell(plan, support, cfg, drawings):
    """A four-sided, substantially printed enclosure can override a shallow hull."""
    import paper
    import align
    c = plan.get('c')
    if not c:
        return None
    d = next((d for d in drawings if c['file'] == d['file']), None)
    if d is None:
        return None
    # blocks.survey measures rails in the first candidate's world frame.
    transform = paper.matrix(c) @ np.linalg.inv(paper.matrix(d['candidates'][0]))
    rails = list(align._remap(d.get('rails', []), transform[:2]))
    bounds = support.bounds
    measured = []
    for block in d.get('blocks', []):
        p = paper.geometry(paper.matrix(c), sh.Polygon(block['outer'], block.get('holes', [])))
        if p.area and support.intersection(p).area >= .95*support.area and support.intersection(p).area >= cfg['shell_occupancy']*p.area:
            if max(abs(a-b) for a, b in zip(p.bounds, bounds)) <= cfg['wall_search_m']:
                measured.append(p)
    if measured:
        return min(measured, key=lambda p: p.area)
    choices = []
    for side in range(4):
        axis, v = side % 2, bounds[side]
        lo, hi = bounds[1-axis], bounds[3-axis]
        options = []
        for direction, at, a, z in rails:
            if direction != axis or abs(at-v) > cfg['wall_search_m']:
                continue
            spans = [sh.LineString([(max(a, lo), 0), (min(z, hi), 0)])
                     for dr, pos, a, z in rails if dr == axis and abs(pos-at) < .04 and min(z, hi) > max(a, lo)]
            cover = sh.union_all(spans).length/max(hi-lo, 1e-6)
            if cover >= cfg['wall_cover']:
                options.append((abs(at-v), at))
        if not options:
            return None
        choices.append(min(options)[1])
    if choices[2] <= choices[0] or choices[3] <= choices[1]:
        return None
    shell = sh.box(*choices)
    if support.intersection(shell).area < cfg['shell_occupancy']*shell.area:
        return None
    return shell


def enclosures(cells, plan, drawings, cfg, local_core=None):
    for component in groups(cells, plan, cfg, local_core):
        seeds = sh.union_all([c['p'] for _, c in component])
        local = seeds.envelope.buffer(cfg['notch_m'], join_style=2)
        halls = [c['p'].intersection(local) for c in cells.values() if hall(c['role'])
                 and c['p'].distance(seeds) <= cfg['link_m']]
        support = sh.union_all([seeds, *halls])
        shell = measured_shell(plan, support, cfg, drawings)
        if shell is None:
            # Closing never expands past the group's extent. Fill bounded holes;
            # then close only shallow exterior notches, without a global hull.
            closed = support.buffer(cfg['gap_m']/2, join_style=2).buffer(-cfg['gap_m']/2, join_style=2)
            filled = sh.union_all([sh.Polygon(p.exterior) for p in parts(closed)])
            border = support.envelope.boundary.buffer(cfg['notch_m']+1e-7, join_style=2)
            additions = [p for p in parts(filled.difference(support))
                         if p.distance(support.envelope.boundary) > 1e-7 or border.covers(p)]
            shell = sh.union_all([support, *additions]).intersection(support.envelope)
        yield shell.intersection(plan['out'])


def fill(b, k, plan, cells, large, rest):
    from rescue import grid
    cfg = getattr(b, 'core_enclosure', DEFAULTS)
    if not cfg['enabled'] or not rest or not large or not plan.get('c') or hall(rest[1]):
        return large
    # A borrowed coordinate frame with only shafts is not a floor plan.
    if isinstance(plan['raw'].get('core'), str) and not plan['raw'].get('$ref'):
        return large
    # Shafts merely propagated from other drawings remain obstacles, but cannot
    # establish a new enclosure on this drawing.
    local = ({n for n, c in cells.items() if c['core'] and
              b.aliases.get((k, c['base']), c['base']) in plan.get('core', {})}
             if hasattr(b, 'aliases') else None)
    shells = list(enclosures(cells, plan, b.pack['drawings'], cfg, local))
    if not shells:
        return large
    remaining = sh.union_all(large)
    gaps = parts(remaining.intersection(sh.union_all(shells)))
    taken = []
    existing_short = short_edges(remaining, cfg)
    for gap in sorted(gaps, key=lambda p: (*p.bounds, p.area)):
        leftover = sh.union_all(parts(remaining.difference(sh.union_all([*taken, gap]))))
        if short_edges(leftover, cfg)-existing_short:
            continue
        if gap.area < cfg['min_area_m2'] or gap.buffer(-cfg['thin_m']/2, join_style=2).is_empty:
            # Keep shaft edges fixed. A wall-thick strip goes to the room with
            # the longest actual shared edge, rather than creating a passage.
            nearby = sorted(((gap.boundary.intersection(c['p'].boundary).length, n)
                             for n, c in cells.items() if not c['core']), reverse=True)
            for contact, name in nearby:
                if contact <= 1e-7:
                    break
                merged = cells[name]['p'].union(gap)
                if merged.geom_type == 'Polygon' and merged.is_valid and not short_edges(grid(merged), cfg):
                    cells[name]['p'] = grid(merged)
                    taken.append(gap)
                    break
            continue
        neighbors = sorted(((gap.boundary.intersection(c['p'].boundary).length, n)
                            for n, c in cells.items() if hall(c['role'])), reverse=True)
        destination = None
        for contact, name in neighbors:
            if contact < cfg['contact_m']:
                break
            merged = cells[name]['p'].union(gap)
            if merged.geom_type == 'Polygon' and merged.is_valid and not short_edges(grid(merged), cfg):
                cells[name]['p'] = grid(merged)
                destination = name
                break
        if destination is None:
            if short_edges(gap, cfg):
                continue
            name = 'core_passage'
            while name in cells:
                name += '_'
            cells[name] = dict(role='circulation.general', p=gap, rest=True,
                               base=name, core=False, guess=True)
        taken.append(gap)
    if not taken:
        return large
    area = sh.union_all(taken).area
    b.stats.setdefault('core_enclosure', []).append(dict(plan=k, area_m2=round(area, 4)))
    return parts(remaining.difference(sh.union_all(taken)))


def apply(b, k, plan, cells):
    """Run after planar noding so adding a passage cannot refit a shaft edge."""
    from declare import canonical
    primary = {role for role, p in plan['rooms'].values() if p is None}
    if isinstance(plan['raw'].get('draft'), str):
        primary.add(canonical(plan['raw']['draft']))
    remaining = {n: c for n, c in cells.items() if c['rest'] and c['role'] in primary and not hall(c['role'])}
    if not remaining:
        return
    revised = {n: dict(c) for n, c in cells.items() if n not in remaining}
    before = len(b.stats.get('core_enclosure', []))
    fill(b, k, plan, revised, [c['p'] for c in remaining.values()],
         (next(iter(remaining)), next(iter(remaining.values()))['role']))
    if len(b.stats.get('core_enclosure', [])) == before:
        return
    claimed = sh.union_all([c['p'] for c in revised.values()])
    for name, c in remaining.items():
        for i, p in enumerate(parts(c['p'].difference(claimed))):
            sid = name if i == 0 else name+'_'+str(i+1)
            while sid in revised:
                sid += '_'
            revised[sid] = dict(c, p=p)
    cells.clear()
    cells.update(revised)


def audit(b):
    """Report the actual floor and shaft; missing plans get no invented route."""
    cfg = getattr(b, 'core_enclosure', DEFAULTS)
    if not cfg['enabled']:
        return
    for level in b.levels:
        cells = level['layout']['cells']
        public = [c['p'] for c in cells.values() if hall(c['role']) or c['role'].startswith('parking.')]
        for name, cell in cells.items():
            if cell['role']=='shaft.lift' and 'lift_doors' in level['layout']:
                continue  # 停层门已按井号、层号合并提示。
            if hub(cell['role']) and not any(cell['p'].buffer(.35).intersection(p).area > .15 for p in public):
                b.review.append(f"核心筒通道待核对：{level['id']} 层 {name}（{cell['role']}）不挨任何通道，请对平面核查")
