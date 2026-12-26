"""Synthetic declarations and drawings only; no archived building or model calls."""
from copy import deepcopy
import importlib
import json

from PIL import Image
import pytest

from scripts.tool_scripts import scaffold_mcp as mcp
from src.agent import scaffold, scaffold_closeout as guard
from tests.test_reading_next import reader_engine, prepared


@pytest.mark.parametrize('broken', ['block', 'reverse', 'draft_list', 'draft_object', 'rests', 'room'])
def test_one_bad_entry_never_costs_the_readable_fields(reader_engine, broken):
    merge=importlib.import_module('merge')
    value=dict(major_use='office.general',plan=dict(draft='office.general', use={'1':'retail.general'},
                rooms={'好房':['office.general',0,0,4,4]}))
    plan=value['plan']
    if broken=='block':plan['rooms']['块']=dict(role='plant.general',blocks=['1','999'])
    if broken=='reverse':plan['use']={'retail.general':['1','999']}
    if broken=='draft_list':plan['draft']=[1,2]
    if broken=='draft_object':plan['draft']={'1':'retail.general'}
    if broken=='rests':plan['rooms'].update(余1=['office.general','rest'],余2=['parking.general','rest'])
    if broken=='room':plan['rooms']['坏房']=['无从辨认']
    result=merge.plan_answer(value,dict(blocks=[dict(id='1')]))
    assert result['plan']['rooms']['好房']==plan['rooms']['好房']
    assert result['major_use']=='office.general' and result['plan']['draft']=='office.general'
    assert result['plan']['use']=={'1':'retail.general'}
    if broken=='block':assert result['plan']['rooms']['块']['blocks']==['1']
    if broken=='rests':assert '余2' not in result['plan']['rooms']
    if broken!='reverse':assert result['uncertain'] or result.get('pending_entries')


def test_no_main_use_does_not_choose_between_conflicting_remainders(reader_engine):
    merge=importlib.import_module('merge')
    value=merge.plan_answer(dict(plan=dict(use={'1':'office.general'}, rooms=dict(
        a=['parking.general','rest'],b=['retail.general','rest']))), dict(blocks=[dict(id='1')]))
    assert value['plan']['rooms']=={} and len(value['pending_entries'])==2
    with pytest.raises(merge.AnswerError):merge.plan_answer(dict(plan=dict(rooms={'a':None})), {})


@pytest.mark.parametrize('unreadable',[True,False])
def test_only_an_entirely_unreadable_plan_gets_the_short_retry(tmp_path,reader_engine,unreadable):
    V=importlib.import_module('reading_votes');R=importlib.import_module('readers')
    prepared(tmp_path/'run');ws=tmp_path/'run';(ws/'read/answers').mkdir(parents=True)
    state=dict(profile=reader_engine.configuration(ws))
    mcp.save(ws/'read/state.json',state)
    job=dict(id='p',kind='plan',target='page1',variant=0,text='照图写分区',images=['pack/page1-1.jpg'])
    value={} if unreadable else dict(major_use='office.general',plan=dict(rooms={'房':['office.general',0,0,100,100]}))
    mcp.save(ws/'read/answers/p.json',dict(text=json.dumps(value)))
    mcp.save(ws/'read/beat2.json',dict(jobs=[job]))
    _,pending=V.collect_valid(ws,state,'beat2')
    assert pending
    path=ws/('read/beat2-schema.json' if unreadable else 'read/beat2-entries.json')
    text=mcp.load(path)['jobs'][0]['text']
    assert ('短格式' in text)==unreadable
    assert path.is_file()


