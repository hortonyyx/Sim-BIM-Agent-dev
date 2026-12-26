"""Offline durable-answer replay, with optional explicitly authored photo answers.

Old questions must match text, ordered image bytes and repeat exactly. Missing new
questions are saved as pending; this utility has no model transport or credentials.
"""
import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8', newline='\n')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def key(ws, job):
    return job['text'], tuple(sha(ws/p) for p in job['images']), job.get('variant', 0)


def equivalent_context(text):
    """Only for photo-case supplements: removing an empty photo fact adds no information.

    The appended solid-wall instruction on photo-case ground questions is new;
    its archived answer is a frozen baseline, explicitly counted as such.
    """
    text = text.removesuffix('\n明确实墙写solid并标米段及依据；看不清写unclear。')
    lines = text.splitlines()
    for i,line in enumerate(lines):
        try:value = json.loads(line)
        except ValueError:continue
        if not isinstance(value,dict) or not isinstance(value.get('facts'),dict) or not all(
                isinstance(v,dict) for v in value['facts'].values()):continue
        value['facts'] = {k:v for k,v in value['facts'].items() if any(v.get(f) for f in (
            'scope','scope_ids','sequence','building_use','facts','uncertain'))}
        lines[i] = json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    return '\n'.join(lines)


def replay(source, output, engine, authored=None, photo_run=None):
    source, output = source.resolve(), output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if not (output/'pack').exists():
        shutil.copytree(source/'pack', output/'pack')
        shutil.copytree(source/'read/assets', output/'read/assets', dirs_exist_ok=True)
        write(output/'read/profile.json', read(source/'read/state.json')['profile'])
    archive = defaultdict(list)
    equivalent = defaultdict(list)
    recorded = {}
    if photo_run:
        photo_run = photo_run.resolve()
        for job in read(photo_run/'read/photo-questions.json')['jobs']:
            path = photo_run/'read/answers'/(job['id']+'.json')
            if path.is_file():recorded[key(photo_run,job)] = read(path)
    for path in (source/'read').glob('*.json'):
        manifest = read(path)
        if not isinstance(manifest, dict):continue
        for job in manifest.get('jobs', []):
            answer = source/'read/answers'/(job['id']+'.json')
            if answer.is_file():
                identity = key(source, job)
                archive[identity].append(read(answer))
                equivalent[(equivalent_context(identity[0]),*identity[1:])].append(read(answer))
    sys.path.insert(0, str(engine.resolve()))
    from twobeat import next_step
    try:
        import reading_photos
    except ModuleNotFoundError as exc:
        if exc.name != 'reading_photos':raise
        has_photos = False  # An external pre-change engine can be replayed too.
    else:
        has_photos = bool(reading_photos.sources(output,read(output/'pack/pack.json')))
    matched, pending, authored_used, context_reused, recorded_used = [], [], [], [], []
    for _ in range(30):
        reply = next_step(output)
        if reply['done']:break
        jobs = {j['id']:j for p in (output/'read').glob('*.json') if isinstance((m := read(p)), dict)
                for j in m.get('jobs', [])}
        pending = []
        for question in reply['questions']:
            job = jobs[question['id']]
            candidates = archive.get(key(output, job), [])
            if candidates:
                raw = candidates[0]
                matched.append(job['id'])
            elif key(output,job) in recorded:
                raw = recorded[key(output,job)]
                recorded_used.append(job['id'])
            elif has_photos and job['kind'] not in ('photo','main_entry') and (candidates := equivalent.get(
                    (equivalent_context(job['text']),*key(output, job)[1:]), [])):
                raw = candidates[0]
                context_reused.append(job['id'])
            elif authored and job['kind'] in ('photo', 'main_entry') and (
                    value := authored.get(job.get('photo_label', job['kind']))):
                raw = dict(text=json.dumps(value, ensure_ascii=False), seconds=0, usage={}, error=None,
                           author='Codex手写答卷，非模型实跑')
                authored_used.append(job['id'])
            else:
                pending.append(job)
                continue
            write(output/'read/answers'/(job['id']+'.json'), raw)
        if pending:
            write(output/'pending.json', dict(jobs=pending))
            break
    else:raise RuntimeError('Replay failed to converge')
    equal = ((output/'building.json').is_file() and
             (output/'building.json').read_bytes() == (source/'building.json').read_bytes())
    report = dict(case=source.name, archived_questions=len(matched), authored_questions=authored_used,
                  recorded_photo_questions=recorded_used,
                  photo_case_frozen_baseline_questions=context_reused,
                  pending=[dict(id=j['id'],kind=j['kind']) for j in pending], result=reply,
                  declaration_byte_equal=equal)
    if not pending and (output/'out/building.json').exists():
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from replay_reading import package_comparison
        report['package'] = package_comparison(source, output)
    write(output/'replay-result.json', report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--engine', type=Path, default=Path(__file__).resolve().parents[2]/'src/agent/decl/engine')
    parser.add_argument('--authored', type=Path)
    parser.add_argument('--photo-run', type=Path, help='Recorded real photo answers; exact text, image bytes and repeat required')
    args = parser.parse_args()
    for name in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS','NUMEXPR_NUM_THREADS'):
        os.environ[name] = '1'
    result = replay(args.source, args.output, args.engine, read(args.authored) if args.authored else None,args.photo_run)
    print(json.dumps({k:v for k,v in result.items() if k not in ('result', 'package')}, ensure_ascii=False))


if __name__ == '__main__':main()
