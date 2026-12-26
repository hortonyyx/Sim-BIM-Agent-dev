"""Landing and per-call engine time, excluding the caller's answer wait."""
from contextlib import contextmanager, redirect_stdout
import os
from pathlib import Path
import time

import readers as R
import reading_common as C


class Timing:
    def __init__(self, ws, started=None):
        self.ws = ws
        self.started = time.perf_counter() if started is None else started
        self.seconds = dict(questions=0., merge=0., landing=0.)
        self.stack = []

    @contextmanager
    def measure(self, phase):
        started = time.perf_counter()
        frame = [phase, 0.]
        self.stack.append(frame)
        try:
            yield
        finally:
            elapsed = time.perf_counter() - started
            self.stack.pop()
            self.seconds[phase] += elapsed - frame[1]
            if self.stack:
                self.stack[-1][1] += elapsed

    def save(self):
        seconds = time.perf_counter()-self.started
        row = dict(started=time.time()-seconds, seconds=seconds, **self.seconds)
        with (self.ws/'read/timings.jsonl').open('a', encoding='utf8') as stream:
            import json
            stream.write(json.dumps(row)+'\n')


def land(ws, state):
    import go
    started = time.time()
    R.write(ws/'read/state.json', state)
    previous = Path.cwd()
    try:
        os.chdir(ws)
        with (ws/'read/landing.log').open('a', encoding='utf8') as log, redirect_stdout(log):
            code = go.run(ws/'building.json')
    finally:
        os.chdir(previous)
    state.setdefault('landings', []).append(dict(started=started, seconds=time.time()-started, code=code))
    # Repairs also change tables: repeat the printed-height and drawing coverage
    # check after every landing, retaining reader uncertainties.
    resolved_path = ws/'read/resolved.json'
    if resolved_path.exists() and (ws/'building.json').exists():
        import level_evidence as L
        resolved = R.read(resolved_path)
        data = R.read(ws/'building.json')
        issues = L.audit(data.get('levels', []), resolved.get('facts', {}),
                         C.scope_map(R.read(ws/'pack/pack.json'), resolved), data.get('plans', {}),R.read(ws/'pack/pack.json'))
        path = ws/'uncertainties.json'
        notes = R.read(path) if path.exists() else []
        for issue in issues:
            if issue not in notes:
                notes.append(issue)
        R.write(path, notes)
    R.write(ws/'read/state.json', state)


def provisional(ws, state):
    """Keep an editable evidence-based draft even with no usable reading."""
    if (ws/'building.json').exists():
        return
    try:
        levels = C.raw_levels(ws)
    except (ValueError, OSError):
        levels = []
    plans = {}
    for row in levels:
        key = row.setdefault('plan', 'unresolved')
        plans.setdefault(key, dict(rooms={'主要空间':['unknown.general','rest']}))
    R.write(ws/'building.json', dict(levels=levels, plans=plans))
    R.write(ws/'uncertainties.json', [])


def finish(ws, state):
    audit = R.read(ws/'audit/result.json')
    import reading_policy
    audit = reading_policy.classify(ws, audit, state, final=True)
    R.write(ws/'audit/result.json', audit)
    reading_policy.package_notes(ws, audit)
    images = []
    if audit['errors'] and (ws/'read/resolved.json').exists():
        import reading_repairs
        manifest = reading_repairs.repair_requests(ws, state, 'closeout', closeout=True)
        images = [dict(message=j['issue'], images=j['images']) for j in manifest['jobs']]
        if len(images)>6:
            grouped=[]
            for n in range(6):
                rows=images[n::6]
                path=R.montage([ws/r['images'][0] for r in rows], ws/f'read/assets/closeout-group-{n}.jpg', 2400)
                grouped.append(dict(message='\n'.join(r['message'] for r in rows), images=[path.relative_to(ws).as_posix()]))
            images=grouped
    import reading_photos
    import reading_units
    return reading_units.finish_review(ws, reading_photos.finish_review(ws, dict(done=True, passed=bool(audit['ok']), errors=audit['errors'],
                review=audit.get('review', []), issues=audit.get('reading_issues', []), repair_images=images)))