def test_classifier_keeps_geometry_and_counts_hard_and_records_picture_doubts(tmp_path,reader_engine):
    policy=importlib.import_module('reading_policy')
    ws=tmp_path
    mcp.save(ws/'state.json', {})
    (ws/'read/answers').mkdir(parents=True)
    mcp.save(ws/'read/state.json', {})
    mcp.save(ws/'read/repair2.json',dict(jobs=[dict(id='q',plan_key='p',images=['pic.jpg'])]))
    mcp.save(ws/'read/answers/q.json',dict(text='{}'))
    records=[dict(code=k, kind=kind, message=k, plan='p') for k,kind in
             [('geometry','hard'),('count','hard'),('package','hard'),('stair','visual'),('already','processed')]]
    audit=dict(published=True,kernel_ok=True,ok=False,errors=[r['message'] for r in records],reading_issues=records)
    result=policy.classify(ws,audit,final=True)
    assert result['errors']==['geometry','count','package']
    assert {r['code'] for r in result['deferred']}=={'stair','already'}
    notes=mcp.load(ws/'uncertainties.json')
    assert all(n['path']=='p' and n['status']=='待核对' for n in notes)
    # A renamed message with the same type gets exactly the same treatment.
    other=dict(published=True,kernel_ok=True,errors=['x'],reading_issues=[dict(code='stair',kind='visual',message='x',plan='p')])
    assert policy.classify(ws,other,final=True)['errors']==[]
    (ws/'read/answers/q.json').unlink()
    audit=dict(published=True,kernel_ok=True,errors=['unasked'],reading_issues=[dict(code='stair',kind='visual',message='unasked',plan='z')])
    assert policy.classify(ws,audit,final=True)['errors']==['unasked']


def test_single_session_is_unchanged(tmp_path,reader_engine):
    policy=importlib.import_module('reading_policy')
    value=dict(ok=False,published=True,errors=['already'],reading_issues=[dict(kind='processed',message='already')])
    assert policy.classify(tmp_path,deepcopy(value),final=True)==value
    (tmp_path/'read').mkdir()
    mcp.save(tmp_path/'read/state.json',dict(unresolved=['old read failure']))
    mcp.save(tmp_path/'read/fallback.json',dict(reason='engine stopped'))
    assert policy.classify(tmp_path,deepcopy(value),final=True)==value


def test_unknown_use_falls_back_by_drawing_then_neighbor_then_building(tmp_path,reader_engine):
    policy=importlib.import_module('reading_policy')
    (tmp_path/'read').mkdir()
    mcp.save(tmp_path/'read/resolved.json',dict(major_uses={'a':'office.general'},building_use=dict(major_use='retail.general')))
    data=dict(levels=[dict(id='G',plan='p',h=3),dict(id='F1',plan='q',h=3)],plans=dict(
        p=dict(image='a',draft='unknown.general',rooms={'卫生间':['service.toilet',0,0,2,2]}),
        q=dict(rooms={'余':['unknown.general','rest']})))
    mcp.save(tmp_path/'building.json',data)
    rows=policy.fill_unknown(tmp_path)
    after=mcp.load(tmp_path/'building.json')
    assert len(rows)==2 and after['plans']['p']['draft']=='office.general'
    assert after['plans']['q']['rooms']['余']==['office.general','rest']
    assert after['plans']['p']['rooms']==data['plans']['p']['rooms']
    assert after['plans']['p']['inferred'] and after['guesses']


@pytest.mark.parametrize('legacy',[False,True])
def test_large_implicit_unknown_keeps_its_own_use_ahead_of_a_borrowed_core(tmp_path,reader_engine,legacy):
    policy=importlib.import_module('reading_policy')
    (tmp_path/'read/answers').mkdir(parents=True);(tmp_path/'out').mkdir()
    resolved=dict(major_uses={'page':'office.general'},building_use=dict(major_use='office.general'),
                  missing_segments=[dict(id='5',levels=['RF'])])
    if legacy:
        mcp.save(tmp_path/'read/beat2.json',dict(jobs=[dict(id='q',kind='missing_use',target='5')]))
        mcp.save(tmp_path/'read/answers/q.json',dict(text='{"major_use":"void.general"}'))
    else:resolved['plan_uses']={'r':'void.general'}
    mcp.save(tmp_path/'read/resolved.json',resolved)
    data=dict(levels=[dict(id='G',plan='p',h=3),dict(id='RF',plan='r',h=3)],
              plans=dict(p=dict(image='page',rooms='office.general',core={'梯':['stair.general',1,1,3,4]}),
                         r=dict(outline=[0,0,10,8],rooms={},core='p')))
    mcp.save(tmp_path/'building.json',data)
    mcp.save(tmp_path/'out/building.json',dict(spaces=[dict(function='unknown.general',sections=[
        dict(z=3,height=3,outline=dict(outer=[[0,0],[10,0],[10,8],[0,8]]))])]))
    assert policy.fill_unknown(tmp_path)
    plan=mcp.load(tmp_path/'building.json')['plans']['r']
    assert plan['rooms']=={'推断余区':['void.general','rest']} and plan['core']=='p'
    assert mcp.load(tmp_path/'building.json')['plans']['p']==data['plans']['p']


