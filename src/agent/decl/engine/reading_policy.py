"""Typed reading issues shared by landing, publication and the product tools."""
from copy import deepcopy
import json
from pathlib import Path


def read(path, default=None):
    return json.loads(path.read_text('utf-8-sig')) if path.exists() else deepcopy(default)


def write(path, value):
    from readers import write as atomic
    atomic(path, value)


def issue(b, code, message, plan=None, drawing=None, box=None, kind='visual'):
    row = dict(code=code, kind=kind, message=message, plan=plan, drawing=drawing, box=box)
    b.stats.setdefault('reading_issues', []).append(row)
    b.errors.append(message)


def unresolved(state, message, kind='visual', plan=None, drawing=None):
    state.setdefault('unresolved', [])
    if message not in state['unresolved']:state['unresolved'].append(message)
    row = dict(code='reading_missing', kind=kind, message=message, plan=plan, drawing=drawing)
    if row not in state.setdefault('issues', []):state['issues'].append(row)


def active(ws):
    if (ws/'read/fallback.json').exists():return False
    return (ws/'read/state.json').exists() or (ws/'audit/reading-policy.json').exists()


def asked(ws, row):
    """An actual answered picture question about this issue or its plan."""
    for path in (ws/'read').glob('repair[0-9]*.json'):
        manifest = read(path, {})
        for job in manifest.get('jobs', []) if isinstance(manifest, dict) else []:
            same = row['message'] in job.get('text', '') or (
                row.get('plan') and job.get('plan_key') == row['plan']) or (
                row.get('drawing') and job.get('drawing') == row['drawing'])
            if same and job.get('images') and (ws/'read/answers'/(job['id']+'.json')).exists():
                return True
    return False


def classify(ws, audit, state=None, final=False):
    """Unclassified failures stay hard. Decisions never depend on Chinese text."""
    if not active(ws):return audit
    state = state if state is not None else read(ws/'read/state.json', {})
    policy = read(ws/'audit/reading-policy.json', {})
    final = final or policy.get('final', False)
    rows = [*audit.get('reading_issues', []), *state.get('issues', [])]
    by_text = {r['message']: r for r in rows}
    errors = list(dict.fromkeys([*audit.get('errors', []), *state.get('unresolved', [])]))
    review = list(audit.get('review', []))
    hard, deferred = [], []
    for message in errors:
        row = by_text.get(message, dict(code='hard', kind='hard', message=message))
        soft = row['kind'] == 'processed' or final and row['kind'] == 'visual' and asked(ws, row)
        record = dict(row, status='review' if soft else 'must_fix')
        if soft:
            deferred.append(record)
            review.append('待核对 · '+message)
        else:hard.append(message)
    # Deferred items survive ordinary edits; a check sees them before the rest.
    for row in policy.get('deferred', []):
        if row not in deferred:deferred.append(row)
        review.append('待核对 · '+row['message'])
    audit.update(errors=hard, review=list(dict.fromkeys(review)),
                 reading_issues=rows, deferred=deferred,
                 ok=bool(not hard and audit.get('published') and audit.get('kernel_ok', audit.get('ok'))))
    write(ws/'audit/reading-policy.json', dict(final=final, deferred=deferred))
    notes = read(ws/'uncertainties.json', [])
    for row in deferred:
        note = dict(path=row.get('plan') or row.get('drawing') or 'building.json',
                    reason=row['message'], code=row['code'], status='待核对')
        if note not in notes:notes.append(note)
    for note in notes:
        if note.get('status') == '待核对':review.append('待核对 · '+note['path']+'：'+note['reason'])
    audit['review'] = list(dict.fromkeys(review))
    if notes:write(ws/'uncertainties.json', notes)
    return audit


def package_notes(ws, audit):
    """Ship the same ledger; geometry and quantity verification remain independent."""
    manifest = ws/'out/datapackage.json'
    if not audit.get('published') or not manifest.exists():return
    notes = read(ws/'uncertainties.json', [])
    # Hard issues accompany a deliverable draft too, never silently disappear.
    notes = [*notes, *(dict(path='building.json', reason=e, status='必须改') for e in audit.get('errors', []))]
    if not notes:return
    write(ws/'out/uncertainties.json', notes)
    value = read(manifest)
    if not any(r['path'] == 'uncertainties.json' for r in value['resources']):
        value['resources'].append(dict(name='uncertainties', path='uncertainties.json', role='audit'))
    write(manifest, value)


