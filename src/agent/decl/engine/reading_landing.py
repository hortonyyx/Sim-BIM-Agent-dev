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
    previous = Path.cwd()
    try:
        os.chdir(ws)
        with (ws/'read/landing.log').open('a', encoding='utf8') as log, redirect_stdout(log):
            code = go.run(ws/'building.json')
    finally:
        os.chdir(previous)
    state.setdefault('landings', []).append(dict(started=started, seconds=time.time()-started, code=code))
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
    errors = list(dict.fromkeys([*audit.get('errors', []), *state.get('unresolved', [])]))
    return dict(done=True, passed=bool(audit.get('ok') and audit.get('published') and not errors),
                errors=errors, review=audit.get('review', []))