def test_closeout_message_contains_related_images_with_a_six_image_limit(tmp_path,reader_engine,monkeypatch):
    (tmp_path/'read').mkdir()
    mcp.save(tmp_path/'building.json',dict(levels=[],plans={}))
    Image.new('RGB',(24,24),'white').save(tmp_path/'pic.png')
    result=dict(errors=['geometry'],issues=[],repair_images=[dict(message=str(i),images=['pic.png']) for i in range(9)])
    task=scaffold.repair_message(tmp_path,dict(config=dict(protocol='responses')),result)
    assert sum(p['type']=='input_image' for p in task)==6
    assert (tmp_path/'read/closeout.json').exists()


def test_closeout_uses_existing_plan_zoom(tmp_path,reader_engine):
    P=importlib.import_module('reading_repairs')
    prepared(tmp_path/'run');ws=tmp_path/'run'
    (ws/'read').mkdir()
    (ws/'audit').mkdir()
    profile=reader_engine.configuration(ws)
    mcp.save(ws/'read/resolved.json',dict(skeleton={},ups={'page1':'N'}))
    mcp.save(ws/'audit/scene.json',{})
    mcp.save(ws/'uncertainties.json',[])
    mcp.save(ws/'building.json',dict(levels=[dict(id='G',plan='p',h=3)],plans=dict(p=dict(image='page1',rooms={'主':['office.general','rest']}))))
    message='plans.p.core.梯：边界不成立。改法：核对坐标'
    mcp.save(ws/'audit/result.json',dict(errors=[message]))
    result=P.repair_requests(ws,dict(profile=profile),'closeout',closeout=True)
    assert result['jobs'][0]['images'] and result['jobs'][0]['issue']==message
    assert all((ws/p).is_file() for p in result['jobs'][0]['images'])


def test_guard_checks_world_area_without_relying_on_space_names():
    section=dict(z=0,height=3,outline=dict(outer=[[0,0],[8,0],[8,8],[0,8]]))
    before=dict(spaces=[dict(id='a',function='office.general',sections=[section])])
    after=dict(spaces=[dict(id='b',function='unknown.general',sections=[section])])
    assert '64.000' in guard.coverage_losses(before,after)[0]
    after['spaces'][0]['function']='retail.general'
    assert not guard.coverage_losses(before,after)


def base_run(ws):
    ws.mkdir()
    data=dict(levels=[dict(id='G',h=3,plan='a')],plans=dict(a=dict(outline=[0,0,12,10],rooms={'主':['office.general','rest']})))
    mcp.save(ws/'building.json',data)
    result=mcp.engine(ws,'building.json')
    assert result.returncode==0,result.stderr
    (ws/'read').mkdir()
    mcp.save(ws/'read/state.json',dict(stage='complete'))
    mcp.save(ws/'audit/reading-policy.json',dict(final=True,deferred=[]))
    guard.begin(ws,dict(errors=['plans.a：测试问题'],issues=[]))
    return data


