"""Offline unit-count acceptance; no model client or connection access.

Example (from repo): python -B -X utf8 -m scripts.dev.replay_unit_counts
  --source <KB folder> --output <new folder> [--engine <engine folder>]
  [--authored <JSON mapping floor id to answer>]

Old answers require exact text, ordered image bytes and variant. Authored unit
answers are explicitly marked; new unrecognised questions remain pending.
"""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import shutil
import sys


def read(path):return json.loads(path.read_bytes())


def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8',newline='\n')


def key(ws,job):
    return job['text'],tuple(hashlib.sha256((ws/p).read_bytes()).hexdigest() for p in job['images']),job.get('variant',0)


def replay(source,output,engine,authored=None):
    source=source.resolve();output=output.resolve()
    if output==source or output.is_relative_to(source):raise ValueError('Output must be separate from read-only source')
    output.mkdir(parents=True,exist_ok=True)
    if not (output/'pack').exists():
        shutil.copytree(source/'pack',output/'pack')
        write(output/'read/profile.json',read(source/'read/state.json')['profile'])
    archive=defaultdict(list)
    for path in (source/'read').glob('*.json'):
        manifest=read(path)
        if not isinstance(manifest,dict):continue
        for job in manifest.get('jobs',[]):
            answer=source/'read/answers'/(job['id']+'.json')
            if answer.exists():archive[key(source,job)].append(read(answer))
    sys.path.insert(0,str(engine.resolve()))
    from twobeat import next_step
    matches=[];hand=[];pending=[]
    for _ in range(35):
        reply=next_step(output)
        if reply['done']:break
        jobs={j['id']:j for path in (output/'read').glob('*.json')
              if isinstance((m:=read(path)),dict) for j in m.get('jobs',[])}
        pending=[]
        for question in reply['questions']:
            job=jobs[question['id']];identity=key(output,job)
            if archive.get(identity):
                raw=archive[identity][0];matches.append(job['id'])
            elif job['kind']=='unit_count' and authored and job['target'] in authored:
                value=authored[job['target']]
                raw=dict(text=json.dumps(value,ensure_ascii=False),seconds=0,usage={},error=None,
                         author='Codex逐图手写答卷，非模型实跑')
                hand.append(job['id'])
            else:
                pending.append(job);continue
            write(output/'read/answers'/(job['id']+'.json'),raw)
        if pending:
            write(output/'pending.json',dict(jobs=pending));break
    else:raise RuntimeError('Replay failed to converge')
    report=dict(case=source.name,exact_archived_questions=len(matches),authored_questions=hand,
                pending=[dict(id=j['id'],kind=j['kind'],target=j['target']) for j in pending],result=reply,
                declaration_byte_equal=(output/'building.json').exists() and (output/'building.json').read_bytes()==(source/'building.json').read_bytes())
    write(output/'replay-result.json',report)
    return report


def isolated(source,output,engine,authored=None):
    """Freeze unrelated accepted work when its new questions have no archive.

    This is explicitly a feature replay, not an exact whole-pipeline replay.
    It uses production generation, immutable images, collect_valid, scoped
    repair application, compiler landing and final reconciliation.
    """
    source=source.resolve();output=output.resolve()
    if output==source or output.is_relative_to(source):raise ValueError('Separate output required')
    if not (output/'building.json').exists():
        for folder in ('pack','read','out','audit'):
            if (source/folder).exists():shutil.copytree(source/folder,output/folder,dirs_exist_ok=True)
        for name in ('building.json','uncertainties.json'):
            if (source/name).exists():shutil.copyfile(source/name,output/name)
    sys.path.insert(0,str(engine.resolve()))
    import readers as R
    import reading_units as U
    import reading_repairs as P
    import reading_votes as V
    from reading_landing import land,finish
    state=read(output/'read/state.json')
    # Remove a terminal cache only in this isolated copy. Production next never
    # reopens a completed run or adds a repair round to it.
    record=output/'read/unit-replay.json'
    if record.exists():return read(record)
    data=read(output/'building.json');changes=U.bind_captions(data,read(output/'pack/pack.json'),read(output/'read/resolved.json'))
    if changes:
        write(output/'building.json',data);land(output,state)
    manifest=output/'read/repair-unit-replay.json'
    if not manifest.exists():write(manifest,dict(jobs=U.questions(output,state,1)))
    m=read(manifest);hand=[]
    for job in m['jobs']:
        if authored and job['target'] in authored:
            value=authored[job['target']]
            write(output/'read/answers'/(job['id']+'.json'),dict(text=json.dumps(value,ensure_ascii=False),
                  seconds=0,usage={},error=None,author='Codex逐图手写答卷，非模型实跑'))
            hand.append(job['id'])
    rows,pending=V.collect_valid(output,state,'repair-unit-replay')
    if pending:
        all_jobs={j['id']:j for p in (output/'read').glob('repair-unit-replay*.json') for j in read(p)['jobs']}
        write(output/'pending.json',dict(jobs=[all_jobs[n] for n in pending]))
        report=dict(case=source.name,mode='isolated_feature_replay',pending=pending,questions=len(m['jobs']))
    else:
        if rows:
            # apply_repairs is the same consumer used by production next.
            shutil.copyfile(manifest,output/'read/repair1.json')
            before=(output/'building.json').read_bytes()
            P.apply_repairs(output,1,rows=rows)
            if (output/'building.json').read_bytes()!=before:land(output,state)
        reply=finish(output,state)
        report=dict(case=source.name,mode='isolated_feature_replay',pending=[],questions=len(m['jobs']),
                    authored_questions=hand,result=reply,caption_changes=changes,
                    declaration_byte_equal=(output/'building.json').read_bytes()==(source/'building.json').read_bytes(),
                    package_byte_equal=(output/'out/building.json').read_bytes()==(source/'out/building.json').read_bytes())
        write(record,report)
    write(output/'unit-replay-result.json',report)
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--engine',type=Path,default=Path(__file__).resolve().parents[2]/'src/agent/decl/engine')
    parser.add_argument('--authored',type=Path)
    parser.add_argument('--isolated',action='store_true',help='Freeze unrelated archived work; explicitly labelled feature replay')
    args=parser.parse_args()
    run=isolated if args.isolated else replay
    result=run(args.source,args.output,args.engine,read(args.authored) if args.authored else None)
    print(json.dumps({k:v for k,v in result.items() if k!='result'},ensure_ascii=False))


if __name__=='__main__':main()
