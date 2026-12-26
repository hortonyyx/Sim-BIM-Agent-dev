"""Durable guard for the final conversation after independent picture reading."""
from copy import deepcopy
import json
from pathlib import Path
import shutil


def load(path, default=None):
    return json.loads(path.read_text('utf-8-sig')) if path.exists() else deepcopy(default)


def save(path, value):
    from src.utils.save_file import save_json
    save_json(path, value)


def snapshot(run, audit):
    if audit.get('published') and (run/'out/building.json').exists():return load(run/'out/building.json')
    # Quantity checks may prevent packaging after geometry has passed. The
    # compiler's current source still supplies known areas for that draft.
    if not audit.get('kernel_ok') or not (run/'audit/source_model.json').exists():return None
    spaces=[]
    for space in load(run/'audit/source_model.json').get('spaces', []):
        sections=[]
        for section in space.get('sections') or [space]:
            polygon=section.get('polygon',space.get('polygon'))
            if not polygon:continue
            outline=polygon if isinstance(polygon,dict) else dict(outer=polygon,holes=section.get('holes',[]))
            sections.append(dict(z=section.get('z_floor',space.get('z_floor',0)),
                                 height=section.get('height',space.get('height',0)),outline=outline))
        role=space.get('role','unknown')
        spaces.append(dict(function='unknown.general' if role in ('unknown','unknown.general') else role,sections=sections))
    return dict(spaces=spaces)


def begin(run, result):
    path = run/'read/closeout.json'
    if path.exists():return
    audit = load(run/'audit/result.json', {})
    baseline = run/'read/closeout-base'
    baseline.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(run/'building.json', baseline/'building.json')
    geometry=snapshot(run,audit)
    if geometry is not None:save(baseline/'published.json',geometry)
    scopes = {r.get('plan') for r in result.get('issues', []) if r.get('message') in result['errors'] and r.get('plan')}
    # Old/structural diagnostics still carry template paths; this locates scope,
    # never decides the classification of a failure.
    from re import search, escape
    for key in load(run/'building.json').get('plans', {}):
        if any(search(r'plans\.'+escape(key)+r'(?=[.：\s]|$)', e) for e in result['errors']):scopes.add(key)
    save(path, dict(scopes=sorted(scopes), rejects=0, exhausted=False,
                    valid=bool(audit.get('kernel_ok')),
                    errors=result['errors']))


def deleted(old, new):
    """Every existing entry must still exist; replacing its geometry also removes walls."""
    if isinstance(old, dict) and isinstance(new, dict):
        return any(k not in new or deleted(v, new[k]) for k,v in old.items())
    if isinstance(old, list) and isinstance(new, list):
        return any(v not in new for v in old)
    return old != new


def declaration_losses(base, draft, scopes):
    errors = []
    def effective(data, key, seen=()):
        if key in seen:return {}
        raw=data.get('plans', {}).get(key, {})
        result=effective(data, raw['$ref'], (*seen,key)) if isinstance(raw.get('$ref'), str) else {}
        result=deepcopy(result)
        for field,value in raw.items():
            if field in ('rooms','core') and isinstance(value,dict) and isinstance(result.get(field),dict):
                result[field]={**result[field],**value}
            elif field=='core' and isinstance(value,str):
                result[field]=effective(data,value,(*seen,key)).get('core',value)
            else:result[field]=value
        return result
    for key in base.get('plans', {}):
        if key in scopes:continue
        old, new = effective(base,key), effective(draft,key)
        # These declarations determine walls, cores and local openings. A use
        # change with the same room polygon is allowed.
        for field in ('outline', 'core', 'doors', 'walls', 'windows', 'facades', '$ref', 'image', 'up', 'anchors'):
            if field in old and deleted(old[field], new.get(field)):
                errors.append('未点名模板 '+key+' 的 '+field+' 被删除或改动')
        if isinstance(old.get('rooms'), dict):
            rooms = new.get('rooms', {})
            for name, spec in old['rooms'].items():
                fresh = rooms.get(name) if isinstance(rooms, dict) else None
                geometry = spec[1:] if isinstance(spec, list) else {k:v for k,v in spec.items() if k not in ('role','function')} if isinstance(spec, dict) else spec
                other = fresh[1:] if isinstance(fresh, list) else {k:v for k,v in fresh.items() if k not in ('role','function')} if isinstance(fresh, dict) else fresh
                if geometry != other:errors.append('未点名模板 '+key+' 的房间墙 '+name+' 被删除或改动')
        if old.get('draft') and (not new.get('draft') or new.get('drop') != old.get('drop') or new.get('join') != old.get('join')):
            errors.append('未点名模板 '+key+' 的底稿分隔被删除或改动')
    # A global window row may serve several templates. Only rows explicitly
    # scoped entirely to named templates may be removed.
    allowed_levels = {l['id'] for l in base.get('levels', []) if l.get('plan') in scopes}
    for side, rows in base.get('facades', {}).items():
        for row in rows if isinstance(rows, list) else []:
            levels = row.get('levels')
            selected = set(levels) if isinstance(levels, list) else {levels} if levels else set()
            if selected and selected <= allowed_levels:continue
            if row not in draft.get('facades', {}).get(side, []):
                errors.append('未点名模板共用的 facades.'+side+' 窗或墙段被删除或改动')
    return errors


