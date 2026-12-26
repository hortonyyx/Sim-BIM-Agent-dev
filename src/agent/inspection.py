"""Durable parallel inspection after successful landing, in the writer's conversation.

Offline: python -m src.agent.inspection --dry RUN
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from src.utils.save_file import save_json as _save


def save(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    _save(path, value)


def load(path, default=None):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text('utf-8-sig'))
    except (OSError, ValueError):
        return default


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def enabled(run):
    return load(Path(run)/'job.json', {}).get('flow_version') == 2


def initial_assets(run, attachments):
    """Mandatory drawing/core/ground first; optional overview sheets share a pixel budget."""
    from scripts.tool_scripts.scaffold_mcp import engine
    from PIL import Image
    run = Path(run)
    pack = load(run/'pack/pack.json', {})
    required = []
    if pack.get('drawings') and not (run/'pack/writer/initial.json').exists():
        result=engine(run,'inspect',str(run/'pack/writer'),'--initial')
        if result.returncode:
            raise RuntimeError('首条消息核心图生成失败：'+result.stderr[-1500:])
    for d in pack.get('drawings', []):
        for name, caption in ((d.get('file'), '原平面 '+d['id']+'，已是原尺寸，不必再看'),):
            if name and (run/'pack'/name).is_file():
                required.append(dict(path='pack/'+name, caption=caption))
        grid=d['id']+'-1.jpg'
        if (run/'pack'/grid).is_file():required.append(dict(path='pack/'+grid,caption=d['id']+' 图纸米格和块号'))
    required.extend(load(run/'pack/writer/initial.json',[]))
    required.extend(dict(path='pack/'+p, caption='首层逐段近景 '+p) for p in pack.get('ground', []))
    # The prepared core focus may have a different filename; retain that attachment.
    required.extend(a for a in attachments if '标题' in a.get('caption',''))
    optional = [a for a in attachments if a not in required and not any(w in a.get('caption','') for w in ('首层放大','米格和块号','小房间','核心'))]
    optional.sort(key=lambda a:0 if '室外正视' in a.get('caption','') else 1 if '斜视' in a.get('caption','') else 2)
    selected, seen, pixels = [], set(), 0
    for row in [*required, *optional]:
        path=(run/row['path']).resolve()
        if not path.is_relative_to(run/'pack') or not path.is_file() or path in seen:
            continue
        seen.add(path)
        with Image.open(path) as im:
            cost=min(1,1500/max(im.size))**2*im.width*im.height
        if row in optional and pixels+cost > 24_000_000:
            continue
        pixels += cost
        selected.append(row)
    # Persist exact catalog IDs, including independent closeups, for reproducible initial context.
    save(run/'pack/writer-assets.json', selected)
    return selected


def generate(run, out, code_only=False):
    # Keep offline generation independent of MCP/provider imports and startup cost.
    root=Path(__file__).resolve().parents[2]
    result=subprocess.run([sys.executable,'-B','-X','utf8','-P','-m','src.agent.decl.review.inspection',str(Path(out).resolve()),*(['--code'] if code_only else [])],
        cwd=run,stdin=subprocess.DEVNULL,capture_output=True,encoding='utf8',errors='replace',
        env={**os.environ,'PYTHONPATH':os.pathsep.join(filter(None,[str(root),os.environ.get('PYTHONPATH')]))})
    if result.returncode:
        raise RuntimeError('生成并查题图失败：'+result.stderr[-2000:])
    return load(Path(out)/'questions.json', [])


def parse_answer(row):
    """Malformed/timeout answers are evidence gaps, never release blockers."""
    try:
        if row.get('error'):
            raise ValueError
        data=json.loads(row['text'])
        if not isinstance(data,dict) or not isinstance(data['问题'],list) or not isinstance(data['看不清'],(list,str)):
            raise ValueError
        for issue in data['问题']:
            if (not isinstance(issue,dict) or not all(isinstance(issue.get(k),str) and issue[k].strip() for k in ('在哪','现在','应该','凭什么'))
                    or issue.get('大小') not in ('大','中','小') or issue.get('把握') not in ('高','中','低')):
                raise ValueError
        if isinstance(data['看不清'],list):data['看不清']='；'.join(map(str,data['看不清']))
        data['看不清']=data['看不清'][:40]
        return data
    except (KeyError, TypeError, ValueError):
        return {'问题':[], '看不清':'答卷无效或请求失败'}


def pending(run):
    root=Path(run)/'inspection'
    if (root/'stop.json').exists():return []
    rev=load(Path(run)/'revision.json',{}).get('rev',0)
    batch=root/'batches'/f'{rev:08d}'
    findings=load(batch/'findings.json',[])
    failed_answers=bool(findings) and all(r.get('看不清') in ('答卷无效或请求失败',['答卷无效或请求失败']) for r in findings)
    if (batch/'generation-error.json').exists() or failed_answers:
        stop_review(run,rev,'已有失败批次，留底交稿');return []
    return [r for r in load(Path(run)/'inspection/issues.json', []) if r['状态']=='待处理' and r.get('送审',True)]


def stop_review(run,rev,reason):
    root=Path(run)/'inspection'
    save(root/'stop.json',dict(rev=rev,reason=reason))
    ledger=load(root/'issues.json',[])
    for row in ledger:
        if row['状态']=='待处理':row.update(状态='留底',送审=False)
    save(root/'issues.json',ledger)


def issue_line(row):
    if row.get('题号')=='code':return row['编号']+' '+'；'.join(k+'：'+row[k] for k in ('在哪','现在','应该','凭什么'))
    limit=row.get('_字数',1000)
    return row['编号']+' '+ '；'.join(k+'：'+' '.join(row[k].split())[:limit] for k in ('在哪','现在','应该'))


def review_budget(ledger):
    import re
    selected=[];used=0;seen={}
    eligible_count=sum(r['状态']=='待处理' and (r['大小']=='大' or r['大小']=='中' and r['把握']=='高') for r in ledger)
    field_limit=max(1,(4600//max(1,eligible_count)-40)//3)
    for row in sorted((r for r in ledger if r['状态']=='待处理'),key=lambda r:(r['大小']!='大',r['把握']!='高')):
        eligible=row['大小']=='大' or (row['大小']=='中' and row['把握']=='高')
        row['_字数']=field_limit
        key=re.sub(r'[\s面层米]','',row['在哪']).replace('首','G').replace('–','-').replace('—','-')
        key=re.sub(r'\d+(?:\.\d+)?',lambda m:f'{float(m[0]):g}',key)
        if key in seen:
            primary=seen[key];primary['图片']=list(dict.fromkeys(primary.get('图片',[])+row.get('图片',[])))
            for field in ('现在','应该'):
                if row[field] not in primary[field]:primary[field]+='；'+row[field]
            row['送审']=False;row['合并到']=primary['编号'];continue
        size=len(issue_line(row))+1
        row['送审']=eligible and (row.get('题号')=='code' or used+size<=4700)
        if row['送审']:selected.append(row);used+=size;seen[key]=row
    return sorted(selected,key=lambda r:re.sub(r'\d+',lambda m:m[0].zfill(8),r['在哪']))


def related(a,b):
    if a.get('global_scope') or b.get('global_scope'):
        return bool(a.get('global_scope') and b.get('global_scope') and a.get('kind')==b.get('kind'))
    if a.get('side') or b.get('side'):
        if a.get('side') != b.get('side'):
            return False
        x,y,X,Y=a.get('area',[-1e9]*2+[1e9]*2)
        u,v,U,V=b.get('area',[-1e9]*2+[1e9]*2)
        return min(X,U)>max(x,u) and min(Y,V)>max(y,v)
    return bool(set(a.get('levels',[])) & set(b.get('levels',[]))) or bool(a.get('roof') and b.get('roof'))


def record_decisions(run, items):
    """A small JSON receipt in assistant text avoids adding a tool or changing old schemas."""
    texts=[]
    for item in items:
        if item.get('role') != 'assistant':
            continue
        content=item.get('content') or []
        texts.extend([content] if isinstance(content,str) else [b.get('text','') for b in content if isinstance(b,dict)])
    ledger=load(Path(run)/'inspection/issues.json', [])
    by_id={i['编号']:i for i in ledger}
    changed=False
    decoder=json.JSONDecoder()
    for text in texts:
        for index,char in enumerate(text):
            if char != '{':
                continue
            try:
                obj,_=decoder.raw_decode(text[index:])
            except ValueError:
                continue
            if not isinstance(obj,dict) or not isinstance(obj.get('处置'),list):
                continue
            for decision in obj['处置']:
                if not isinstance(decision,dict):
                    continue
                row=by_id.get(decision.get('编号'))
                why=decision.get('说明')
                if not row or row['状态'] != '待处理' or not isinstance(why,str) or not why.strip():
                    continue
                if decision.get('决定') not in ('驳回','已改'):
                    continue
                row['处置']=dict(decision, time=time.time())
                if decision['决定']=='驳回':
                    row['状态']='驳回'
                    for alias in ledger:
                        if alias.get('合并到')==row['编号']:
                            alias['状态']='驳回';alias['处置']=row['处置']
                elif decision['决定']=='已改':
                    latest=load(Path(run)/'inspection/baseline.json',{})
                    batch=Path(run)/'inspection/batches'/f"{latest.get('rev',0):08d}"
                    manifest=load(batch/'manifest.json',{})
                    result=load(batch/'result.json',{})
                    if (latest.get('rev',0)>row.get('seen_rev',latest.get('rev',0)) and row['题号'] in manifest.get('changed_ids',[])
                            and any(u['题号']==row['题号'] for u in result.get('unclear',[]))):
                        row['状态']='改后看不清'
                changed=True
    if changed:
        save(Path(run)/'inspection/issues.json',ledger)


def metrics(run):
    batches=[]; rounds=[]
    for path in sorted((Path(run)/'inspection/batches').glob('*/result.json')):
        batch=load(path,{})
        batches.append({k:batch.get(k) for k in ('rev','questions','requests','seconds','input_tokens','output_tokens','cached_tokens','missing_usage','missing_cache','generation_seconds')})
    for path in sorted((Path(run)/'inspection/batches').glob('*/calls/*.json')):
        row=load(path,{})
        if row:
            rounds.append(dict(row,source='inspection'))
    return batches,rounds


def remember_build(run, rev):
    """Freeze the last product before the compiler overwrites it, including crash recovery."""
    path=Path(run)/'inspection/builds'/f'{rev:08d}-before.json'
    if not path.exists():
        audit=load(Path(run)/'audit/result.json',{})
        save(path,dict(product=load(Path(run)/'out/building.json',{}),errors=audit.get('errors',[]),doors=audit.get('doors')))


def regressions(run,rev,audit):
    before=load(Path(run)/'inspection/builds'/f'{rev:08d}-before.json',{})
    notes=['新增必须改：'+e for e in audit.get('errors',[]) if e not in before.get('errors',[])] if before.get('product') else []
    after=load(Path(run)/'out/building.json',{}) if audit.get('published') else {}
    old=before.get('product',{})
    revision=load(Path(run)/'revision.json',{})
    changes=[v.get('args',{}) for v in revision.get('keys',{}).values() if v.get('rev')==rev]
    paths=[str(op.get('path',[])) for args in changes for op in args.get('ops',[])]
    intended_openings=any('facades' in p or 'door' in p for p in paths)
    intended_rooms=any('rooms' in p or 'core' in p or 'name' in p for p in paths)
    if after and old:
        def windows(product):
            levels={r['id']:r['z'] for r in product.get('levels',[])}
            labels={}
            for floor in product.get('floors',[]):
                labels.setdefault(levels[floor['level']],[]).append(floor['label'])
            counts={}
            for row in product.get('openings',[]):
                if row['kind'] != 'window':continue
                pts=row['polygon']['outer']; z=min(p[2] for p in pts)
                floor=max((v for v in levels.values() if v <= z+.001),default=z)
                label='/'.join(sorted(labels.get(floor,[str(floor)])))
                counts[label]=counts.get(label,0)+1
            return counts
        prior,fresh=windows(old),windows(after)
        for label,count in prior.items():
            if count > fresh.get(label,0) and not intended_openings:
                notes.append(f'{label} 层窗少了 {count-fresh.get(label,0)} 片，请核对是否为本次有意改动')
        if isinstance(before.get('doors'),list) and isinstance(audit.get('doors'),list) and not (intended_rooms or intended_openings):
            parents={}
            def root(node):
                parents.setdefault(node,node)
                if parents[node]!=node:parents[node]=root(parents[node])
                return parents[node]
            def edges(rows):
                return [(r[0],r[1],r[2]) for r in rows if isinstance(r,list) and len(r)>=3 and all(isinstance(v,str) for v in r[:3])]
            for layer,a,b in edges(audit['doors']):
                parents[root((layer,a))]=root((layer,b))
            lost={}
            for layer,a,b in edges(before['doors']):
                if root((layer,a))!=root((layer,b)):
                    lost.setdefault(layer,[]).append(a+' ↔ '+b)
            for layer,pairs in lost.items():
                notes.append(layer+' 层连通较上稿断开：'+'；'.join(dict.fromkeys(pairs)))
        # Compiler connectivity diagnostics are the authority; keep their actual wording.
        prior_audit=load(Path(run)/'inspection/last-audit.json',{})
        for key in ('connectivity','disconnected','access','errors'):
            if audit.get(key) and audit.get(key)!=prior_audit.get(key) and key!='errors' and not (intended_rooms or intended_openings):
                notes.append('连通检查变化：'+json.dumps(audit[key],ensure_ascii=False))
    import re
    def ranges(layers):
        runs=[]
        for layer in sorted(set(layers),key=lambda s:re.sub(r'\d+',lambda m:m[0].zfill(8),s)):
            m=re.fullmatch(r'(\D*)(\d+)',layer)
            if m and runs and runs[-1][2]==(m[1],int(m[2])-1):runs[-1][1]=layer;runs[-1][2]=(m[1],int(m[2]))
            else:runs.append([layer,layer,(m[1],int(m[2])) if m else None])
        return '、'.join(a if a==b else a+'–'+b for a,b,_ in runs)
    grouped={};other=[]
    for note in notes:
        match=re.match(r'^(\S+) 层(.+)',note)
        if match:
            layer,tail=match.groups();tail=tail.replace(layer,'')
            grouped.setdefault(tail,[]).append(layer)
        else:other.append(note)
    notes=(other+[ranges(layers)+' 层'+tail for tail,layers in grouped.items()])[:5]
    notes=[note if len(note)<=300 else note[:299]+'…' for note in notes]
    save(Path(run)/'inspection/last-audit.json',audit)
    save(Path(run)/'inspection/builds'/f'{rev:08d}-after.json',dict(退步提示=notes))
    return notes



def recheck_text(q,findings,ledger,old_questions=()):
    scopes={v['id']:v.get('scope',{}) for v in old_questions}
    items=[];seen=set()
    for row in findings:
        if row['题号']!=q['id'] and not related(q.get('scope',{}),scopes.get(row['题号'],{})):continue
        for issue in row.get('问题',[]):
            key=(issue['在哪'],issue['应该'])
            if key in seen:continue
            seen.add(key)
            record=next((r for r in ledger if r['题号']==row['题号'] and r['在哪']==issue['在哪'] and (issue['应该'] in r['应该'] or r['应该'] in issue['应该'])),{})
            primary=next((r for r in ledger if r.get('编号')==record.get('合并到')),record)
            decision=record.get('处置') or primary.get('处置',{})
            answer=decision.get('决定') or ('驳回' if record.get('状态')=='驳回' else '未记录处置')
            items.append('；'.join(k+'：'+issue[k] for k in ('在哪','现在','应该','凭什么'))+'；主笔：'+answer+'；理由：'+decision.get('说明','未记录'))
    context='上一轮相关问题及主笔答复：\n'+('\n'.join(items) or '上一轮此题没有相关问题；请核当前短表。')
    return context+'\n核对已改项；驳回理由成立就不再报。只报有证据的新大错。\n'+q['text']

def easier(config):
    """一题只核一处，比写整栋低一档就够；没有强度可调的模型不受影响。"""
    levels=['low','medium','high','xhigh','max'];effort=config.get('effort')
    effort=config.get('question_effort') or (levels[max(0,levels.index(effort)-1)] if effort in levels else effort)
    return dict(effort=effort) if effort else {}


def inspect(run, config, revision, progress=None):
    """Manifest precedes requests, answers precede aggregation, result precedes tool journal."""
    from src.agent_runtime.questions import Questions
    from src.agent_runtime.hosts import TRANSIENT
    run=Path(run)
    root=run/'inspection'
    batch=root/'batches'/f"{revision['rev']:08d}"
    result_path=batch/'result.json'
    if (root/'stop.json').exists():
        return dict(issues=[],unclear=[],stopped=load(root/'stop.json'))
    if result_path.exists():
        result=load(result_path)
        if (batch/'generation-error.json').exists():stop_review(run,revision['rev'],'出题失败，留底交稿')
        return dict(result,issues=pending(run))
    batch.mkdir(parents=True,exist_ok=True)
    start=time.monotonic()
    manifest=load(batch/'manifest.json')
    if manifest is None:
        generated=time.monotonic()
        previous=load(root/'baseline.json',{})
        gaps=[]
        try:
            questions=generate(run,batch/'sheets',code_only=bool(previous))
        except Exception as exc:
            questions=[]
            gaps=[dict(题号='题图',内容='题图不可用：'+type(exc).__name__)]
            save(batch/'generation-error.json',dict(error=type(exc).__name__))
        generation_seconds=round(time.monotonic()-generated,3)
        unresolved=pending(run)
        current_ids={q['id'] for q in questions}
        changed_ids=[q['id'] for q in questions if previous.get('signatures',{}).get(q['id']) != q['signature']]
        recheck=bool(previous)
        last_result=load(root/'batches'/f"{previous.get('rev',0):08d}"/'result.json',{})
        rejected={r['编号'] for r in load(root/'issues.json',[]) if r['状态']=='驳回'}
        sent_ids={r['题号'] for r in last_result.get('issues',[]) if r['编号'] not in rejected}
        def risky(q):return 'ground' in q['id'] or 'core' in q['id'] or q['id'] in ('numbers','unpictured')
        selected=[q for q in questions if not recheck or q['id'] in sent_ids or
                  (q['id'] in changed_ids and risky(q))]
        # Rejected items are excluded within the question; other pending items may share its scope.
        for q in selected:
            if recheck:
                previous_batch=root/'batches'/f"{previous.get('rev',0):08d}"
                findings=load(previous_batch/'findings.json',[])
                if not findings:
                    findings=[dict(题号=r['题号'],问题=[r]) for r in last_result.get('issues',[])]
                q['text']=recheck_text(q,findings,load(root/'issues.json',[]),load(previous_batch/'manifest.json',{}).get('questions',[]))
            q['estimated_chars']=len(q['text']);q['image_count']=len(q['images'])
        manifest=dict(questions=selected,signatures={q['id']:q['signature'] for q in questions} if not gaps and not recheck else previous.get('signatures',{}),
                      unclear=gaps,
                      changed_ids=changed_ids,
                      started_at=time.time()-(time.monotonic()-start),
                      generation_seconds=generation_seconds, rev=revision['rev'],recheck=recheck,
                      prior_code=previous.get('code_major',0),
                      product=fingerprint(load(run/'out/building.json')))
        save(batch/'manifest.json',manifest)
    runner=Questions(run,dict(config,question_retry_delays=[],**easier(config)),progress,
                     directory=batch.relative_to(run))
    try:
        runner.ask(manifest['questions'])
    except Exception as exc:
        # Failed connections and exhausted timeouts are durable "unclear" answers too.
        for q in manifest['questions']:
            path=runner.path(q)
            if not path.exists():
                save(path,dict(error=type(exc).__name__,text='',usage={}))
        runner.answers=runner.load_answers()
    ledger=load(root/'issues.json',[])
    valid_answers=0
    all_findings=[]; unclear=list(manifest.get('unclear',[]))
    for q in manifest['questions']:
        data=parse_answer(runner.answers.get(q['id'],{}))
        valid_answers+=data!={'问题':[],'看不清':'答卷无效或请求失败'}
        if data['看不清']:unclear.append(dict(题号=q['id'],内容=data['看不清']))
        valid=[i for i in data['问题'] if i['大小']=='大' or (i['大小']=='中' and i['把握']=='高')]
        all_findings.append(dict(题号=q['id'],**data))
        found=[]
        for issue in valid:
            # Stable by location and expected behavior, independent of wording about current appearance.
            ident='I-'+fingerprint([q['id'],issue['在哪'],issue['应该']])[:16]
            found.append(ident)
            existing=next((r for r in ledger if r['编号']==ident),None)
            if existing and existing['状态']=='驳回':
                continue
            row=dict(编号=ident,题号=q['id'],**issue,状态='待处理',范围=q['scope'],图片=q['images'],seen_rev=revision['rev'])
            if existing:
                row.update({k:existing[k] for k in ('处置',) if k in existing})
                ledger[ledger.index(existing)]=row
            else:
                ledger.append(row)
        if not data['看不清']:
            for row in ledger:
                if row['题号']==q['id'] and row['状态']=='待处理' and row['编号'] not in found:
                    row['状态']='复查未见'
        elif q['id'] in manifest.get('changed_ids',[]):
            for row in ledger:
                if (row['题号']==q['id'] and row['状态']=='待处理' and row.get('seen_rev',revision['rev'])<revision['rev']
                        and row.get('处置',{}).get('决定')=='已改'):
                    row['状态']='改后看不清'
    code_issues=load(batch/'sheets/code-findings.json',[])
    all_findings.append(dict(题号='code',问题=code_issues,看不清=''))
    found=set()
    for issue in code_issues:
        ident='I-'+fingerprint(['code',issue['在哪'],issue['应该']])[:16];found.add(ident)
        existing=next((r for r in ledger if r['编号']==ident),None)
        if existing and existing['状态']=='驳回':continue
        row=dict(编号=ident,题号='code',**issue,状态='待处理',范围={},图片=[],seen_rev=revision['rev'])
        if existing:ledger[ledger.index(existing)]=dict(existing,**row)
        else:ledger.append(row)
    for row in ledger:
        if row['题号']=='code' and row['状态']=='待处理' and row['编号'] not in found:row['状态']='复查未见'
    current_ids={q['id'] for q in manifest['questions']}
    findings={r['题号']:r for r in all_findings}
    for row in ledger:
        if row['状态']!='待处理' or row['题号'] in current_ids:
            continue
        replacements=[q for q in manifest['questions'] if related(q['scope'],row['范围'])]
        if replacements and all(not findings[q['id']]['问题'] and not findings[q['id']]['看不清'] for q in replacements):
            row['状态']='复查未见'
    if manifest.get('recheck'):
        # 问模型的条目已经交给主笔改过或驳回，这里只留代码还查得出的。
        for row in ledger:
            if row['状态']=='待处理' and row['题号']!='code':row.update(状态='已交改',送审=False)
    visible=review_budget(ledger)
    if manifest.get('recheck'):
        # Previously sent medium issues are bookkeeping only after the first revision.
        for row in ledger:
            if row['大小']!='大' or row['把握']!='高':row['送审']=False
        visible=[r for r in visible if r['大小']=='大' and r['把握']=='高']
    major_count=sum(r['大小']=='大' and r['把握']=='高' for r in visible)
    code_major=sum(r.get('处数',1) for r in ledger if r['题号']=='code' and r['大小']=='大' and r['把握']=='高' and r['状态']=='待处理')
    stop_reason=None
    if manifest.get('unclear') or not manifest['signatures'] or (manifest['questions'] and not valid_answers):stop_reason='出题或整批答卷失败，留底交稿'
    elif manifest.get('recheck') and code_major and 0<manifest.get('prior_code',0)<=code_major:stop_reason='代码查出的大错没有减少，留底交稿'
    if stop_reason:
        for row in ledger:
            if row['状态']=='待处理':row.update(状态='留底',送审=False)
        visible=[]
        save(root/'stop.json',dict(rev=revision['rev'],reason=stop_reason))
    save(root/'issues.json',ledger)
    save(batch/'findings.json',all_findings)
    meters=runner.rounds
    result=dict(rev=revision['rev'],questions=len(manifest['questions']),
                requests=len(meters),missing_usage=sum(r.get('input_tokens') is None for r in meters),
                missing_cache=sum(r.get('cached_tokens') is None for r in meters),
                seconds=round(time.time()-manifest.get('started_at',time.time()-(time.monotonic()-start)),3),generation_seconds=manifest['generation_seconds'],
                **{k:sum(r.get(k) or 0 for r in meters) for k in ('input_tokens','output_tokens','cached_tokens')},
                issues=visible,unclear=unclear,stop_reason=stop_reason,major_count=major_count)
    save(root/'baseline.json',dict(signatures=manifest['signatures'],rev=revision['rev'],product=manifest['product'],major_count=major_count,code_major=code_major))
    save(result_path,result)
    return result


def finish_tools(session, outputs):
    """Enrich the final successful write receipt, or finish immediately when it needs no edits."""
    from scripts.tool_scripts.scaffold_mcp import state, picture
    revision=state(session.run)
    candidates=[]
    for index,(call,output) in enumerate(zip(session.pending,outputs,strict=True)):
        if call[1] not in ('write','patch'):
            continue
        try:
            blocks=json.loads(output) if isinstance(output,str) else output
            if isinstance(blocks,dict):
                blocks=blocks.get('content') or [dict(type='input_text',text=json.dumps(blocks,ensure_ascii=False))]
            blocks=[dict(b,type='input_text') if b.get('type')=='text' else
                    dict(type='input_image',image_url='data:'+b['mimeType']+';base64,'+b['data']) if b.get('type')=='image' else b for b in blocks]
            # 宿主会在回执后面接图片说明，只取开头那段 JSON。
            receipt=json.JSONDecoder().raw_decode(next(b['text'] for b in blocks if b['type']=='input_text').lstrip())[0]
        except (ValueError,TypeError,StopIteration,KeyError):
            continue
        if receipt.get('通过') and receipt.get('rev')==revision['rev'] and revision['passed']:
            candidates.append((index,blocks))
    if not candidates:
        checked=(session.run/'inspection/batches'/f"{revision['rev']:08d}"/'result.json').exists()
        reading_only=all(call[1] in ('read','view') for call in session.pending)
        incomplete=any('已跳过' not in r.get('原因','') for r in revision.get('patch_notices',[]))
        return outputs,bool(reading_only and revision['passed'] and checked and not pending(session.run) and not incomplete)
    index,blocks=candidates[-1]
    job=load(session.run/'job.json',{})
    if job.get('fast'):
        return outputs,not any('已跳过' not in r.get('原因','') for r in revision.get('patch_notices',[]))
    result=inspect(session.run,session.config,revision,session.progress)
    outputs=list(outputs); outputs[index]=[*blocks,*review_content(session.run,result)]
    incomplete=any('已跳过' not in r.get('原因','') for r in revision.get('patch_notices',[]))
    return outputs,not result['issues'] and not incomplete


def review_content(run,result):
    from scripts.tool_scripts.scaffold_mcp import picture
    from src.agent.scaffold import REVIEW_GUIDE
    text='并查问题单\n'+'\n'.join(issue_line(r) for r in result['issues'])+REVIEW_GUIDE
    if result['issues']:
        text+='\n认同就修改；驳回须在文字中给 JSON 处置：{"处置":[{"编号":"...","决定":"驳回","说明":"一句原件依据"}]}。'
    if result['unclear']:
        text+='\n看不清项目已留底，不拦路。'
    enriched=[dict(type='input_text',text=text)]
    image_ids=list(dict.fromkeys(p for row in result['issues'] for p in row['图片']))
    for name in image_ids:
        path=(run/name).resolve()
        if path.is_relative_to(run) and path.exists():
            pic=picture(path)
            enriched.extend([dict(type='input_text',text='并查图号 '+name),
                             dict(type='input_image',image_url='data:'+pic.mimeType+';base64,'+pic.data)])
    return enriched


def overview(run,out,target):
    from concurrent.futures import ThreadPoolExecutor
    from PIL import Image,ImageDraw
    questions=load(Path(out)/'questions.json',[])
    def thumbnail(row):
        ident,name=row
        with Image.open(Path(run)/name) as src:
            src.draft('RGB',(260,220))
            im=src.convert('RGB'); im.thumbnail((260,220))
        tile=Image.new('RGB',(280,250),'white');tile.paste(im,((280-im.width)//2,24))
        ImageDraw.Draw(tile).text((5,4),ident,fill='black')
        return tile
    with ThreadPoolExecutor() as pool:
        thumbs=list(pool.map(thumbnail,[(q['id'],name) for q in questions for name in q['images']]))
    cols=8; rows=(len(thumbs)+cols-1)//cols
    board=Image.new('RGB',(cols*280,max(1,rows)*250),'#d8dce0')
    for i,im in enumerate(thumbs):board.paste(im,((i%cols)*280,(i//cols)*250))
    board.save(target,quality=86)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry',type=Path,required=True)
    args=parser.parse_args(argv)
    run=args.dry.resolve(); out=run/'inspection/dry'
    questions=generate(run,out)
    overview(run,out,run.with_suffix('.jpg'))
    print(json.dumps(dict(题数=len(questions),目录=str(out),**load(out/'timing.json',{})),ensure_ascii=False))


if __name__=='__main__':
    main()
