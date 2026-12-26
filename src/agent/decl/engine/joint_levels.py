"""Reconcile exposed roofs, elevation spans and physical repetition before labels."""
from copy import deepcopy
import re


def exposed_roofs(pk, triangles, normals):
    """Measure only the horizontal faces outside the upper tower footprint."""
    import numpy as np
    from shapely.geometry import Polygon
    import prepare
    rows = pk.get('outlines', [])
    if not rows or not all('polygons' in r for r in rows):
        return []
    foot = max(r['area'] for r in rows)
    stable_depth = max(1.5, .5 * ((pk.get('level_hints') or {}).get('rise') or 3))
    groups = {}
    upward = triangles[normals > .95]
    for z in sorted(set(round(float(t[:, 2].mean()) * 4) / 4 for t in upward)):
        if not 1.5 < z < .6 * (pk['bounds'][1][2] - pk['bounds'][0][2]):
            continue
        below = [r for r in rows if r['z'][0] < z - .15 and r['z'][1] >= z - 3
                 and r['area'] > .15 * foot and r['z'][1]-r['z'][0] >= stable_depth]
        above = [r for r in rows if r['z'][1] > z + .15 and r['z'][0] < z + 4
                 and r['area'] > .15 * foot and r['z'][1]-r['z'][0] >= stable_depth]
        if not below or not above:
            continue
        low = max(below, key=lambda r:r['z'][1])
        high = min(above, key=lambda r:max(z + .15, r['z'][0]))
        residual = prepare.polygon(low).difference(prepare.polygon(high))
        if residual.area < .01 * foot:
            continue
        area = weighted_z = 0.
        for t in upward:
            height = float(t[:, 2].mean())
            if abs(height - z) > .126:
                continue
            a = Polygon(t[:, :2]).intersection(residual).area
            area += a
            weighted_z += a * height
        if area < .01 * foot:
            continue
        key = (tuple(low['z']), tuple(high['z']))
        entry = dict(z=round(weighted_z / area, 6), area_m2=round(area, 3),
                     residual_area_m2=round(residual.area, 3), lower_z=low['z'], tower_z=high['z'])
        groups.setdefault(key, []).append(entry)
    result = []
    for surfaces in groups.values():
        winner = max(surfaces, key=lambda r:r['area_m2'])
        winner['other_surfaces'] = [r for r in surfaces if r is not winner]
        result.append(winner)
    return sorted(result, key=lambda r:r['z'])


def positions(rows):
    result = {}; z = 0
    for row in rows:
        z = row.get('z', z)
        result[row['id']] = z
        z += row['h']
    return result


def stacked(levels, tolerance=.05):
    """Every stated bottom above ground meets the storey below it."""
    z = None
    for r in levels:
        if r['id'].startswith(('B', 'R', 'PH', 'UR')) or r.get('part'):
            continue
        stated = r.get('z')
        if None not in (z, stated) and abs(stated-z) > tolerance:
            return False
        z = (stated if stated is not None else z or 0) + r['h']
    return True


