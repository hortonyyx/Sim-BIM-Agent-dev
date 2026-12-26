"""Offline inspection contracts and a loopback service through real landing + MCP."""
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from scripts.tool_scripts import scaffold_mcp as mcp
from src.agent import scaffold, inspection
from src.agent_runtime import hosts, scaffold_protocol as protocol
from tests.test_scaffold import draft, call, END, height


ISSUE={'在哪':'S 面 G 层 3–4米','现在':'门高偏低','应该':'门高 2.5 米','凭什么':'原图门框上沿', '大小':'中','把握':'高'}


def answer(issues=(), unclear=()):
    return dict(text=json.dumps({'问题':list(issues),'看不清':list(unclear)},ensure_ascii=False))


def first_only(make):
    """首轮出题；改稿之后只用代码查，不再出题。"""
    return lambda run,out,code_only=False:[] if code_only else make()


CODE_ISSUE={'在哪':'F4–F19 办公室 4','现在':'单元无入口','应该':'设置门','凭什么':'平面','大小':'大','把握':'高'}


def question(ident, value=1, scope=None):
    return dict(id=ident,text=ident,signature=inspection.fingerprint(value),images=[],
                scope=scope or dict(side='S',area=[0,0,10,4]))


@pytest.mark.parametrize('row',[{},dict(error='Timeout'),dict(text='oops'),dict(text='[]'),dict(text='{"问题":{},"看不清":[]}')])
def test_bad_answers_are_unclear(row):
    assert inspection.parse_answer(row)=={'问题':[],'看不清':'答卷无效或请求失败'}


def test_filter_keep_raw_and_reject_without_reasking(tmp_path,monkeypatch):
    mcp.save(tmp_path/'out/building.json',{'spaces':[]})
    monkeypatch.setattr(inspection,'generate',first_only(lambda:[question('a')]))
    from src.agent_runtime.questions import Questions
    calls=[]
    def ask(self,qs):
        calls.extend(q['id'] for q in qs)
        small=dict(ISSUE,大小='小'); low=dict(ISSUE,把握='低')
        for q in qs:mcp.save(self.path(q),answer([ISSUE,small,low]))
        self.answers=self.load_answers()
    monkeypatch.setattr(Questions,'ask',ask)
    result=inspection.inspect(tmp_path,{},dict(rev=1))
    assert len(result['issues'])==1
    raw=mcp.load(tmp_path/'inspection/batches/00000001/findings.json')
    assert len(raw[0]['问题'])==3
    ident=result['issues'][0]['编号']
    inspection.record_decisions(tmp_path,[dict(role='assistant',content=json.dumps({'处置':[
        dict(编号=ident,决定='驳回',说明='原图这里是玻璃门，保留')]}))])
    assert not inspection.pending(tmp_path)
    inspection.inspect(tmp_path,{},dict(rev=2))
    assert calls==['a']
    assert mcp.load(tmp_path/'inspection/issues.json')[0]['处置']['说明']=='原图这里是玻璃门，保留'


def test_after_a_revision_only_code_findings_can_send_it_back(tmp_path,monkeypatch):
    mcp.save(tmp_path/'out/building.json',{'spaces':[]})
    found=[[CODE_ISSUE,dict(CODE_ISSUE,在哪='G 电梯井 1',应该='补电梯门')],[CODE_ISSUE],[]]
    def generate(run,out,code_only=False):
        mcp.save(out/'code-findings.json',found.pop(0))
        return [] if code_only else [question('south')]
    monkeypatch.setattr(inspection,'generate',generate)
    from src.agent_runtime.questions import Questions
    seen=[]
    def ask(self,questions):
        seen.append([q['id'] for q in questions])
        for q in questions:mcp.save(self.path(q),answer([ISSUE]))
        self.answers=self.load_answers()
    monkeypatch.setattr(Questions,'ask',ask)
    assert len(inspection.inspect(tmp_path,{},dict(rev=1))['issues'])==3
    result=inspection.inspect(tmp_path,{},dict(rev=2))
    assert seen==[['south'],[]] and not result['stop_reason']
    assert [r['在哪'] for r in result['issues']]==[CODE_ISSUE['在哪']]
    states={r['在哪']:r['状态'] for r in mcp.load(tmp_path/'inspection/issues.json')}
    assert states=={ISSUE['在哪']:'已交改',CODE_ISSUE['在哪']:'待处理','G 电梯井 1':'复查未见'}
    result=inspection.inspect(tmp_path,{},dict(rev=3))
    assert not result['issues'] and not result['stop_reason']