def coverage_losses(before, after):
    """Compare world area at every vertical interval, independent of room IDs."""
    import shapely as sh
    known = [sec for s in before.get('spaces', []) if s.get('function') != 'unknown.general' for sec in s.get('sections', [])]
    unknown = [sec for s in after.get('spaces', []) if s.get('function') == 'unknown.general' for sec in s.get('sections', [])]
    shapes=[(s['z'],s['z']+s['height'],sh.Polygon(s['outline']['outer'],s['outline'].get('holes', []))) for s in known]
    heights={v for lo,hi,_ in shapes for v in (lo,hi)}
    coverage={}
    errors = []
    for sec in unknown:
        poly = sh.Polygon(sec['outline']['outer'], sec['outline'].get('holes', []))
        cuts = sorted({sec['z'], sec['z']+sec['height'], *(v for v in heights if sec['z'] < v < sec['z']+sec['height'])})
        for lo,hi in zip(cuts,cuts[1:]):
            if hi-lo <= .001:continue
            z=(lo+hi)/2
            if z not in coverage:coverage[z]=sh.union_all([p for a,b,p in shapes if a <= z < b])
            area = poly.intersection(coverage[z]).area
            if area > .001:errors.append(f"标高 {lo:g}–{hi:g}m 已有用途的 {area:.3f}㎡ 变成未知")
    return errors


def check(run, draft, published=None):
    guard = load(run/'read/closeout.json', {})
    if not guard or not guard.get('valid'):return []
    base = run/'read/closeout-base'
    errors = declaration_losses(load(base/'building.json'), draft, set(guard['scopes']))
    if published is not None:errors += coverage_losses(load(base/'published.json', {}), published)
    return list(dict.fromkeys(errors))


def reject(run, errors):
    guard = load(run/'read/closeout.json')
    guard['rejects'] += 1
    guard.setdefault('rejections', []).append(errors)
    guard['exhausted'] = guard['rejects'] >= 2
    save(run/'read/closeout.json', guard)
    return guard


def retain(run):
    """Restore the exact pre-conversation draft and carry rejection reasons forward."""
    guard = load(run/'read/closeout.json')
    shutil.copyfile(run/'read/closeout-base/building.json', run/'building.json')
    ledger = load(run/'uncertainties.json', [])
    for errors in guard.get('rejections', []):
        for message in errors:
            row = dict(path='building.json', reason='收尾补丁退回，保留底稿：'+message+
                       '。改法：从保留的底稿只修点名项，保留已有用途及其余模板的墙、核心、窗', code='closeout_guard', status='待核对')
            if row not in ledger:ledger.append(row)
    save(run/'uncertainties.json', ledger)


def images(run, result):
    from scripts.tool_scripts.scaffold_mcp import picture
    rows = result.get('repair_images', [])
    found = []
    for row in rows:
        for name in row['images']:
            path = (run/name).resolve()
            if path.is_relative_to(run) and path.is_file():
                found.append((row['message'], picture(path, limit=1600)))
                break
        if len(found) == 6:break
    return found
