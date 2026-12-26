import importlib
import pytest
from tests.test_reading_next import reader_engine


@pytest.mark.parametrize('use',['stair.general','service.toilet','plant.general','shaft.lift'])
def test_special_rest_needs_location(reader_engine,use):
    M=importlib.import_module('merge')
    v=M.plan_answer(dict(major_use='office.general',plan=dict(rooms={'特殊':[use,'rest']})),dict(blocks=[]))
    assert not v['plan']['rooms'] and v['pending_entries'][0]['role']==use
    v=M.plan_answer(dict(major_use=use,plan=dict(rooms={'主要':[use,'rest']})),dict(blocks=[]))
    assert v['plan']['rooms']['主要']==[use,'rest']


@pytest.mark.parametrize('name,tokens',[('电梯厅(11)',['11']),('走廊[25,26,28,30,32]',['25','26','28','30','32']),('男/女厕[29,31]',['29','31']),('中部公共走道6、9、11、12、15、17段',['6','9','11','12','15','17']),('3块',['3']),('GODOWN NO.1',[]),('LIFT 2',[]),('1/F',[]),('厅(999)',[])])
def test_only_explicit_block_numbers(reader_engine,name,tokens):
    E=importlib.import_module('reading_entries')
    assert E.named_blocks(name,dict(blocks=[dict(id=str(i))for i in range(1,40)]))==tokens


def test_patch_only_fills_missing_and_rejects_conflicting_claims(reader_engine):
    M=importlib.import_module('merge');E=importlib.import_module('reading_entries');drawing=dict(blocks=[dict(id='1'),dict(id='2')])
    value=M.plan_answer(dict(major_use='office.general',plan=dict(use={'1':'office.general'},rooms={'厅':['circulation.lobby'],'好房':['office.general',0,0,2,2]})),drawing)
    answer=dict(rooms={'厅':dict(role='circulation.lobby',blocks=['1']),'好房':['parking.general',0,0,9,9]},use={'1':'parking.general'})
    result=E.apply(value,answer,drawing)
    assert result['plan']==value['plan'] and result['pending_entries']
    answer['rooms']['厅']=['circulation.lobby',3,0,4,2]
    result=E.apply(value,answer,drawing)
    assert result['plan']['rooms']['好房']==value['plan']['rooms']['好房'] and result['plan']['rooms']['厅']==answer['rooms']['厅']
    assert not result['pending_entries']
    assert E.apply(value,{'rooms':[]},drawing)['pending_entries']


def test_one_short_question_per_drawing_and_bad_reply_is_final(tmp_path,reader_engine):
    from tests.test_reading_next import prepared
    from scripts.tool_scripts import scaffold_mcp as mcp
    import json
    M=importlib.import_module('merge');E=importlib.import_module('reading_entries')
    ws=tmp_path/'run';prepared(ws);(ws/'read/answers').mkdir(parents=True)
    state=dict(profile=reader_engine.configuration(ws));mcp.save(ws/'read/state.json',state)
    value=lambda name:M.plan_answer(dict(major_use='office.general',plan=dict(rooms={name:['circulation.lobby']})),dict(blocks=[]))
    rows=[dict(job=dict(kind='plan',target='page1',variant=i,text='原题',images=['pack/page1-1.jpg']),value=value('厅'+str(i)))for i in range(2)]
    _,missing=E.collect(ws,state,rows)
    assert len(missing)==1
    path=ws/'read/beat2-entries.json';frozen=path.read_bytes();job=mcp.load(path)['jobs'][0]
    assert len(job['entries'])==2 and 'major_use' not in job['text']
    mcp.save(ws/'read/answers'/(job['id']+'.json'),dict(text='{bad'))
    output,missing=E.collect(ws,state,rows)
    assert not missing and all(r['value']['entry_issues'] for r in output)
    assert path.read_bytes()==frozen


def test_name_block_conflict_is_not_adopted_and_small_faults_do_not_ask(reader_engine):
    M=importlib.import_module('merge');drawing=dict(blocks=[dict(id='1')])
    v=M.plan_answer(dict(major_use='office.general',plan=dict(use={'1':'office.general'},rooms={'厕[1]':['service.toilet','rest']})),drawing)
    assert not v['plan']['rooms'] and v['pending_entries']
    v=M.plan_answer(dict(major_use='office.general',plan=dict(drop=['999'],join=[['999']],use={'1':'office.general'},
        rooms={'甲':dict(role='office.general',blocks=['1']),'乙':dict(role='office.general',blocks=['1'])})),drawing)
    assert not v.get('pending_entries')


def test_removing_special_rest_does_not_promote_conflicting_lobby_to_whole_floor(reader_engine):
    M=importlib.import_module('merge')
    v=M.plan_answer(dict(major_use='industrial.general',plan=dict(rooms={
        '厅':['circulation.lobby','rest'],'厕':['service.toilet','rest']})),dict(blocks=[]))
    assert not v['plan']['rooms']
    assert {i['name'] for i in v['pending_entries']}=={'厅','厕'}