def test_resume_uses_manifest_and_saved_answers(tmp_path,monkeypatch):
    mcp.save(tmp_path/'out/building.json',{})
    generated=[]
    monkeypatch.setattr(inspection,'generate',first_only(lambda:generated.append(1) or [question('a'),question('b')]))
    from src.agent_runtime.questions import Questions
    def interrupted(self,qs):
        mcp.save(self.path(qs[0]),answer())
        raise KeyboardInterrupt
    monkeypatch.setattr(Questions,'ask',interrupted)
    with pytest.raises(KeyboardInterrupt):inspection.inspect(tmp_path,{},dict(rev=1))
    def finish(self,qs):
        assert self.path(qs[0]).exists()
        mcp.save(self.path(qs[1]),answer())
        self.answers=self.load_answers()
    monkeypatch.setattr(Questions,'ask',finish)
    result=inspection.inspect(tmp_path,{},dict(rev=1))
    assert len(generated)==1 and not result['issues']
    monkeypatch.setattr(Questions,'ask',lambda *args:pytest.fail('already completed batch'))
    assert inspection.inspect(tmp_path,{},dict(rev=1))==result


def test_failed_landing_never_inspects(tmp_path,monkeypatch):
    mcp.save(tmp_path/'job.json',dict(flow_version=2))
    mcp.save(tmp_path/'revision.json',dict(rev=1,passed=False))
    session=SimpleNamespace(run=tmp_path,config={},pending=[['c','write','{}']])
    monkeypatch.setattr(inspection,'inspect',lambda *args:pytest.fail('failed draft'))
    outputs=[[dict(type='input_text',text='{"通过":false,"rev":1}')]]
    assert inspection.finish_tools(session,outputs)==(outputs,False)


def test_host_notes_after_receipt_do_not_hide_success(tmp_path,monkeypatch):
    """真实宿主会在回执 JSON 后面接几行图片说明，仍要认出“通过”。"""
    text='{"通过": true, "rev": 1}\nImage sha256:0578; request preview 800x1588px. Normalized copy (read-only): "x.png"'
    outputs=[[dict(type='input_text',text=text)]]
    mcp.save(tmp_path/'revision.json',dict(rev=1,passed=True))
    session=SimpleNamespace(run=tmp_path,config={},progress=None,pending=[['c','write','{}']])
    mcp.save(tmp_path/'job.json',dict(flow_version=2,fast=True))
    assert inspection.finish_tools(session,outputs)[1] is True
    asked=[]
    monkeypatch.setattr(inspection,'inspect',lambda *args:asked.append(1) or dict(issues=[],unclear=[]))
    mcp.save(tmp_path/'job.json',dict(flow_version=2))
    enriched,done=inspection.finish_tools(session,outputs)
    assert asked==[1] and done and '并查问题单' in enriched[0][-1]['text']


def test_build_regressions_report_new_hard_errors_and_lost_windows(tmp_path):
    product=dict(levels=[dict(id='L1',z=0)],openings=[dict(kind='window',polygon=dict(outer=[[0,0,1],[1,0,2]]))])
    mcp.save(tmp_path/'out/building.json',product)
    mcp.save(tmp_path/'audit/result.json',dict(errors=[],doors=[['G','A','B'],['G','B','C']]))
    inspection.remember_build(tmp_path,2)
    mcp.save(tmp_path/'out/building.json',dict(product,openings=[]))
    notes=inspection.regressions(tmp_path,2,dict(published=True,errors=['连通断开'],doors=[['G','A','B']]))
    assert any('新增必须改：连通断开' in v for v in notes)
    assert any('窗少了 1 片' in v for v in notes)
    assert any('G 层连通较上稿断开：B ↔ C' in v for v in notes)


def test_core_catalog_and_first_assets_are_direct(tmp_path):
    (tmp_path/'pack').mkdir()
    for name in ('raw.webp','p-1.jpg','p-detail.jpg','ground-South-1.jpg'):
        Image.new('RGB',(20,20),'white').save(tmp_path/'pack'/name)
    Image.new('RGB',(20,20),'white').save(tmp_path/'core.png')
    mcp.save(tmp_path/'pack/pack.json',dict(drawings=[dict(id='p',file='raw.webp')],ground=['ground-South-1.jpg']))
    mcp.save(tmp_path/'pack/writer/initial.json',[dict(path='pack/p-detail.jpg',caption='原图核心')])
    rows=inspection.initial_assets(tmp_path,[])
    assert {r['path'] for r in rows}=={'pack/'+p for p in ('raw.webp','p-1.jpg','p-detail.jpg','ground-South-1.jpg')}
    assert 'core.png' in mcp.catalog(tmp_path) and 'core.png' in mcp.PREVIEWS