def test_patch_rejection_resume_and_two_rejections_keep_exact_base(tmp_path,reader_engine):
    ws=tmp_path/'run';base=base_run(ws)
    frozen=(ws/'building.json').read_bytes()
    # a is named, so area coverage, rather than template scope, catches this.
    for n in range(2):
        revision=mcp.state(ws)
        result,_=mcp.invoke(ws,'patch',dict(rev=revision['rev'],key=str(n),ops=[
            dict(op='replace',path=['plans','a','rooms','主',0],value='unknown.general')]))
        assert (ws/'building.json').read_bytes()==frozen
        assert mcp.recover(ws)['passed']==(n==1)
        guard.begin(ws,dict(errors=['another issue'],issues=[]))
        assert guard.load(ws/'read/closeout.json')['rejects']==n+1
    assert guard.load(ws/'read/closeout.json')['exhausted']
    assert result['通过'] and mcp.load(ws/'uncertainties.json')
    assert mcp.engine(ws,'out',check=True).returncode==0
    assert not (ws/'out/uncertainties.json').exists()


def test_unnamed_wall_core_window_and_invalid_baseline_exception(tmp_path,reader_engine):
    ws=tmp_path/'run';base=base_run(ws)
    base['plans']['other']=dict(outline=[0,0,3,3],core={'梯':['stair.general',0,0,1,2]},
                                rooms={'房':['office.general',1,0,3,3]})
    base['facades']={'S':[dict(window=[1,2],**{'from':0,'to':2,'width':1,'pitch':2})]}
    mcp.save(ws/'read/closeout-base/building.json',base)
    draft=deepcopy(base);draft['plans']['other'].pop('core');draft['plans']['other']['rooms']={};draft['facades']={}
    errors=guard.check(ws,draft)
    assert any('core' in e for e in errors) and any('房间墙' in e for e in errors) and any('窗' in e for e in errors)
    inherited=deepcopy(base);inherited['plans']['copy']={'$ref':'other'}
    altered=deepcopy(inherited);altered['plans']['other'].pop('core')
    assert any('copy' in e and 'core' in e for e in guard.declaration_losses(inherited,altered,{'other','a'}))
    state=guard.load(ws/'read/closeout.json');state['valid']=False;mcp.save(ws/'read/closeout.json',state)
    assert guard.check(ws,draft)==[]


def test_edit_has_no_closeout_guard_and_deferred_notes_do_not_block(tmp_path,reader_engine):
    ws=tmp_path/'run';base_run(ws)
    (ws/'read/closeout.json').unlink()
    policy=importlib.import_module('reading_policy')
    note=dict(code='missing_core',kind='visual',message='plans.a：请核梯位。改法：照图补 core',plan='a',status='review')
    mcp.save(ws/'audit/reading-policy.json',dict(final=True,deferred=[note]))
    revision=mcp.state(ws)
    result,_=mcp.invoke(ws,'patch',dict(rev=revision['rev'],key='edit',ops=[dict(op='replace',path=['levels',0,'h'],value=4)]))
    assert result['通过'] and mcp.load(ws/'building.json')['levels'][0]['h']==4
    assert mcp.engine(ws,'out',check=True).returncode==0
    assert any('待核对' in n for n in mcp.load(ws/'audit/result.json')['review'])


def test_count_error_stays_hard_but_does_not_disable_area_guard_or_prevent_fix(tmp_path,reader_engine):
    from tests.test_scaffold import draft,ONE
    ws=tmp_path/'run';ws.mkdir()
    assert mcp.engine(ws,'intake','--text=一层').returncode==0
    mcp.save(ws/'building.json',draft())
    assert mcp.engine(ws,'building.json').returncode==1
    audit=mcp.load(ws/'audit/result.json')
    assert audit['kernel_ok'] and not audit['published'] and audit['errors']
    guard.begin(ws,dict(errors=audit['errors'],issues=[]))
    assert guard.load(ws/'read/closeout.json')['valid']
    revision=mcp.state(ws)
    value,_=mcp.invoke(ws,'patch',dict(rev=revision['rev'],key='bad',ops=[dict(
        op='replace',path=['plans','a','rooms'],value='unknown.general')]))
    assert not value['通过'] and '底线退回' in value['必须改'][0]
    assert mcp.load(ws/'building.json')['plans']['a']['rooms']=='office.general'
    value,images=mcp.invoke(ws,'patch',dict(rev=mcp.state(ws)['rev'],key='count-fix',ops=[ONE]))
    assert value['通过'] and mcp.engine(ws,'out',check=True).returncode==0
    # Nothing left to fix: the reply ends the session instead of inviting another look.
    assert '直接结束' in value['说明'] and '请看一眼' not in value and '叠图' not in value and not images


