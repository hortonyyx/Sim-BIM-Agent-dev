"""Synthetic drawings only: durable reader protocol, votes and product fallback."""
import importlib
import json
from pathlib import Path
from pathlib import PurePosixPath
import re
import shutil
import subprocess
import sys
import threading
from types import SimpleNamespace

from PIL import Image
import pytest

from scripts.tool_scripts import scaffold_mcp as mcp
from src.agent import scaffold
from src.agent_runtime import hosts, scaffold_protocol as protocol
from src.agent_runtime.questions import Questions
from tests.test_scaffold import draft, END


@pytest.fixture
def reader_engine(monkeypatch):
    folder = mcp.DECL/'engine'
    monkeypatch.syspath_prepend(str(folder))
    for name in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS','NUMEXPR_NUM_THREADS'):
        monkeypatch.setenv(name, '1')
    module = importlib.import_module('twobeat')
    # Render source imagery is synthetic; all question generation, snapshots,
    # answer validation, voting, assembly and landing remain the real code.
    assets = importlib.import_module('reading_assets')
    monkeypatch.setattr(assets, 'layer_gallery', lambda ws, pk, candidates: ws/'pack/page1.webp')
    monkeypatch.setattr(assets, 'ground_segments', lambda *args: [])
    monkeypatch.setattr(assets, 'facade_band', lambda ws, *args: ws/'pack/page1.webp')
    return module


def prepared(run):
    (run/'pack').mkdir(parents=True)
    Image.new('RGB', (100, 80), 'white').save(run/'pack/page1.webp')
    Image.new('RGB', (100, 80), 'white').save(run/'pack/page1-1.jpg')
    mcp.save(run/'pack/rows.json', [])
    mcp.save(run/'pack/intake.json', dict(said=[]))
    mcp.save(run/'pack/attach.json', [])
    candidate = dict(rotation=0, affine=[[.1,0,0],[0,-.1,8]], shell_m=[[0,0],[10,0],[10,8],[0,8]], fit=1, walls=[])
    mcp.save(run/'pack/pack.json', dict(drawings=[dict(id='page1', image='page1', file='page1.webp',
                size=[100,80], bbox_px=[0,0,100,80], candidates=[candidate], rails=[], blocks=[])],
                bounds=[[0,0,0],[10,8,3]], captions={'page1':'G'}, reading={}, notes=[], street={},
                inputs=[], image_sources={}, outlines=[dict(id=0,z=[0,3],bbox=[0,0,10,8],area=80,
                    polygons=[dict(outer=[[0,0],[10,0],[10,8],[0,8]],holes=[])])], mesh_frame=None, facts={}, said=[],
                ground_top=3, storeys=[], project={}))
    (run/'pack/pack.md').write_text('{"levels":[{"id":"G","h":3,"plan":"base"}]}\n', encoding='utf8')


def jobs(run):
    return {j['id']:j for p in (run/'read').glob('*.json')
            if isinstance((v := mcp.load(p)), dict) for j in v.get('jobs', [])}


def answer(run, reply, bad=False):
    all_jobs = jobs(run)
    values = dict(core=[], building_use=dict(major_use='office.general',inferred=True,evidence='synthetic'), facts=dict(facts=[], scope_ids='G'), orientation=dict(choice='A'),
                  level_choice=dict(choice='A'), plan=dict(mode='open', major_use='office.general',
                  plan=dict(outline=[0,0,10,8], rooms={'主要空间':['office.general','rest']})),
                  binding=dict(bindings=[dict(image='page1',levels='G')]),
                  missing_use=dict(major_use='office.general'))
    for q in reply['questions']:
        value = values.get(all_jobs[q['id']]['kind'], {})
        mcp.save(run/'read/answers'/(q['id']+'.json'), dict(text=json.dumps(value), usage={}, seconds=.01,
                                                        error='SyntheticFailure' if bad else None))


@pytest.mark.parametrize("error,votes,up,doubt", [
    (.06, "BABBA", "E", "3/5"), (.06, "BBBBB", "E", None), (.06, "ABC", "W", "1/5"),
    (.90, "BBBBA", "W", "不一致"), (.90, "BBBBB", "E", None), (.90, "AAABA", "W", None), (.06, "", "W", "0/5")])