def test_dry_without_mesh_still_produces_registered_plan_evidence(tmp_path):
    pack=tmp_path/'pack';pack.mkdir()
    Image.new('RGB',(180,140),'white').save(pack/'p.webp')
    Image.new('RGB',(600,900),(128,128,128)).save(pack/'South.webp')
    ring=[[0,0],[9,0],[9,7],[0,7]]
    mcp.save(pack/'pack.json',dict(bounds=[[0,0,0],[9,7,3]],outlines=[],drawings=[dict(
        id='p',image='p',file='p.webp',bbox_px=[0,0,90,70],
        candidates=[dict(rotation=0,fit=1,affine=[[.1,0,0],[0,-.1,7]],walls=[])])]))
    data=valid();data['plans']['a']['image']='p'
    mcp.save(tmp_path/'building.json',data)
    mcp.save(tmp_path/'out/building.json',dict(floors=[dict(label='G',level='L1',height=3)],
        levels=[dict(id='L1',z=0)],spaces=[dict(id='S1',name='G 办公室',function='office.general',
        sections=[dict(z=0,height=3,outline=dict(outer=ring))])],openings=[],faces=[],facades=[]))
    qs=inspection.generate(tmp_path,tmp_path/'sheets')
    assert any('core' in q['id'] for q in qs)
    assert not any(q['id'].startswith('levels-') or q['id']=='shape' for q in qs)
    assert all(1<=len(q['images'])<=3 for q in qs)
    assert len(qs)<=28 and sum(len(q['text']) for q in qs)<=40000
    assert not any(q['id'].startswith('S-') for q in qs)
    assert all('fields' not in q and q['estimated_chars']==len(q['text'])<=3000 and q['image_count']==len(q['images']) for q in qs)
    for q in qs:
        for name in q['images']:
            with Image.open(tmp_path/name) as image:image.verify()

    assert not any(q['id']=='unpictured' for q in qs)
    data['plans']['a'].pop('image')
    mcp.save(tmp_path/'building.json',data)
    qs=inspection.generate(tmp_path,tmp_path/'without-plan')
    missing=[q for q in qs if q['id']=='unpictured']
    assert len(missing)==1 and missing[0]['image_count']==1
    assert '推断可有多解' in missing[0]['text'] and '坡道写起止层' in missing[0]['text']
    assert (tmp_path/missing[0]['images'][0]).is_file()


def test_issue_budget_keeps_priority_and_retains_overflow():
    rows=[dict(ISSUE,编号='I'+str(i),在哪=str(i),现在='现象'*150,应该='修正'*150,凭什么='原件'*150,
               状态='待处理',大小='大' if i%2 else '中') for i in range(30)]
    selected=inspection.review_budget(rows)
    assert sum(len(inspection.issue_line(r))+1 for r in selected)<=4700
    assert len(selected)==30 and any(r['大小']=='大' for r in selected)
    assert len(rows)==30 and all('凭什么' not in inspection.issue_line(r) for r in selected)


def test_scoped_opening_rows_keep_ground_doors_and_merge_near_sizes():
    from src.agent.decl.review.inspection import opening_groups,scoped_rows,requirements,RULE,CHECKS
    import numpy as np
    def opening(ident,z,w=1.8,kind='window'):
        return SimpleNamespace(ident=ident,z=z,w=w,h=1.9,actual_kind=kind,
            v=np.array([[0,0,z],[w,0,z],[w,0,z+1.9],[0,0,z+1.9]]))
    ops=[opening('a',21),opening('b',24,1.94),opening('door',0,3,'door')]
    groups=opening_groups(ops,lambda _: 'glass')
    assert len(groups)==2
    floors=[SimpleNamespace(z=z,names=[name]) for z,name in [(0,'G'),(21,'F7'),(24,'F8')]]
    pixel=lambda x,z:(x,z)
    rows=scoped_rows(groups,[[0,0,10,4]],pixel,0,floors,lambda _:'glass')
    assert len(rows)==1 and rows[0].startswith('d2 门') and 'F7' not in rows[0]
    rows=scoped_rows(groups,[[0,20,10,28]],pixel,0,floors,lambda _:'glass')
    assert len(rows)==1 and 'F7–F8' in rows[0]
    assert len(opening_groups(ops+[opening('c',27,2.1)],lambda _:'glass'))==3
    assert RULE.count('允许没问题')==1
    for kind,ids in CHECKS.items():
        text=requirements(kind)
        assert len(ids)<=8 and len(text.splitlines())==len(ids) and '：' in text


