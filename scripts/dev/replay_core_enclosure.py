"""Replay frozen accepted declarations, with and without core enclosure recovery.

No transport, questions or credentials are opened. Source runs stay read-only.
Example: python -B scripts/dev/replay_core_enclosure.py --source ARCHIVE --output DEST
Use --land to also build and publish both versions through the normal compiler.
"""
import argparse
from contextlib import redirect_stdout
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import sys


ENGINE = Path(__file__).resolve().parents[2]/'src/agent/decl/engine'
sys.path.insert(0, str(ENGINE))
for name in ('OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'OMP_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    os.environ[name] = '1'
import shapely as sh
import core_enclosure as C
import declare
import prepare
import rescue


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n', encoding='utf8')


def snapshot(b):
    return {l['id']: dict(template=l['template'], z=l['z'], h=l['height'], cells={
        n: dict(role=c['role'], rest=c['rest'], core=c['core'], base=c['base'],
                outer=list(c['p'].exterior.coords), holes=[list(h.coords) for h in c['p'].interiors])
        for n, c in l['layout']['cells'].items()}) for l in b.levels}


def geometry(cell):
    return sh.Polygon(cell['outer'], cell['holes'])


def isolated(level):
    cells = level['cells']
    public = [geometry(c) for c in cells.values() if C.hall(c['role']) or c['role'].startswith('parking.')]
    return [n for n, c in cells.items() if C.hub(c['role']) and
            not any(geometry(c).buffer(.35).intersection(p).area > .15 for p in public)]


def uses(level):
    result = {}
    for c in level['cells'].values():
        result[c['role']] = result.get(c['role'], 0)+geometry(c).area
    return result


def replay(source, output, land=False):
    data = prepare.read(source/'building.json')
    original = (source/'building.json').read_bytes()
    snapshots, errors = [], []
    for enabled, tag in ((False, 'before'), (True, 'after')):
        pk = prepare.read(source/'pack/pack.json')
        d = deepcopy(data)
        rescue.defaults(d, pk)
        b = declare.Building(d, pk)
        C.configure(b, source)
        b.core_enclosure['enabled'] = enabled
        b.layout()
        rescue.prepare_layouts(b)
        rescue.soft(b)
        scenes = snapshot(b)
        snapshots.append(scenes)
        errors.append(list(b.errors))
        write(output/tag/'layouts.json', scenes)
        if land:
            run = output/tag
            if not (run/'pack').exists():
                shutil.copytree(source/'pack', run/'pack')
            (run/'building.json').write_bytes(original)
            state = prepare.read(source/'read/state.json')
            state['profile']['core_enclosure'] = dict(b.core_enclosure)
            write(run/'read/state.json', state)
            # A disabled baseline is independent of changes to recovery rules.
            if not enabled and (run/'landing-result.json').is_file():
                continue
            previous = Path.cwd()
            try:
                os.chdir(run)
                import go
                with (run/'landing.log').open('w', encoding='utf8') as log, redirect_stdout(log):
                    code = go.run(run/'building.json')
                audit = prepare.read(run/'audit/result.json')
                write(run/'landing-result.json', dict(code=code, published=audit['published'], errors=audit['errors']))
            finally:
                os.chdir(previous)
    before, after = snapshots
    changes = []
    for floor in before:
        a, z = before[floor], after[floor]
        if a == z:
            continue
        ua, uz = uses(a), uses(z)
        changes.append(dict(floor=floor, template=a['template'],
            moved_m2=round(sum(uz.get(k, 0)-ua.get(k, 0) for k in uz if C.hall(k)), 4),
            use_delta_m2={k:round(uz.get(k, 0)-ua.get(k, 0), 4) for k in sorted(set(ua)|set(uz))
                          if abs(uz.get(k, 0)-ua.get(k, 0)) > 1e-5},
            isolated_before=isolated(a), isolated_after=isolated(z)))
        assert {n:c for n,c in a['cells'].items() if c['core']} == {n:c for n,c in z['cells'].items() if c['core']}
    result = dict(source=str(source), changed=changes, floors=len(before),
                  layout_equal=before == after, errors_before=errors[0], errors_after=errors[1],
                  declaration_equal=(output/'before/building.json').read_bytes() == (output/'after/building.json').read_bytes() if land else True)
    if land:
        audits = [prepare.read(output/tag/'audit/result.json') for tag in ('before', 'after')]
        result['landing'] = [dict(published=a['published'], errors=a['errors']) for a in audits]
        assert len(audits[1]['errors']) <= len(audits[0]['errors'])
        if all((output/tag/'out/building.json').is_file() for tag in ('before', 'after')):
            models = [prepare.read(output/tag/'out/building.json') for tag in ('before', 'after')]
            def cores(m):
                return sorted(json.dumps([s['function'], s['sections']], sort_keys=True)
                              for s in m['spaces'] if s['function'].startswith(('stair.', 'shaft.')))
            def facade(m):
                return sorted(json.dumps({k:o.get(k) for k in ('kind', 'vertices', 'purpose', 'height', 'width')}, sort_keys=True)
                              for o in m['openings'] if o.get('exterior'))
            result['core_equal'] = cores(models[0]) == cores(models[1])
            result['facade_equal'] = facade(models[0]) == facade(models[1])
            assert result['core_equal'] and result['facade_equal'], result
    assert not set(errors[1])-set(errors[0]), result
    assert (source/'building.json').read_bytes() == original
    write(output/'result.json', result)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--land', action='store_true')
    args = p.parse_args()
    sources = [args.source] if (args.source/'building.json').is_file() else sorted(args.source.glob('KB-*'))
    results = []
    for source in sources:
        if not (source/'building.json').is_file():
            continue
        output = args.output if len(sources) == 1 else args.output/source.name
        result = replay(source.resolve(), output.resolve(), args.land)
        results.append(result)
        print(source.name, len(result['changed']), 'changed floors', flush=True)
    write(args.output/'results.json', results)


if __name__ == '__main__':
    main()
