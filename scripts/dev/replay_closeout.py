"""Replay frozen reading answers, stopping and listing any genuinely new questions.

All sources and output directories are explicit. No model or connection is used.
"""
import argparse
from copy import deepcopy
import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT/'src/agent/decl/engine'
for variable in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS','NUMEXPR_NUM_THREADS'):
    os.environ[variable]='1'


def read(path):return json.loads(path.read_text('utf-8-sig'))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf8', newline='\n')


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def signature(root, job):
    return (job['kind'], job.get('variant'), job['text'],
            tuple(sha(root/p) for p in job['images']))


def manifests(root):
    for path in sorted((root/'read').glob('*.json')):
        value = read(path)
        if isinstance(value, dict):
            for job in value.get('jobs', []):yield path.stem, job


def replay(source, run):
    from scripts.tool_scripts.scaffold_mcp import engine
    if not run.exists():
        shutil.copytree(source/'pack', run/'pack')
        if (source/'originals').exists():shutil.copytree(source/'originals', run/'originals')
        pk = read(run/'pack/pack.json')
        old = str(source.resolve())
        def rebase(value):
            if isinstance(value, str) and value.startswith(old):return str(run.resolve())+value[len(old):]
            if isinstance(value, list):return [rebase(v) for v in value]
            if isinstance(value, dict):return {k:rebase(v) for k,v in value.items()}
            return value
        write(run/'pack/pack.json', rebase(pk))
        write(run/'read/profile.json', read(source/'read/state.json')['profile'])
    archive = {}
    for stage, job in manifests(source):
        answer = source/'read/answers'/(job['id']+'.json')
        if answer.exists():archive.setdefault((stage,signature(source, job)), []).append(answer)
    missing = []
    calls = []
    for _ in range(30):
        result = engine(run, 'next', str(run.resolve()))
        with (run/'replay.log').open('a', encoding='utf8') as stream:stream.write(result.stdout+'\n'+result.stderr+'\n')
        if result.returncode:raise RuntimeError(result.stderr)
        reply = json.loads(result.stdout.splitlines()[-1])
        calls.append(reply)
        if reply['done']:break
        current = {j['id']:(stage,j) for stage,j in manifests(run)}
        for question in reply['questions']:
            stage,job = current[question['id']]
            matches = archive.get((stage,signature(run, job)), [])
            if len(matches) == 1:
                write(run/'read/answers'/(question['id']+'.json'), read(matches[0]))
            else:missing.append(dict(question, kind=job['kind'], target=job['target'], variant=job['variant']))
        if missing:break
    result = dict(source=str(source), done=reply['done'], result=reply,
                  building_equal=(run/'building.json').exists() and (run/'building.json').read_bytes()==(source/'building.json').read_bytes(),
                  missing=missing, calls=len(calls))
    if missing:write(run/'待答题.json', dict(questions=missing))
    write(run/'replay-result.json', result)
    return result


def partition_comparison(source, baseline):
    sys.path.insert(0, str(ENGINE))
    import reading_votes as new
    def module(name, file):
        spec = importlib.util.spec_from_file_location(name, file)
        value = importlib.util.module_from_spec(spec);spec.loader.exec_module(value)
        return value
    old_merge = module('baseline_merge', baseline/'merge.py')
    old = module('baseline_votes', baseline/'reading_votes.py')
    old.M, old.plan_answer = old_merge, old_merge.plan_answer
    rows = []
    for case in sorted(source.glob('KB-*')):
        if not (case/'pack/pack.json').exists():continue
        pack = read(case/'pack/pack.json')
        for stage, job in manifests(case):
            if job['kind'] != 'plan':continue
            path = case/'read/answers'/(job['id']+'.json')
            if not path.exists():continue
            import readers
            raw = read(path)
            counts, reasons, accepted = [], [], []
            for reader in (old, new):
                try:
                    row = dict(job=job, value=readers.parse(raw['text']), error=raw.get('error'))
                    reader.validate(row, pack, last='schema' in stage)
                    plan = row['value']['plan']
                    counts.append(dict(rooms=len(plan.get('rooms', {})), use=len(plan.get('use', {})),
                                       major=int(bool(row['value'].get('major_use'))), draft=int(bool(plan.get('draft')))))
                    reasons.append(row['value'].get('uncertain', []))
                    accepted.append(True)
                except (ValueError, TypeError, KeyError, AttributeError, IndexError) as e:
                    counts.append(dict(rooms=0,use=0,major=0,draft=0));reasons.append([str(e)])
                    accepted.append(False)
            rows.append(dict(case=case.name, stage=stage, id=job['id'], target=job['target'], before=counts[0], after=counts[1], reasons=reasons,
                             accepted_before=accepted[0],accepted_after=accepted[1]))
    return rows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--extra-source', type=Path, action='append', default=[], help='Additional frozen case for closeout acceptance')
    args=parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    comparison=partition_comparison(args.archive/'go1/glm-5.3-flash-low', args.baseline)
    write(args.output/'partitions.json', comparison)
    lines=['|楼栋 / 图号 / 答卷|改前 rooms / use|改后 rooms / use|主要用途 / draft（前→后）|', '|---|---:|---:|---|']
    for r in comparison:
        a,b=r['before'],r['after']
        lines.append(f"|{r['case']} / {r['target']} / {r['stage']}|{a['rooms']} / {a['use']}|{b['rooms']} / {b['use']}|{a['major']}/{a['draft']} → {b['major']}/{b['draft']}|")
    (args.output/'分区对照.md').write_text('\n'.join(lines)+'\n', encoding='utf8', newline='\n')
    results=[]
    for group in ('v11/gpt-6.1-sol-medium','v10/qwen3.8-27b-medium','go1/glm-5.3-flash-low'):
        for source in sorted((args.archive/group).glob('KB-*')):
            if not (source/'read/result.json').exists():continue
            result=replay(source.resolve(), (args.output/group/source.name).resolve())
            result['case']=group+'/'+source.name
            result['was_passed']=read(source/'read/result.json')['passed']
            results.append(result)
            write(args.output/'results.json', results)
            print(result['case'], 'done='+str(result['done']), 'equal='+str(result['building_equal']), 'missing='+str(len(result['missing'])), flush=True)
    for extra in args.extra_source:
        source=(args.archive/extra).resolve()
        name=source.relative_to(args.archive.resolve()).as_posix()
        result=replay(source,(args.output/name).resolve())
        result.update(case=name,was_passed=read(source/'read/result.json')['passed'])
        results.append(result);write(args.output/'results.json',results)
        print(name,'done='+str(result['done']),'equal='+str(result['building_equal']),'missing='+str(len(result['missing'])),flush=True)


if __name__ == '__main__':main()