@pytest.fixture
def service(tmp_path):
    controls=SimpleNamespace(steps=[],answers=[],writer=[],questions=[])
    guard=threading.Lock()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            with guard:
                if body.get('tools'):
                    controls.writer.append(body)
                    step=controls.steps.pop(0) if controls.steps else None
                    if callable(step):step=step(body)
                else:
                    controls.questions.append(body)
                    inferred_question=any(b.get('text','').startswith('没图的层\n') for item in body.get('input',[])
                                          for b in item.get('content',[]) if isinstance(b,dict))
                    text=controls.answers.pop(0) if controls.answers and not inferred_question else '{"问题":[],"看不清":[]}'
                    if text=='TIMEOUT':
                        time.sleep(.3)
                        self.close_connection=True
                        return
                    step=dict(type='message',role='assistant',content=[dict(type='output_text',text=text)])
            if step is None:
                self.send_error(503);return
            self.send_response(200);self.send_header('Content-Type','text/event-stream');self.end_headers()
            reply=dict(status='completed',output=step if isinstance(step,list) else [step],usage=dict(input_tokens=10,output_tokens=3,input_tokens_details=dict(cached_tokens=2)))
            self.wfile.write(hosts.wire_frame('response.completed',dict(type='response.completed',response=reply)))
    with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        key=tmp_path/'key';key.write_text('fake-test-secret')
        config=dict(url=f'http://127.0.0.1:{server.server_port}',protocol='responses',model='fake',host='stdio',key_file=str(key))
        try:yield controls,config
        finally:server.shutdown();thread.join()


def valid():
    data=draft();data['levels'][0]['id']='G'
    return data


@pytest.mark.parametrize('fast',[False,True])
def test_default_and_fast_finish_on_first_success(tmp_path,service,fast):
    control,config=service
    control.steps=[call('write',rev=0,key='first',draft=valid())]
    run=tmp_path/'run'
    stats=scaffold.execute(run,dict(config=config,text=['一层'],inputs=[],parent=None,fast=fast))
    assert scaffold.verified(run) and len(control.writer)==1
    assert len(control.questions)==(0 if fast else 2)
    assert not (run/'read').exists() and not run.with_name('run-check').exists()
    assert stats['phase']=='完成' and stats['landing_rounds']
    assert len(stats['writer_rounds'])==1
    assert len(stats['inspection_batches'])==(0 if fast else 1)
    assert stats['submission_to_usable_seconds']>=stats['build_seconds']


def test_cli_check_flag_publishes_once_without_version_title(tmp_path,service,capsys):
    control,config=service
    control.steps=[call('write',rev=0,key='first',draft=valid())]
    run=tmp_path/'cli'
    assert scaffold.main(['run','--check','--run',str(run),'--text','一层',
        '--host','stdio','--url',config['url'],'--protocol','responses','--model','fake','--key-file',config['key_file']])==0
    lines=capsys.readouterr().out.splitlines()
    assert lines[0]==str(run/'out/Sim-BIM.html') and len(lines)==2
    assert not run.with_name('cli-check').exists() and len(control.writer)==1
    title=mcp.load(run/'out/datapackage.json')['title']
    assert '首版' not in title and '复核版' not in title


def test_issue_patch_same_session_then_finish_without_signoff(tmp_path,service):
    control,config=service
    control.answers=[answer([ISSUE])['text']]
    def revise(body):
        issue=inspection.pending(tmp_path/'run')[0]
        text=json.dumps({'处置':[dict(编号=issue['编号'],决定='已改',说明='按题单校正层高后复查门框')]},ensure_ascii=False)
        return [dict(type='message',role='assistant',content=[dict(type='output_text',text=text)]),
                call('patch',rev=1,key='fix',ops=[height(4)])]
    control.steps=[call('write',rev=0,key='first',draft=valid()),revise]
    run=tmp_path/'run'
    stats=scaffold.execute(run,dict(config=config,text=['一层'],inputs=[],parent=None))
    assert len(control.writer)==2 and len(control.questions)==2 and scaffold.verified(run)
    assert not inspection.pending(run)
    assert control.writer[0]['instructions']==control.writer[1]['instructions']
    assert '并查问题单' in json.dumps(control.writer[1],ensure_ascii=False)
    assert len(stats['inspection_batches'])==2 and stats['builds']==2
    assert mcp.load(run/'inspection/issues.json')[0]['处置']['说明']=='按题单校正层高后复查门框'
    assert mcp.load(run/'inspection/issues.json')[0]['状态']=='已交改'