def whole_answer(tables, ws):
    """Field votes can splice two sound tables into one with a gap. Take one reader's table as it stands instead:
    the storey count most readers gave, then the one meeting most measurements, then the closest to the windows."""
    from collections import Counter
    import level_evidence as L
    import readers as R
    import storey_physics as S
    sound = [t for t in tables if stacked(t)]
    if not sound:
        return None
    pk = R.read(ws/'pack/pack.json'); path = ws/'read/resolved.json'
    ev = L.collect(R.read(path).get('facts', {}) if path.exists() else {})
    geom = pk.get('storey_geometry') or S.mesh_evidence(pk)
    rise = ((S.spacing(pk) or {}).get('rise')) or 0
    counts = Counter(len(t) for t in tables)

    def merit(levels):
        checks = comparisons(dict(levels=levels), ev, geom, rise) if rise else {}
        met = sum(bool(checks.get(k)) for k in ('elevation_matches', 'exposed_roof_matches', 'section_matches'))
        repeated = sorted(abs(r['h']/rise-1) for r in levels[1:-1]) if rise else []
        return counts[len(levels)], met, -(repeated[len(repeated)//2] if repeated else 0)
    return max(sound, key=merit)


def comparisons(candidate, ev, geom, rise):
    pos = positions(candidate['levels'])
    anchors = sorted(((pos[n], n, value) for n, value in ev.get('elevations', {}).items() if n in pos))
    spans = [dict(from_id=a[1], to_id=b[1], printed_m=b[2]-a[2],
                  candidate_m=pos[b[1]]-pos[a[1]], delta_m=(pos[b[1]]-pos[a[1]])-(b[2]-a[2]))
             for a,b in zip(anchors, anchors[1:])]
    roofs = []
    for terrace in ev.get('terraces', []):
        for n in terrace['scope']:
            if n in pos and geom.get('exposed_roofs'):
                roof = min(geom['exposed_roofs'], key=lambda r:abs(r['z']-pos[n]))
                roofs.append(dict(id=n, candidate_z=pos[n], exposed_roof_z=roof['z'], delta_m=pos[n]-roof['z']))
    differences = candidate.get('evidence', {}).get('standard_height_differences', [])
    sections=[]
    main=[r for r in candidate['levels'] if not r['id'].startswith(('B','R','PH','UR'))]
    for section in ev.get('sections',[]):
        rows=section['rows']; same_count=len(rows)==len(main)
        mismatches=[]
        if same_count:
            for observed,selected in zip(rows,main):
                rel=observed['relative_height']
                # The top row is what is left up to the main roof, slab and parapet included; a section may well
                # draw that storey like the others.
                if rel=='tall' and selected['h']<=1.1*rise or rel=='standard' and selected is not main[-1] and abs(selected['h']/rise-1)>.05:
                    mismatches.append(selected['id'])
        sections.append(dict(source=section['source'],observed_count=len(rows),candidate_count=len(main),same_count=same_count,height_pattern_mismatches=mismatches))
    return dict(elevation_spans=spans, exposed_roof_floors=roofs,
                sections=sections,section_matches=all(r['same_count'] and not r['height_pattern_mismatches'] for r in sections),
                elevation_matches=bool(spans) and all(abs(s['delta_m']) <= .03 for s in spans),
                exposed_roof_matches=bool(roofs) and all(abs(r['delta_m']) <= .15 for r in roofs),
                window_matches=bool(differences) and all(abs(d['delta_percent']) <= 5 for d in differences))


def candidate(choices, pk, raw, ev, geom, rise):
    """Try physical counts, with a taller transition immediately above the roof.

    A simple one/one-and-a-half/two-storey transition is a hypothesis, not a
    printed dimension. Retain ambiguity when more than one count fits.
    """
    from level_evidence import mesh_height, above
    roofs = geom.get('exposed_roofs', [])
    elevations = ev.get('elevations', {})
    roof_height = mesh_height(pk, raw)
    if not roofs or len(elevations) < 2 or not roof_height or ev.get('conflicts'):
        return None
    pairs = []
    for terrace in ev.get('terraces', []):
        for low in terrace['scope']:
            if low not in elevations or not re.fullmatch(r'F\d+', low):
                continue
            for high in elevations:
                if re.fullmatch(r'F\d+', high) and int(high[1:]) > int(low[1:]):
                    pairs.append((low, high))
    fits = []
    for low, high in pairs:
        span = elevations[high] - elevations[low]
        if span <= 0:
            continue
        for roof in roofs:
            low_z = roof['z']; high_z = low_z + span
            if not rise < roof_height - high_z < 2.5 * rise:
                continue
            for count in range(1, int(span / (.95 * rise)) + 1):
                ratios=(1., 1.5, 2.)
                for section in ev.get('sections',[]):
                    tall=next((r.get('risers') for r in section['rows'] if r.get('id')==low),None)
                    typical=next((r.get('risers') for r in section['rows'] if r.get('relative_height')=='standard' and isinstance(r.get('risers'),(int,float)) and r['risers']>0),None)
                    if isinstance(tall,(int,float)) and tall>0 and typical:ratios=(tall/typical,)
                for ratio in ratios:
                    standard = span / (count + ratio)
                    if abs(standard / rise - 1) > .05:
                        continue
                    for base in choices:
                        pos = positions(base['levels'])
                        if low not in pos:
                            continue
                        i = next(i for i,r in enumerate(base['levels']) if r['id'] == low)
                        prefix = deepcopy(base['levels'][:i])
                        if not prefix or any(not above(r) for r in prefix):
                            continue
                        # Only the last unmeasured podium height absorbs the roof anchor.
                        last_z = positions(prefix)[prefix[-1]['id']]
                        prefix[-1]['h'] = low_z - last_z
                        if any(r['h'] < .95*rise or r['h'] > 2.5*rise for r in prefix):
                            # A low lintel mistaken for a slab can leave an
                            # impossible podium prefix. Refit its unmeasured
                            # heights together; keep every printed dimension.
                            fixed=sum(ev['heights'].get(r['id'],0) for r in prefix)
                            free=[r for r in prefix if r['id'] not in ev['heights']]
                            remaining=low_z-prefix[0].get('z',0)-fixed
                            prior={r['id']:r['h'] for r in base['levels'][:i]}
                            weights=[max(prior.get(r['id'],rise),rise) for r in free]
                            if free and remaining>0:
                                for r,w in zip(free,weights):r['h']=remaining*w/sum(weights)
                                for r in prefix[1:]:r.pop('z',None)
                        if any(r['h'] < .95*rise or r['h'] > 2.5*rise for r in prefix):
                            continue
                        if any(r['id'] in ev['heights'] and abs(r['h']/ev['heights'][r['id']]-1) > .03 for r in prefix):
                            continue
                        rows = prefix + [dict(id=low,h=round(ratio*standard,6))]
                        rows += [dict(id='F0',h=round(standard,6)) for _ in range(count)]
                        rows += [dict(id=high,h=round(roof_height + raw[0].get('z',0) - high_z,6))]
                        # Labels are assigned only after the physical interval count.
                        maximum = max([int(high[1:]), *[int(n[1:]) for ns in ev['scopes'].values() for n in ns if re.fullmatch(r'F\d+',n)]])
                        upper = [r for r in rows if r['id'].startswith('F')]
                        skipped = set(ev['skipped'])
                        protected = {n for ns in ev['scopes'].values() for n in ns} | set(elevations)
                        missing = maximum - len(upper)
                        if missing < len(skipped) or missing < 0:
                            continue
                        inferred = []
                        for n in [4,13,14,*range(1,maximum)]:
                            label = 'F'+str(n)
                            if n <= maximum and label not in protected and label not in skipped and len(skipped) < missing:
                                skipped.add(label); inferred.append(label)
                        labels = ['F'+str(n) for n in range(1,maximum+1) if 'F'+str(n) not in skipped]
                        if len(labels) != len(upper):
                            continue
                        for row,label in zip(upper,labels):
                            row['id'] = label
                        if any(r['id'] in ev['heights'] and abs(r['h']/ev['heights'][r['id']]-1) > .03 for r in rows):
                            continue
                        p = positions(rows)
                        if abs(p.get(low, -100)-low_z)>.01 or abs(p.get(high,-100)-high_z)>.01:
                            continue
                        if ev.get('sections'):
                            check=comparisons(dict(levels=rows),ev,geom,rise)
                            if not check['section_matches']:continue
                        rows += deepcopy([r for r in raw if not above(r) and not r['id'].startswith('B')])
                        for r in rows:r.pop('plan',None)
                        notes = ['楼号待核：物理层数由标高差、平屋面和窗排约束；暂跳 '+','.join(inferred)+'（优先考虑常跳号，未当成图上证据）'] if inferred else []
                        fits.append(dict(levels=rows, hypothesis='联合平屋面、标高差及窗排试物理层数；裙楼相邻层较高',
                            provenance={r['id']:'由两处标高推出' if low_z <= positions(rows)[r['id']] < high_z else '拟合' for r in rows},
                            numbering_uncertain=notes, skipped_ids=sorted(skipped),
                            evidence=dict(spacing=dict(rise=rise,stable=True),podium=geom,
                                standard_ids=[r['id'] for r in rows if abs(r['h']-standard)<1e-5],
                                transition_ratio_hypothesis=ratio,standard_interval=[low_z+ratio*standard,high_z],
                                physical_span_count=count+1,anchor_pair=[low,high],exposed_roof=roof)))
    unique = {}
    for fit in fits:
        key=tuple((r['id'],r['h']) for r in fit['levels'])
        unique.setdefault(key,fit)
    if len(unique) != 1:
        if not unique:return None
        patterns={(
            tuple(r['id'] for r in fit['levels']),fit['evidence']['physical_span_count'],
            round(fit['evidence']['transition_ratio_hypothesis'],6),
            tuple(fit['evidence']['anchor_pair'])) for fit in unique.values()}
        if len(patterns)!=1:return None
        # The upper physical solution may be unique while two unmarked
        # podium distributions remain possible. Retain that solution as a
        # hypothesis, rather than dropping the printed span altogether.
        prior={r['id']:r['h'] for r in raw}
        chosen=min(unique.values(),key=lambda fit:sum(abs(r['h']-prior.get(r['id'],r['h'])) for r in fit['levels']))
        chosen['podium_uncertain']=True
        chosen['hypothesis']+='；未标裙楼的高度分配不唯一'
        return chosen
    return next(iter(unique.values()))