def test_orientation_tie_follows_readers(monkeypatch, error, votes, up, doubt):
    monkeypatch.syspath_prepend(str(mcp.DECL/'engine'))
    votes_module = importlib.import_module("reading_votes")
    options = [dict(choice="A", up="W", max_error_m=.05), dict(choice="B", up="E", max_error_m=error)]
    chosen, note = votes_module.settle_orientation(options, list(votes), dict(repeats=5, tie_m=.05))
    assert chosen["up"] == up
    assert (doubt in note) if doubt else note is None


def test_anchors_follow_a_changed_direction(monkeypatch):
    monkeypatch.syspath_prepend(str(mcp.DECL/'engine'))
    paper = importlib.import_module("paper")
    north = dict(rotation=0, affine=[[.1, 0, 0], [0, -.1, 20]])
    south = dict(rotation=180, affine=[[-.1, 0, 30], [0, .1, 0]])
    sheet, uv = dict(candidates=[north, south]), [[0, 0], [300, 0], [0, 200]]
    written = [[*p, *q] for p, q in zip(uv, paper.project(paper.matrix(north), uv))]
    by_hand = [[u, v, x+1, y] for u, v, x, y in written]
    assert paper.turned(sheet, north, written) is None
    assert paper.turned(sheet, south, written) == "N"
    assert paper.turned(sheet, north, by_hand) is None
    assert paper.turned(sheet, south, by_hand) == ""


def drive(engine, run, bad=False):
    ids = set()
    for _ in range(12):
        reply = engine.next_step(run)
        if reply['done']:
            return reply, ids
        fresh = {q['id'] for q in reply['questions']}
        assert fresh and not fresh & ids
        ids |= fresh
        answer(run, reply, bad)
    pytest.fail('reader did not converge')