def test_disagree_and_save_reason_in_same_conversation(tmp_path,service):
    control,config=service
    control.answers=[answer([ISSUE])['text']]
    def reject(body):
        issues=inspection.pending(tmp_path/'run')
        text=json.dumps({'处置':[dict(编号=issues[0]['编号'],决定='驳回',说明='原图门框支持现状')]},ensure_ascii=False)
        return dict(type='message',role='assistant',content=[dict(type='output_text',text=text)])
    control.steps=[call('write',rev=0,key='first',draft=valid()),reject]
    run=tmp_path/'run'
    scaffold.execute(run,dict(config=config,text=['一层'],inputs=[],parent=None))
    assert len(control.writer)==2 and len(control.questions)==2 and scaffold.verified(run)
    assert mcp.load(run/'inspection/issues.json')[0]['状态']=='驳回'


@pytest.mark.parametrize('bad',['oops','{"问题":[{}],"看不清":[]}'])
def test_malformed_service_answer_is_nonblocking(tmp_path,service,bad):
    control,config=service;control.answers=[bad]
    control.steps=[call('write',rev=0,key='first',draft=valid())]
    run=tmp_path/'run'
    scaffold.execute(run,dict(config=config,text=['一层'],inputs=[],parent=None))
    assert scaffold.verified(run)
    assert mcp.load(run/'inspection/batches/00000001/result.json')['unclear']


def test_timeout_is_nonblocking_and_persisted(tmp_path,service):
    control,config=service;control.answers=['TIMEOUT']
    control.steps=[call('write',rev=0,key='first',draft=valid())]
    run=tmp_path/'run'
    scaffold.execute(run,dict(config=dict(config,request_timeout=.05),text=['一层'],inputs=[],parent=None))
    assert scaffold.verified(run)
    answers=list((run/'inspection/batches/00000001/answers').glob('*.json'))
    assert len(answers)==2 and any(mcp.load(p).get('error')=='ReadTimeout' for p in answers)


def test_transient_writer_resume_does_not_repeat_inspection(tmp_path,service,monkeypatch):
    control,config=service;control.answers=[answer([ISSUE])['text'],answer()['text']]
    control.steps=[call('write',rev=0,key='first',draft=valid()),None]
    monkeypatch.setattr(hosts,'RETRY_DELAYS',())
    run=tmp_path/'run'
    with pytest.raises(protocol.TransientError):
        scaffold.execute(run,dict(config=config,text=['一层'],inputs=[],parent=None))
    assert len(control.questions)==2
    control.steps=[call('patch',rev=1,key='fix',ops=[height(4)])]
    scaffold.execute(run)
    assert scaffold.verified(run) and len(control.questions)==2


def test_old_unfinished_job_keeps_original_split_entry(tmp_path,monkeypatch):
    run=tmp_path/'old';run.mkdir()
    mcp.save(run/'job.json',dict(config={},text=[],inputs=[]))
    monkeypatch.setattr(scaffold,'prepare',lambda *args:None)
    seen=[]
    def next_read(*args):
        seen.append('legacy');raise KeyboardInterrupt
    monkeypatch.setattr(scaffold,'read_next',next_read)
    with pytest.raises(KeyboardInterrupt):scaffold.execute(run)
    assert seen==['legacy'] and not inspection.enabled(run)


def test_writer_signoff_receives_registered_inspection_images(tmp_path,service,monkeypatch):
    control,config=service
    control.answers=[answer([ISSUE])['text']]
    monkeypatch.setattr(inspection,'finish_tools',lambda session,outputs:(outputs,False))
    def reject(body):
        content=body['input'][-1]['content']
        assert any(b.get('type')=='input_image' for b in content)
        assert scaffold.REVIEW_GUIDE.strip() in '\n'.join(b.get('text','') for b in content)
        row=inspection.pending(tmp_path/'run')[0]
        assert all(p in mcp.catalog(tmp_path/'run') for p in row['图片'])
        return dict(type='message',role='assistant',content=[dict(type='output_text',text=json.dumps(
            {'处置':[dict(编号=row['编号'],决定='驳回',说明='原件支持现状')]},ensure_ascii=False))])
    control.steps=[call('write',rev=0,key='first',draft=valid()),END,reject]
    scaffold.execute(tmp_path/'run',dict(config=config,text=['一层'],inputs=[],parent=None))
    assert len(control.writer)==3