def test_closing_reply_names_units_that_still_do_not_match(tmp_path,reader_engine):
    ws=tmp_path/'run';base_run(ws);real=mcp.build
    def build(run,revision):
        real(run,revision);audit=mcp.load(run/'audit/result.json');audit['unit_mismatch']=['F8 差 +4'];mcp.save(run/'audit/result.json',audit)
    patch=lambda n:mcp.invoke(ws,'patch',dict(rev=mcp.state(ws)['rev'],key=str(n),ops=[dict(op='replace',path=['levels',0,'h'],value=n)]))
    with pytest.MonkeyPatch.context() as m:
        m.setattr(mcp,'build',build);value,images=patch(4)
    assert value['通过'] and value['单元数还没对上']==['F8 差 +4'] and len(images)==len(mcp.state(ws)['feedback']['叠图'])
    value,images=patch(5);assert '直接结束' in value['说明'] and '单元数还没对上' not in value


def test_check_sees_all_pending_items_first_with_pictures(tmp_path,monkeypatch):
    parent=tmp_path/'parent';run=tmp_path/'check';(parent/'audit').mkdir(parents=True);(run/'pack').mkdir(parents=True)
    pending=[dict(path='plans.p',reason='照放大图核对楼梯，再补 core',status='待核对')]
    mcp.save(parent/'uncertainties.json',pending)
    mcp.save(parent/'revision.json',dict(rev=1,passed=True,keys={},feedback={'请看一眼':['普通提醒']}))
    mcp.save(parent/'audit/result.json',dict(review=['普通事项']*20))
    mcp.save(run/'pack/intake.json',dict(said=[]))
    mcp.save(run/'building.json',dict(plans={}))
    image=tmp_path/'pic.png';Image.new('RGB',(10,10),'white').save(image)
    def pictures(parent,out):
        out.mkdir();(out/'facts.md').write_text('合成事实',encoding='utf8')
        return [('合成对照图',image)]
    monkeypatch.setattr(scaffold,'review_images',pictures)
    task,images=scaffold.check_context(run,parent)
    assert len(images)==1 and task.startswith('先对照本次图片')
    assert task.index(pending[0]['reason'])<task.index('普通提醒')


def test_closing_patch_answers_through_the_real_tool_server(tmp_path,reader_engine):
    """In its own process, standard input is already being read when the closing check first needs geometry."""
    import asyncio,sys
    from pathlib import Path
    from mcp import ClientSession,StdioServerParameters
    from mcp.client.stdio import stdio_client
    ws=tmp_path/'run';base_run(ws)
    (ws/'pack').mkdir(exist_ok=True);mcp.save(ws/'pack/pack.json',dict(drawings=[],inputs=[]))
    server=StdioServerParameters(command=sys.executable,args=['-B','-X','utf8','-m','scripts.tool_scripts.scaffold_mcp','serve','--run',str(ws)],
                                 cwd=str(Path(__file__).resolve().parents[1]))
    async def call():
        async with stdio_client(server) as streams, ClientSession(*streams) as session:
            await session.initialize()
            (ws/'pack/pack.json').unlink()  # only the start-up check wants one; this draft has no drawings
            args=dict(rev=mcp.state(ws)['rev'],key='height',ops=[dict(op='replace',path=['levels',0,'h'],value=4)])
            return await asyncio.wait_for(session.call_tool('patch',args),45)
    reply=asyncio.run(call())
    assert not reply.isError and reply.structuredContent['通过']