def test_move_interrupt_snapshots_and_complete(tmp_path, reader_engine):
    run = tmp_path/'原始 工作区'
    prepared(run)
    reply = reader_engine.next_step(run)
    assert reply == reader_engine.next_step(run)
    snapshots = {p: (run/p).read_bytes() for q in reply['questions'] for p in q['images']}
    assert all(p.startswith('read/') for p in snapshots)
    Image.new('RGB', (100,80), 'red').save(run/'pack/page1.webp')
    assert snapshots == {p:(run/p).read_bytes() for p in snapshots}
    moved = tmp_path/'中文 新位置 with space'
    shutil.copytree(run, moved)
    before = {str(p):p.stat().st_mtime_ns for p in mcp.DECL.rglob('*') if p.is_file()}
    proc = subprocess.run([sys.executable,'-B','-X','utf8',str(mcp.DECL/'go.py'),'next',str(moved)],
                          cwd=mcp.DECL, capture_output=True, encoding='utf8')
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout.splitlines()[-1]) == reply
    assert before == {str(p):p.stat().st_mtime_ns for p in mcp.DECL.rglob('*') if p.is_file()}
    answer(moved, reply)
    result, ids = drive(reader_engine, moved)
    assert result['done'] and result['passed'], result
    assert all(re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', i) for i in ids)
    assert all((moved/p).exists() for p in ('building.json','out/building.json','audit/result.json','plan.png','facades.jpg'))
    assert result == reader_engine.next_step(moved)


@pytest.mark.parametrize('bad', ['json', 'error', 'shape'])
def test_bad_answer_reasks_once_and_keeps_good_votes(tmp_path, reader_engine, bad):
    run = tmp_path/'run'
    prepared(run)
    reply = reader_engine.next_step(run)
    answer(run, reply)
    q = next(q for q in reply['questions'] if jobs(run)[q['id']]['kind']=='core')
    path = run/'read/answers'/(q['id']+'.json')
    if bad == 'json':
        path.write_text('{', encoding='utf8')
    elif bad == 'shape':
        mcp.save(path, [])
    else:
        mcp.save(path, dict(text='[]', error='Failed', seconds=0, usage={}))
    retry = reader_engine.next_step(run)
    assert len(retry['questions']) == 1
    assert retry['questions'][0]['id'] != q['id'] and 'schema' in retry['questions'][0]['id']
    assert reader_engine.next_step(run) == retry
    answer(run, retry)
    result, _ = drive(reader_engine, run)
    assert result['passed'], result


def test_all_answers_wrong_finishes_with_editable_evidence(tmp_path, reader_engine):
    run = tmp_path/'run'
    prepared(run)
    result, ids = drive(reader_engine, run, bad=True)
    assert result['done'] and not result['passed'] and result['errors']
    assert (run/'building.json').is_file() and (run/'audit/result.json').is_file()
    assert (run/'plan.png').is_file()
    # Every original vote has at most one schema re-ask.
    rows = list(jobs(run).values())
    assert len([j for j in rows if '-schema-' in j['id']]) == len([j for j in rows if '-schema-' not in j['id']])
    assert len(ids) == len(rows)


def test_profile_overlay_frozen_at_first_call(tmp_path, reader_engine):
    run = tmp_path/'run'
    prepared(run)
    (run/'read').mkdir()
    mcp.save(run/'read/profile.json', dict(readers=dict(core=dict(repeats=5,quorum=3)), repair=dict(rounds=0)))
    reply = reader_engine.next_step(run)
    cfg = mcp.load(run/'read/state.json')['profile']
    assert cfg['readers']['core']['repeats'] == 5 and cfg['readers']['core']['zoom_m'] == 28
    assert cfg['readers']['facts']['repeats'] == 1
    assert sum(j['kind']=='core' for j in jobs(run).values()) == 5
    mcp.save(run/'read/profile.json', dict(readers=dict(core=dict(repeats=1))))
    assert reader_engine.next_step(run) == reply
    assert mcp.load(run/'read/state.json')['profile'] == cfg


def test_webp_contract_does_not_depend_on_windows_registry(tmp_path):
    runner = Questions(tmp_path, dict(protocol='responses'))
    image = tmp_path/'read/assets/image.webp'
    image.parent.mkdir()
    Image.new('RGB',(8,8),'white').save(image)
    content = runner.content(dict(text='read',images=['read/assets/image.webp']))
    assert any(p.get('image_url','').startswith('data:image/webp;base64,') for p in content)


def test_corrupt_receipt_does_not_block_product_before_next(tmp_path):
    folder = tmp_path/'read/answers'
    folder.mkdir(parents=True)
    (folder/'broken.json').write_text('{', encoding='utf8')
    mcp.save(folder/'shape.json', [])
    runner = Questions(tmp_path, dict(protocol='responses'))
    assert runner.counts()['failed']==2
    assert (folder/'broken.json').read_text('utf8')=='{'


def test_default_reading_profile_is_distributed():
    root = Path(__file__).resolve().parents[1]
    config = 'src/agent/decl/engine/reader_profile.json'
    profile = mcp.load(root/'scripts/release/product_profile.json')
    assert any(PurePosixPath(config).match(p) for p in profile['standalone_resources'])
    assert mcp.load(root/config)['readers']['core']['quorum']==2


@pytest.mark.parametrize('failure', ['exit', 'empty', 'answered'])
def test_product_fallback_is_durable_and_visible(tmp_path, monkeypatch, failure):
    run = tmp_path/'product'
    original = scaffold.engine
    calls, conversations, snapshots = [], [], []
    def engine(path, *args, **kw):
        if args[0] != 'next':
            return original(path,*args,**kw)
        calls.append(1)
        if failure == 'exit':
            return SimpleNamespace(returncode=1, stdout='')
        return SimpleNamespace(returncode=0, stdout=json.dumps(dict(done=False,beat=1,
            questions=[] if failure=='empty' else [dict(id='q',text='q',images=[])])))
    monkeypatch.setattr(scaffold, 'engine', engine)
    def ask(self, questions):
        for q in questions:
            mcp.save(self.path(q),dict(text='{}',error=None,usage={},seconds=0))
    monkeypatch.setattr('src.agent_runtime.questions.Questions.ask', ask)
    def conversation(session):
        conversations.append(session.header['task'])
        assert '# 备料' in str(session.header['task'])
        data = draft()
        data['levels'][0]['id']='G'
        assert mcp.invoke(run,'write',dict(rev=0,key='first',draft=data))[0]['通过']
        session.append([END],done=True)
    monkeypatch.setattr(hosts,'start',conversation)
    save = scaffold.save
    def record(path, value):
        if path.name == 'metrics.json': snapshots.append(value)
        save(path,value)
    monkeypatch.setattr(scaffold,'save',record)
    stats = scaffold.execute(run, dict(config=dict(protocol='responses',model='local'),text=['一层'],inputs=[],parent=None,split_reading=True))
    assert scaffold.verified(run) and len(conversations)==1
    assert len(calls)==(2 if failure in ('exit','empty') else 3)
    assert stats['reading_fallback']['reason']
    assert any(s['runtime_state']=='首版退路' for s in snapshots) and all(s['phase'] in ('备料','建模','完成') for s in snapshots)
    assert scaffold.execute(run)['reading_fallback'] == stats['reading_fallback']


def test_one_failed_step_is_repeated_before_falling_back(tmp_path, monkeypatch):
    replies = [SimpleNamespace(returncode=1, stdout=''),
               SimpleNamespace(returncode=0, stdout=json.dumps(dict(done=True, passed=True, errors=[], review=[])))]
    monkeypatch.setattr(scaffold, 'engine', lambda *args, **kw: replies.pop(0))
    assert scaffold.read_next(tmp_path)['passed'] and not replies


def test_a_briefly_held_file_does_not_end_the_run(tmp_path, monkeypatch, reader_engine):
    original = Path.write_text
    for save in (hosts.save, mcp.save, importlib.import_module('readers').write):
        refused = []
        def held(self, *args, **kw):
            if len(refused) < 2:
                refused.append(self.name)
                raise PermissionError(13, 'held by a scanner')
            return original(self, *args, **kw)
        monkeypatch.setattr(Path, 'write_text', held)
        save(tmp_path/'a.json', dict(a=1))
        monkeypatch.setattr(Path, 'write_text', original)
        assert len(refused) == 2 and mcp.load(tmp_path/'a.json') == dict(a=1)


def test_progress_can_be_read_while_it_is_saved(tmp_path):
    path = tmp_path/'metrics.json'
    mcp.save(path, dict(a=1))
    stream = path.open('rb')
    timer = threading.Timer(.4, stream.close)
    timer.start()
    mcp.save(path, dict(a=2))
    timer.join()
    assert mcp.load(path) == dict(a=2)


@pytest.mark.parametrize('failure', [InterruptedError, protocol.TransientError])
def test_stop_and_network_do_not_trigger_fallback(tmp_path, monkeypatch, failure):
    run = tmp_path/'run'
    original = scaffold.engine
    def engine(path,*args,**kw):
        if args[0]=='next':
            raise failure('interrupted')
        return original(path,*args,**kw)
    monkeypatch.setattr(scaffold,'engine',engine)
    with pytest.raises(failure):
        scaffold.execute(run,dict(config=dict(protocol='responses',model='local'),text=['一层'],inputs=[],parent=None,split_reading=True))
    assert not (run/'read/fallback.json').exists()
    assert mcp.load(run/'metrics.json')['resumable'] == (failure is protocol.TransientError)


def test_interrupt_after_landing_reuses_answers(tmp_path, reader_engine, monkeypatch):
    run = tmp_path/'run'
    prepared(run)
    answer(run, reader_engine.next_step(run))
    answer(run, reader_engine.next_step(run))
    receipts = {p.name:p.read_bytes() for p in (run/'read/answers').glob('*.json')}
    land = reader_engine.land
    def interrupted(ws, state):
        land(ws, state)
        raise KeyboardInterrupt
    monkeypatch.setattr(reader_engine,'land',interrupted)
    with pytest.raises(KeyboardInterrupt):
        reader_engine.next_step(run)
    assert mcp.load(run/'read/state.json')['stage']=='beat2'
    monkeypatch.setattr(reader_engine,'land',land)
    reply = reader_engine.next_step(run)
    assert reply['done'] and reply['passed'], reply
    assert receipts == {p.name:p.read_bytes() for p in (run/'read/answers').glob('*.json')}


def test_building_use_vote_and_context(tmp_path, reader_engine):
    run=tmp_path/'run'
    prepared(run)
    first=reader_engine.next_step(run)
    assert sum(j['kind']=='building_use' for j in jobs(run).values())==3
    answer(run,first)
    second=reader_engine.next_step(run)
    context=mcp.load(run/'read/resolved.json')['building_use']
    assert context['major_use']=='office.general'
    for q in second['questions']:
        if jobs(run)[q['id']]['kind'] in ('plan','missing_use'):
            assert json.loads(q['text'].splitlines()[-1])['building_context']==context
    answer(run,second)
    result,_=drive(reader_engine,run)
    assert result['passed']
    assert mcp.load(run/'read/resolved.json')['major_uses']=={'page1':'office.general'}


def test_repair_inherited_evidence_and_rounded_floor(reader_engine):
    repairs=importlib.import_module('reading_repairs')
    levels=[dict(id='G',h=3,plan='a'),dict(id='F1-F2',h=3,plan='b')]
    assert repairs.floor_at_height(levels,2.999)['id']=='F1'
    assert repairs.floor_at_height(levels,5.999)['id']=='F2'
    plans=dict(a=dict(image='page1',rooms={'x':['office.general','rest']}),
               b={'$ref':'a','rooms':{'y':['plant.general','rest']}})
    effective=repairs.evidence_plan(plans,'b')
    assert effective['image']=='page1' and set(effective['rooms'])=={'x','y'}
    assert 'image' not in plans['b']
    votes=importlib.import_module('reading_votes')
    with pytest.raises(ValueError,match='只修模板'):
        votes.validate(dict(job=dict(kind='repair',plan_key='a'),value=dict(plans=dict(b={}))),{})


def test_v6_source_notes_and_complete_use_shortlist(tmp_path, reader_engine):
    prepared(tmp_path/'run')
    run=tmp_path/'run'
    pk=mcp.load(run/'pack/pack.json');pk['notes']=['原始资料说明'];mcp.save(run/'pack/pack.json',pk)
    reply=reader_engine.next_step(run)
    q=next(q for q in reply['questions'] if jobs(run)[q['id']]['kind']=='building_use')
    context=json.loads(q['text'].splitlines()[-1])
    assert context['source_notes']==pk['notes']
    assert {'dining.general','kitchen.general','sports.general'} <= context['shortlist'].keys()


def test_v6_missing_segments_are_bounded(tmp_path, reader_engine):
    run=tmp_path/'run';prepared(run)
    (run/'pack/pack.md').write_text('{"levels":[{"id":"G-F7","h":3,"plan":"base"}]}',encoding='utf8')
    answer(run,reader_engine.next_step(run))
    reader_engine.next_step(run)
    segments=mcp.load(run/'read/resolved.json')['missing_segments']
    assert len(segments)>=3
    assert all(len(s['levels'])<=3 and s['z'][1]-s['z'][0]<=12 for s in segments)
    assembly=importlib.import_module('reading_assembly')
    assert assembly.segment_at_height([dict(id='a',z=[0,3]),dict(id='b',z=[3,6])],2.999)['id']=='b'


@pytest.mark.parametrize('use',['office.general','void.general'])
def test_v6_roof_preserves_answer(tmp_path, reader_engine, use):
    run=tmp_path/'run';prepared(run)
    (run/'pack/pack.md').write_text('{"levels":[{"id":"G","h":3,"plan":"base"},{"id":"RF","h":3,"plan":"roof"}]}',encoding='utf8')
    answer(run,reader_engine.next_step(run));second=reader_engine.next_step(run);answer(run,second)
    for j in jobs(run).values():
        if j['kind']=='missing_use':mcp.save(run/'read/answers'/(j['id']+'.json'),dict(text=json.dumps(dict(major_use=use)),error=None))
    votes=importlib.import_module('reading_votes');assembly=importlib.import_module('reading_assembly')
    state=mcp.load(run/'read/state.json');rows,pending=votes.collect_valid(run,state,'beat2')
    assert not pending
    data=assembly.assemble(run,state,rows)
    roof=data['plans'][next(l['plan']for l in data['levels']if l['id']=='RF')]
    assert roof['rooms']==({} if use=='void.general'else {'主要空间':[use,'rest']})


def test_subscription_first_build_uses_medium(tmp_path):
    from src.workbench import scaffold_runs
    prepared=tmp_path/'prepared';prepared.mkdir()
    mcp.save(prepared/'input.json',dict(coordinator=dict(provider='chatgpt-subscription',model='subscription'),
                                      locale='zh-CN',blocks=[],taskBrief='按资料建模'))
    scaffold_runs.configure(prepared,tmp_path/'run',tmp_path/'host',{'chatgpt-subscription':{}})
    assert mcp.load(prepared/'scaffold/job.json')['config']['effort']=='medium'
    assert mcp.load(prepared/'case.json')['cases'][0]['reasoning_effort']=='medium'