@pytest.mark.parametrize('generation_error',[False,True])
def test_convergent_review_and_failed_generation_deliver(tmp_path,service,monkeypatch,generation_error):
    control,config=service;config['question_concurrency']=1
    first=dict(ISSUE,大小='大',在哪='W G 58–68米')
    second=dict(ISSUE,在哪='E G 3–4米')
    control.answers=[answer([first])['text'],answer([second])['text'],answer()['text'],answer()['text'],answer()['text'],answer()['text']]
    generations=[]
    def sheets(run,out,code_only=False):
        generations.append(1)
        if generation_error and len(generations)>1:raise ValueError('failed RF1')
        if code_only:return []
        out.mkdir(parents=True,exist_ok=True);Image.new('RGB',(100,100),'white').save(out/'test.jpg')
        qs=[question('W-ground',len(generations)),question('E-upper',len(generations)),
            question('plan-1-core',len(generations)),question('materials',len(generations))]
        for q in qs:q['images']=[(out/'test.jpg').relative_to(run).as_posix()]
        return qs
    monkeypatch.setattr(inspection,'generate',sheets)
    def revise(body):
        assert any(b.get('type')=='input_image' for b in body['input'][-1]['output'])
        issue=next(r for r in inspection.pending(tmp_path/'run') if r['在哪'].startswith('E'))
        rejection={'处置':[dict(编号=issue['编号'],决定='驳回',说明='原图支持现状')]}
        return [dict(type='message',role='assistant',content=[dict(type='output_text',text=json.dumps(rejection,ensure_ascii=False))]),
                call('patch',rev=1,key='fix',ops=[height(4)])]
    control.steps=[call('write',rev=0,key='first',draft=valid()),revise]
    run=tmp_path/'run';scaffold.execute(run,dict(config=config,text=['一层'],inputs=[],parent=None))
    assert scaffold.verified(run) and len(control.writer)==2 and not inspection.pending(run)
    manifest=mcp.load(run/'inspection/batches/00000002/manifest.json')
    assert not manifest['questions']
    assert (run/'inspection/stop.json').exists()==generation_error
    assert any(r['状态']=='驳回' for r in mcp.load(run/'inspection/issues.json'))


@pytest.mark.parametrize('failed',[False,True])
def test_stalled_code_findings_or_failed_batch_cannot_block_delivery(tmp_path,monkeypatch,failed):
    mcp.save(tmp_path/'out/building.json',{})
    def generate(run,out,code_only=False):
        mcp.save(out/'code-findings.json',[CODE_ISSUE])
        return [] if code_only else [question('W-ground')]
    monkeypatch.setattr(inspection,'generate',generate)
    from src.agent_runtime.questions import Questions
    calls=[]
    def ask(self,qs):
        calls.extend(q['id'] for q in qs)
        if failed and qs:raise RuntimeError('provider unavailable')
        for q in qs:mcp.save(self.path(q),answer([]))
        self.answers=self.load_answers()
    monkeypatch.setattr(Questions,'ask',ask)
    assert bool(inspection.inspect(tmp_path,{},dict(rev=1))['issues'])!=failed
    result=inspection.inspect(tmp_path,{},dict(rev=2))
    assert not result['issues'] and not inspection.pending(tmp_path)
    assert (tmp_path/'inspection/stop.json').exists()
    inspection.inspect(tmp_path,{},dict(rev=3))
    assert calls==['W-ground']


def test_regressions_merge_layers_and_ignore_intended_door_edits(tmp_path):
    product=dict(levels=[],openings=[])
    mcp.save(tmp_path/'out/building.json',product)
    mcp.save(tmp_path/'audit/result.json',dict(errors=[],doors=[[f'F{i}','A','B'] for i in range(4,20)]))
    inspection.remember_build(tmp_path,2)
    notes=inspection.regressions(tmp_path,2,dict(published=True,errors=[],doors=[]))
    assert len(notes)==1 and 'F4–F19' in notes[0]
    mcp.save(tmp_path/'revision.json',dict(keys={'fix':dict(rev=2,args=dict(ops=[dict(path=['facades','W'])]))}))
    assert not inspection.regressions(tmp_path,2,dict(published=True,errors=[],doors=[]))
