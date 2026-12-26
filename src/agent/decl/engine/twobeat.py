"""Durable two-beat reader. Transport belongs to the product question runner."""
from contextlib import redirect_stdout
from copy import deepcopy
import json
from pathlib import Path
import time
import traceback

import portalocker

import readers as R
import reading_common as C
import reading_questions as Q
import reading_votes as V
import reading_assembly as A
import reading_repairs as P
import reading_photos as Photos
import reading_units as Units
from reading_landing import Timing, land, provisional, finish


def overlay(default, supplied):
    result = deepcopy(default)
    for key, value in supplied.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = overlay(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


BROKEN = (ValueError, TypeError, KeyError, AttributeError, IndexError)


def configuration(ws):
    value = R.read(R.ENGINE/'reader_profile.json')
    path = ws/'read/profile.json'
    if path.exists():
        supplied = R.read(path)
        if not isinstance(supplied, dict):
            raise ValueError('读图配置须为对象')
        value = overlay(value, supplied)
    for kind, row in value['readers'].items():
        count = row.get('repeats', 1)
        if type(count) is not int or count < 1:
            raise ValueError('读图次数须为正整数：'+kind)
        if 'quorum' in row and (type(row['quorum']) is not int or not 1 <= row['quorum'] <= count):
            raise ValueError('票数须介于 1 和读图次数之间：'+kind)
    if type(value['repair']['rounds']) is not int or value['repair']['rounds'] < 0:
        raise ValueError('修补轮数须为非负整数')
    return value


def waiting(ws, name, pending=None):
    manifests = [R.read(ws/'read'/f'{name}.json')]
    schema = ws/'read'/f'{name}-schema.json'
    if schema.exists():
        manifests.append(R.read(schema))
    entries = ws/'read'/f'{name}-entries.json'
    if entries.exists():manifests.append(R.read(entries))
    wanted = set(pending) if pending is not None else None
    questions = [{k: job[k] for k in ('id', 'text', 'images', 'max_tokens')}
                 for manifest in manifests for job in manifest['jobs']
                 if wanted is None or job['id'] in wanted]
    return dict(done=False, beat=1 if name == 'beat1' else 2, questions=questions)


def land_without_breakers(ws, state, rows, timing):
    """An answer that breaks the merge is left out with its kind alone; the building never goes with it."""
    start, first = deepcopy(state), None
    present = {r['job']['kind'] for r in rows}
    for left_out in (None, 'facts', 'upper', 'ground', 'align_choice', 'missing_use', 'plan', 'level_choice'):
        if left_out and left_out not in present:
            continue
        try:
            with timing.measure('merge'):
                A.assemble(ws, state, [r for r in rows if r['job']['kind'] != left_out])
            with timing.measure('landing'):
                land(ws, state)
        except BROKEN as error:
            first = first or error
            state.clear()
            state.update(deepcopy(start))
            continue
        if left_out:
            state['left_out'] = f'{left_out}：{type(first).__name__} {first}'
        return
    raise first


def advance(ws, state, timing):
    def checkpoint():
        R.write(ws/'read/state.json', state)

    if state['stage'] == 'complete':
        return R.read(ws/'read/result.json')
    if not (ws/'read/beat1.json').exists():
        with timing.measure('questions'):
            Q.first(ws, state)
            import reading_assets
            reading_assets.warm_upper(ws, state['profile'])
        return waiting(ws, 'beat1')
    if not (ws/'read/beat2.json').exists():
        with timing.measure('merge'):
            rows, pending = V.collect_valid(ws, state, 'beat1', timing)
        if pending:
            checkpoint()
            return waiting(ws, 'beat1', pending)
        with timing.measure('merge'):
            resolved = V.resolve_first(ws, state, rows)
        with timing.measure('questions'):
            Q.second(ws, state, resolved)
        state['stage'] = 'beat2'
        checkpoint()
        return waiting(ws, 'beat2')
    if state['stage']=='beat1':
        state['stage']='beat2'
        checkpoint()
    if state['stage'] in ('beat1', 'beat2'):
        with timing.measure('merge'):
            rows, pending = V.collect_valid(ws, state, 'beat2', timing)
        if pending:
            checkpoint()
            return waiting(ws, 'beat2', pending)
        with timing.measure('questions'):
            undecided = V.more_tables(ws, state, rows)
        if undecided:
            with timing.measure('merge'):
                tables, pending = V.collect_valid(ws, state, 'tables', timing)
            if pending:
                checkpoint()
                return waiting(ws, 'tables', pending)
            rows += tables
        with timing.measure('questions'):
            coverage = A.coverage_request(ws, state, rows)
        if coverage is not None:
            with timing.measure('merge'):
                bindings, pending = V.collect_valid(ws, state, 'binding', timing)
            if pending:
                checkpoint()
                return waiting(ws, 'binding', pending)
            rows += bindings
        # Landing is repeatable after a process stop; no answers are re-issued.
        land_without_breakers(ws, state, rows, timing)
        state.update(stage='repair', repair_round=0)
        checkpoint()
    for number in range(state.get('repair_round', 0)+1, state['profile']['repair']['rounds']+1):
        audit = R.read(ws/'audit/result.json')
        published = R.read(ws/'out/building.json') if (ws/'out/building.json').exists() else {}
        if not audit.get('errors') and not any(s.get('function') == 'unknown.general' for s in published.get('spaces', [])) and not Photos.entry_pending(ws) and not Units.pending(ws):
            break
        if not (ws/'read/final-skeleton.json').exists():
            data = R.read(ws/'building.json')
            R.write(ws/'read/final-skeleton.json', dict(levels=data['levels'], plans={}, scope={}))
        with timing.measure('questions'):
            manifest = P.repair_requests(ws, state, number)
        if not manifest['jobs']:
            break
        with timing.measure('merge'):
            repairs, pending = V.collect_valid(ws, state, f'repair{number}', timing)
        if pending:
            checkpoint()
            return waiting(ws, f'repair{number}', pending)
        landed = R.read(ws/'building.json')
        try:
            with timing.measure('merge'):
                P.apply_repairs(ws, number, rows=repairs)
            with timing.measure('landing'):
                land(ws, state)
        except BROKEN as error:
            # Follow-up answers that cannot be applied never cost what has already landed.
            state['repair_dropped'] = f'第 {number} 轮补问没有用上：{type(error).__name__} {error}'
            R.write(ws/'building.json', landed)
            with timing.measure('landing'):
                land(ws, state)
            state['repair_round'] = number
            checkpoint()
            break
        state['repair_round'] = number
        checkpoint()
    import reading_policy
    if reading_policy.fill_unknown(ws):
        with timing.measure('landing'):
            land(ws, state)
    reply = finish(ws, state)
    R.write(ws/'read/result.json', reply)
    state.update(stage='complete', completed=time.time())
    checkpoint()
    return reply


def next_step(workspace, started=None):
    ws = R.local(workspace)
    if ws.is_relative_to(R.ENGINE.parent):
        raise ValueError('工作区须在引擎目录之外')
    (ws/'read').mkdir(parents=True, exist_ok=True)
    (ws/'read/answers').mkdir(exist_ok=True)
    with portalocker.Lock(ws/'read/.next', timeout=None):
        timing = Timing(ws, started)
        path = ws/'read/state.json'
        state = R.read(path) if path.exists() else dict(version=3, created=time.time(), stage='beat1', profile=configuration(ws))
        R.write(path, state)
        try:
            with (ws/'read/next.log').open('a', encoding='utf8') as log, redirect_stdout(log):
                try:
                    return advance(ws, state, timing)
                except BROKEN as exc:
                    (ws/'read/exception.txt').write_text(traceback.format_exc(), encoding='utf8')
                    C.unresolved(state, '读图证据未能合稿：'+str(exc))
                    provisional(ws, state)
                    with timing.measure('landing'):
                        land(ws, state)
                    reply = finish(ws, state)
                    R.write(ws/'read/result.json', reply)
                    state.update(stage='complete', completed=time.time())
                    R.write(path, state)
                    return reply
        except Exception:
            (ws/'read/exception.txt').write_text(traceback.format_exc(), encoding='utf8')
            raise
        finally:
            timing.save()


def main(args):
    if len(args) != 1:
        raise ValueError('用法：go.py next <run>')
    from go import START
    result = next_step(Path(args[0]), started=START)
    print(C.compact(result))
    return result
