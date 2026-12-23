"""Offline acceptance of next using an external frozen workspace and answer archive.

No case data or model transport is bundled here. Run from the repository root.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def package_comparison(source, run):
    """Account for every byte: IDs, derived viewer ID, and publication clock."""
    old, new = read(source/'out/building.json'), read(run/'out/building.json')
    replacements = {old[k]:new[k] for k in ('model','package')}
    old_manifest, new_manifest = read(source/'out/datapackage.json'), read(run/'out/datapackage.json')
    clock_difference = old_manifest['created'] != new_manifest['created']
    old_html = (source/'out/Sim-BIM.html').read_text('utf8')
    new_html = (run/'out/Sim-BIM.html').read_text('utf8')
    marker = 'window.GEO = '
    def geometry(html):
        return json.JSONDecoder().raw_decode(html[html.index(marker)+len(marker):])[0]
    replacements[geometry(old_html)['draft_model_id']] = geometry(new_html)['draft_model_id']
    differences = []
    for old_path in (source/'out').rglob('*'):
        if not old_path.is_file():
            continue
        name = old_path.relative_to(source/'out').as_posix()
        new_path = run/'out'/name
        if not new_path.exists():
            differences.append(name+': missing')
            continue
        data = old_path.read_bytes()
        for before, after in replacements.items():
            data = data.replace(before.encode(),after.encode())
        if name == 'datapackage.json':
            data = data.replace(old_manifest['created'].encode(),new_manifest['created'].encode())
        if data != new_path.read_bytes():
            differences.append(name)
    old_files = {p.relative_to(source/'out').as_posix() for p in (source/'out').rglob('*') if p.is_file()}
    new_files = {p.relative_to(run/'out').as_posix() for p in (run/'out').rglob('*') if p.is_file()}
    differences += sorted(new_files-old_files)
    return dict(content_equal=not differences, differences=differences,
                publication_clock_changed=clock_difference,
                previews={name:sha(source/name)==sha(run/name) for name in ('plan.png','facades.jpg','core.png')})


class Archive:
    """Find the original vote by exact prompt, ordered image bytes and variant."""
    def __init__(self, source, archive_root):
        self.rows = defaultdict(list)
        self.used = set()
        for path in (source/'read').glob('*.json'):
            manifest = read(path)
            if not isinstance(manifest, dict):
                continue
            for job in manifest.get('jobs', []):
                key = (job['text'], tuple(sha(archive_root/p) for p in job['images']))
                self.rows[key].append(dict(job, replay_stage=path.stem))
        self.root = archive_root

    def answer(self, run, question, variant, stage):
        key = (question['text'], tuple(sha(run/p) for p in question['images']))
        candidates = [j for j in self.rows.get(key, []) if j['variant'] == variant
                      and j['replay_stage'] == stage and j['request'] not in self.used]
        if len(candidates) != 1:
            raise ValueError(f'Question does not match exactly: {question.get("id")} variant={variant} candidates={len(candidates)}')
        job = candidates[0]
        self.used.add(job['request'])
        return read(self.root/job['request'].replace('.req.json', '.ans.json'))


def prepare(source, run):
    shutil.copytree(source/'pack', run/'pack')
    # Freeze actual original files too, then rebase the admission paths. Never
    # let landing depend on an old checkout or a sibling workspace being present.
    pk = read(run/'pack/pack.json')
    paths = {str(source.resolve()): str(run.resolve()), pk['input_dir']: str(run/'pack/raw')}
    originals = run/'originals'
    for i, doc in enumerate(pk.get('inputs', [])):
        path = Path(doc['path'])
        if path.is_file():
            target = originals/str(i)/path.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            paths[str(path)] = str(target)

    def rebase(value):
        if isinstance(value, str):
            return paths.get(value, value)
        if isinstance(value, list):
            return [rebase(v) for v in value]
        if isinstance(value, dict):
            return {k: rebase(v) for k, v in value.items()}
        return value
    write(run/'pack/pack.json', rebase(pk))
    write(run/'read/profile.json', read(source/'read/state.json')['profile'])


def invoke(engine, run, *, frozen=False, source=None):
    args = [sys.executable, '-B', '-X', 'utf8', str(engine), 'next', str(run)]
    if frozen:
        args += ['--model', read(source/'read/state.json')['model'], '--profile', str(run/'read/profile.json')]
    started = time.perf_counter()
    proc = subprocess.run(args, cwd=run, capture_output=True, encoding='utf8',
                          env={**os.environ, 'PYTHONPATH': str(Path.cwd()),
                               **{v:'1' for v in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS','NUMEXPR_NUM_THREADS')}})
    seconds = time.perf_counter()-started
    with (run/'replay.log').open('a', encoding='utf8') as stream:
        stream.write(proc.stdout+'\n'+proc.stderr)
    if proc.returncode:
        raise RuntimeError(proc.stderr)
    return read_reply(proc.stdout), seconds


def read_reply(stdout):
    return json.loads(stdout.splitlines()[-1])


def replay(source, run, archive_root, engine, frozen=False, core_nine=False):
    prepare(source, run)
    if core_nine and not frozen:
        write(run/'read/profile.json', dict(readers=dict(core=dict(repeats=9,quorum=3))))
    archive = Archive(source, archive_root)
    calls = []
    while True:
        reply, seconds = invoke(engine, run, frozen=frozen, source=source)
        calls.append(dict(seconds=seconds, done=reply.get('done', reply.get('status') == 'complete')))
        write(run/'replay-calls.json', calls)
        if reply.get('done') or reply.get('status') == 'complete':
            break
        if reply.get('status') == 'blocked':
            raise ValueError(reply)
        jobs = {j.get('id', j.get('request')): dict(j, replay_stage=path.stem) for path in (run/'read').glob('*.json')
                if isinstance((m := read(path)), dict) for j in m.get('jobs', [])}
        for question in reply['questions']:
            if frozen:
                job = jobs[question]
                q = dict(text=job['text'], images=[str(engine.parent/p) for p in job['images']])
                raw = archive.answer(run, q, job['variant'], job['replay_stage'])
                write(engine.parent/question.replace('.req.json', '.ans.json'), raw)
            else:
                job = jobs[question['id']]
                raw = archive.answer(run, question, job['variant'], job['replay_stage'])
                write(run/'read/answers'/(question['id']+'.json'), {k:raw.get(k) for k in ('text','usage','seconds','error')})
        if len(calls) > 30:
            raise RuntimeError('Replay did not converge')
    result = dict(case=source.name, calls=len(calls), questions=len(archive.used),
                  building_equal=(run/'building.json').read_bytes() == (source/'building.json').read_bytes(),
                  call_seconds=sum(c['seconds'] for c in calls), result=reply)
    if (run/'out/building.json').exists():
        result['package'] = package_comparison(source, run)
    write(run/'replay-result.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--archive-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--engine', type=Path, default=Path('src/agent/decl/go.py'))
    parser.add_argument('--frozen', action='store_true')
    parser.add_argument('--core-nine', action='store_true', help='Override only core repeats=9 and quorum=3')
    args = parser.parse_args()
    result = replay(args.source.resolve(), args.output.resolve(), args.archive_root.resolve(), args.engine.resolve(), args.frozen, args.core_nine)
    print(json.dumps({k:v for k,v in result.items() if k!='result'}, ensure_ascii=False))


if __name__ == '__main__':
    main()