def fill_unknown(ws):
    """Fill only unknown declarations, by same drawing, adjacent floor, then building use."""
    import merge
    from reading_repairs import floor_at_height, own_image
    data = read(ws/'building.json', {})
    resolved = read(ws/'read/resolved.json', {})
    plans = data.get('plans', {})
    minimum=read(ws/'read/state.json', {}).get('profile', {}).get('repair', {}).get('unknown_min_area', 20)
    large=set()
    for space in read(ws/'out/building.json', {}).get('spaces', []):
        if space.get('function') != 'unknown.general':continue
        import shapely as sh
        for section in space.get('sections', []):
            shape=section['outline']
            if sh.Polygon(shape['outer'], shape.get('holes', [])).area < minimum:continue
            level=floor_at_height(data.get('levels', []), section['z'])
            if level:large.add(level['plan'])
    # Older checkpoints did not retain the unpictured floor's explicit answer.
    # Read that answer again before considering a neighbouring floor's use.
    if any(k not in resolved.get('plan_uses', {}) for k in large):
        import readers
        uses={}
        for name in ('beat2','beat2-schema'):
            for job in read(ws/f'read/{name}.json', {}).get('jobs', []):
                if job['kind'] != 'missing_use':continue
                answer=read(ws/'read/answers'/(job['id']+'.json'), {})
                try:value=readers.parse(answer.get('text',''))
                except ValueError:continue
                if not answer.get('error') and isinstance(value,dict) and merge.usable(value.get('major_use')):
                    uses[job['target']]=value['major_use']
        for segment in resolved.get('missing_segments', []):
            for level in data.get('levels', []):
                if level['id'] in segment.get('levels', []) and segment['id'] in uses:
                    resolved.setdefault('plan_uses', {}).setdefault(level['plan'],uses[segment['id']])
    def known(role):return merge.usable(role) and role != 'unknown.general'
    def main(plan, key=None):
        rooms = plan.get('rooms', {})
        roles = [plan.get('draft')]
        if isinstance(rooms, str):roles.append(rooms)
        elif isinstance(rooms, dict):
            roles += [v[0] for v in rooms.values() if isinstance(v, list) and len(v) == 2 and v[1] == 'rest']
        roles += [resolved.get('plan_uses', {}).get(key),
                  resolved.get('major_uses', {}).get(own_image(plans,key) if key else plan.get('image'))]
        return next((r for r in roles if known(r)), None)
    changed = []
    def usage_plan(key, seen=()):
        if key in seen or key not in plans:return {}
        raw=plans[key]
        value=usage_plan(raw['$ref'],(*seen,key)) if isinstance(raw.get('$ref'),str) else {}
        value=deepcopy(value)
        for field,entry in raw.items():
            if field=='rooms' and isinstance(entry,dict) and isinstance(value.get(field),dict):
                value[field]={**value[field],**entry}
            else:value[field]=entry
        return value
    # A core reference supplies geometry, never the other floor's room uses.
    originals = {k: usage_plan(k) for k in plans}
    for key, plan in plans.items():
        effective = originals[key]
        rooms = effective.get('rooms', {})
        unknown = key in large or effective.get('draft') == 'unknown.general' or rooms == 'unknown.general' or (
            isinstance(rooms, dict) and any(isinstance(v, list) and v and v[0] == 'unknown.general' for v in rooms.values()))
        if not unknown:continue
        role, source = main(effective,key), '同图主要用途'
        if role and role==resolved.get('plan_uses', {}).get(key):source='已读出的本层用途'
        if not role:
            positions = [i for i,l in enumerate(data.get('levels', [])) if l.get('plan') == key]
            neighbors = [(abs(i-j), main(originals.get(l.get('plan'), {}),l.get('plan')))
                         for i in positions for j,l in enumerate(data.get('levels', [])) if l.get('plan') != key]
            role = next((r for _,r in sorted(neighbors, key=lambda v:v[0]) if r), None)
            source = '邻层主要用途'
        if not role:
            role = resolved.get('building_use', {}).get('major_use')
            source = '整栋主要用途'
        if not known(role):continue
        if effective.get('draft') == 'unknown.general':plan['draft'] = role
        if rooms == 'unknown.general':plan['rooms'] = role
        elif isinstance(rooms, dict):
            replaced=False
            for name,spec in rooms.items():
                if isinstance(spec, list) and spec and spec[0] == 'unknown.general':
                    plan.setdefault('rooms', {})[name] = [role, *spec[1:]]
                    replaced=True
            if key in large and not replaced and not any(isinstance(v,list) and len(v)==2 and v[1]=='rest' for v in rooms.values()):
                name='推断余区'
                while name in rooms:name+='补'
                plan.setdefault('rooms', {})[name]=[role,'rest']
        if isinstance(effective.get('use'), dict):
            for token,value in effective['use'].items():
                if value == 'unknown.general':plan.setdefault('use', {})[token] = role
        plan['inferred'] = True
        changed.append(dict(path='plans.'+key, reason='用途按'+source+'推断为 '+role, status='待核对', code='inferred_use'))
    if changed:
        guesses = data.setdefault('guesses', [])
        for row in changed:
            text = row['path']+'：'+row['reason']+'，请核对用途'
            if text not in guesses:guesses.append(text)
        write(ws/'building.json', data)
        notes = read(ws/'uncertainties.json', [])
        write(ws/'uncertainties.json', notes+[r for r in changed if r not in notes])
    return changed
