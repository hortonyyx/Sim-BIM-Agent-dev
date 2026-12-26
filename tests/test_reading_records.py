"""Synthetic wording, declaration records, localized repairs and crash boundaries."""
import importlib
import json
import re
from pathlib import Path
import pytest
from scripts.tool_scripts import scaffold_mcp as mcp
from tests.test_reading_next import reader_engine,prepared,answer,jobs,drive


def setup_words(run,text):
    prepared(run);pk=mcp.load(run/'pack/pack.json')
    pk['said']=[dict(id='Q1',text=text)];pk['notes']=[text,'附件说明'];pk['captions']={'page1':'某某图.png'}
    mcp.save(run/'pack/pack.json',pk);mcp.save(run/'pack/intake.json',dict(said=pk['said']))
    return pk


def test_wording_is_quoted_only_when_it_says_something_to_build_by(tmp_path,reader_engine):
    run=tmp_path/'run';text=' 三楼是停车场\n一共 12 层\n某某图是 4 至 10 楼标准层。'+('原话完整保留。'*1000)
    setup_words(run,text);first=reader_engine.next_step(run)
    for q in first['questions']:
        kind=jobs(run)[q['id']]['kind'];held=text in q['text'] or json.dumps(text,ensure_ascii=False)[1:-1] in q['text']
        assert held==(kind in ('building_use','orientation','user_summary'))
        if kind=='facts':assert '某某图.png' in q['text']
    R=importlib.import_module('readers');kinds=mcp.load(run/'read/state.json')['profile']['user_words']['kinds']
    ask=lambda kind:R.emit(run,dict(kind=kind,target='synthetic',variant=0,text='题目',images=[]))
    for items,quoted in (([dict(say='某某大厦',kind='name')],False),([dict(say='一共12层',kind='want')],True)):
        mcp.save(run/'read/resolved.json',dict(user_items=items))
        for kind in kinds:
            job=ask(kind)
            assert (text in job['text'])==quoted and ('要求：一共12层' in job['text'])==quoted
            assert R.emit(run,job)['text']==job['text']
        for kind in ('core','align_choice'):assert ask(kind)['text']=='题目'


def test_no_said_and_generic_said(tmp_path,reader_engine):
    E=importlib.import_module('reading_records')
    run=tmp_path/'none';prepared(run);reader_engine.next_step(run)
    assert all(j['kind']!='user_summary' for j in jobs(run).values())
    generic='按这些资料建出来，给仿真用';pk=setup_words(tmp_path/'generic',generic)
    assert E.summary(dict(items=[dict(say=generic,kind='want',from_='Q1',**{'from':'Q1'})]),pk)['items']==[]
    assert E.records(pk,dict(user_items=[],facts={}),[],{})['facts']==[]
    assert E.generic('请根据附件资料把整栋建筑建模，用于仿真')


def test_summary_binding_overrides_picture_scope_and_votes(tmp_path,reader_engine):
    run=tmp_path/'run';pk=setup_words(run,'某某图.png 是 4 至 10 楼标准层')
    E=importlib.import_module('reading_records');C=importlib.import_module('reading_common')
    summary=E.summary(dict(items=[dict(say='某某图.png 对应4至10楼',kind='fact',**{'from':'Q1'})],bindings=[dict(file='某某图.png',levels='F4-F10',**{'from':'Q1'})]),pk)
    resolved=dict(facts={'page1':dict(scope_ids='G')},user_bindings=summary['bindings'])
    assert C.scope_map(pk,resolved)['page1']=='F4,F5,F6,F7,F8,F9,F10'
    # Exercise assembly with a conflicting model binding.
    (run/'pack/pack.md').write_text('{"levels":[{"id":"G-F10","h":3,"plan":"base"}]}',encoding='utf8')
    first=reader_engine.next_step(run);answer(run,first)
    summary_job=next(j for j in jobs(run).values() if j['kind']=='user_summary')
    mcp.save(run/'read/answers'/(summary_job['id']+'.json'),dict(text=json.dumps(dict(items=[dict(say='对应楼层',kind='fact',**{'from':'Q1'})],bindings=[dict(file='某某图.png',levels='F4-F10',**{'from':'Q1'})])),error=None))
    second=reader_engine.next_step(run);answer(run,second)
    V=importlib.import_module('reading_votes');A=importlib.import_module('reading_assembly');state=mcp.load(run/'read/state.json')
    rows,pending=V.collect_valid(run,state,'beat2');assert not pending
    for row in rows:
        if row['job']['kind']=='level_choice':row['value']['bindings']=[dict(image='page1',levels='F1')]
    data=A.assemble(run,state,rows)
    assert all(l['plan']=='p_page1' for l in data['levels'] if l['id'] in {f'F{i}'for i in range(4,11)})


def test_user_requirement_check_survives_landing_and_handoff(tmp_path,reader_engine):
    from src.agent import scaffold
    run=tmp_path/'run';pk=setup_words(run,'要求一共12层')
    E=importlib.import_module('reading_records')
    summary=E.summary(dict(items=[dict(say='要求12层',kind='want',check=dict(floors=12),**{'from':'Q1'})]),pk)
    records=E.records(pk,dict(user_items=summary['items'],facts={}),[],{})
    (run/'read').mkdir()
    mcp.save(run/'building.json',dict(levels=[dict(id='G-F10',h=3,plan='p')],plans={'p':dict(outline=[0,0,10,8],rooms='office.general')},**records))
    importlib.import_module('reading_landing').land(run,{})
    audit=mcp.load(run/'audit/result.json');assert audit['errors']
    assert any('12' in str(e) for e in audit['errors'])
    assert mcp.load(run/'building.json')['facts'][0]['want'] is True
    task=scaffold.repair_message(run,dict(config=dict(protocol='responses')),dict(errors=audit['errors']))
    assert '要求12层' in str(task) and 'floors' in str(task)
    data=mcp.load(run/'building.json');data['levels'][0]['id']='G-F11';mcp.save(run/'building.json',data)
    importlib.import_module('reading_landing').land(run,{})
    assert not mcp.load(run/'audit/result.json')['errors']
    assert '要求12层' in '\n'.join(p.read_text('utf-8-sig') for p in (run/'out').glob('*.json'))


def test_printed_words_stay_and_internal_names_go(reader_engine):
    E=importlib.import_module('reading_records');profile=dict(vocabulary={'office.general':'办公'})
    text=E.human('平面标注“OFFICE UNIT”与L.W.，见 read/beat2.json，page2+1 的 major_use 为 office.general，F4-F13、G层和RF',profile)
    assert 'OFFICE UNIT' in text and 'L.W.' in text and '4 至 13 楼' in text and '首层' in text and '屋顶' in text and '办公' in text
    assert not re.search(r'read/|json|page2|major_use',text)


def test_human_records_dedupe_conflicts_and_guesses(tmp_path,reader_engine):
    E=importlib.import_module('reading_records');pk=setup_words(tmp_path/'run','要求12层')
    resolved=dict(user_items=[dict(say='要求12层',kind='want',want=True,check=dict(floors=12),**{'from':'Q1'})],
        facts={'page1':dict(facts=[dict(text='层高3米',kind='height',value=3)]*20)},building_use=dict(major_use='office.general',evidence=['图上用途文字']),missing_segments=[dict(id='a',levels=['F5','F12'])])
    row=dict(job=dict(kind='missing_use',target='a'),value=dict(major_use='office.general',inherit='page1',visible_reason='邻层 read/beat2.json p_page1 major_use',uncertain=['原话：层数与要求不同']))
    data=E.records(pk,resolved,[row,row],dict(vocabulary={'office.general':'办公'}))
    assert len(data['facts'])==2 and data['conflicts'][0]['facts']==[0]
    assert len(data['guesses'])==len(set(data['guesses']))
    assert not re.search(r'read/|\.json|_|page\d|\w\.general', '\n'.join(data['guesses']))
    assert '5 至 12 楼' in '\n'.join(data['guesses'])


def test_guess_is_not_a_checked_fact_and_missing_wording_stays_on_record(tmp_path,reader_engine):
    E=importlib.import_module('reading_records');pk=setup_words(tmp_path/'run','大概有停车场')
    result=E.summary(dict(items=[dict(say='大概有停车场',kind='guess',check=dict(parking=20),**{'from':'Q1'})]),pk)
    assert 'check' not in result['items'][0]
    data=E.records(pk,dict(user_items=result['items']),[],{})
    assert data['facts']==[] and any('大概有停车场' in x for x in data['guesses'])
    assert E.summary(dict(items=[]),pk)['items']==[dict(say='大概有停车场',kind='name',**{'from':'Q1'})]


def test_later_user_binding_wins_even_when_reply_order_is_reversed(tmp_path,reader_engine):
    E=importlib.import_module('reading_records');pk=setup_words(tmp_path/'run','第一图是4至10楼')
    pk['said'].append(dict(id='Q2',text='改为第二图对应4至10楼'))
    pk['drawings'].append(dict(pk['drawings'][0],id='page2',image='page2',file='page2.webp'))
    pk['captions']['page2']='第二图.png'
    v=E.summary(dict(items=[dict(say='第一图原对应4至10楼',kind='fact',**{'from':'Q1'}),dict(say='改用第二图',kind='want',**{'from':'Q2'})],bindings=[dict(file='第二图.png',levels='F4-F10',**{'from':'Q2'}),dict(file='某某图.png',levels='F4-F10',**{'from':'Q1'})]),pk)
    assert set(v['bindings'])=={'page2'}


def test_drop_remove_primary_use_and_conflicts(tmp_path,reader_engine):
    P=importlib.import_module('reading_repairs');M=importlib.import_module('merge');A=importlib.import_module('reading_assembly')
    plan=dict(draft='unknown.general',use={'1':'unknown.general','2':'parking.general'},rooms={'a':['unknown.general','rest'],'b':['plant.general',0,0,1,1]},drop=['1','3'])
    patch=A.major_use_override(plan,'unknown.general','office.general')
    assert patch['draft']=='office.general' and patch['use']=={'1':'office.general'} and 'b' not in patch['rooms']
    value=M.acknowledge_candidate_uses(dict(plans={'p':dict(use={'1':'office.general'},rooms={'x':['office.general','rest']})}),dict(plan_key='p',primary_uses_draft=True))
    assert value['plans']['p']['draft']=='office.general'
    data,conflicts=P.merge_repairs(dict(plans={'p':plan}),[value]);assert data['plans']['p']['drop']==['3']
    data,conflicts=P.merge_repairs(dict(plans={'p':plan}),[dict(plans={'p':dict(drop_add=['1'])}),dict(plans={'p':dict(drop_remove=['1'])})])
    assert conflicts and data['plans']['p']['drop']==['1','3']


def test_manifest_committed_before_state_resume(tmp_path,reader_engine):
    run=tmp_path/'run';prepared(run);answer(run,reader_engine.next_step(run));second=reader_engine.next_step(run)
    state=mcp.load(run/'read/state.json');state['stage']='beat1';mcp.save(run/'read/state.json',state)
    assert reader_engine.next_step(run)==second
    assert mcp.load(run/'read/state.json')['stage']=='beat2'


def test_template_primary_use_one_question_and_repair_conflict_persists(tmp_path,reader_engine):
    run=tmp_path/'run';prepared(run)
    for folder in ('read','audit','out'): (run/folder).mkdir()
    (run/'read/assets').mkdir()
    state=dict(profile=reader_engine.configuration(run));mcp.save(run/'read/state.json',state)
    data=dict(levels=[dict(id='G',h=3,plan='p')],plans={'p':dict(image='page1',up='N',draft='unknown.general',rooms={'a':['unknown.general','rest']})},facts=[])
    mcp.save(run/'building.json',data);mcp.save(run/'audit/result.json',dict(errors=[]));mcp.save(run/'audit/scene.json',{})
    mcp.save(run/'uncertainties.json',[]);mcp.save(run/'read/resolved.json',dict(ups={'page1':'N'}));mcp.save(run/'read/final-skeleton.json',{})
    mcp.save(run/'out/building.json',dict(spaces=[dict(name=str(i),function='unknown.general',sections=[dict(z=0,height=3,outline=dict(outer=[[0,0],[10,0],[10,8],[0,8]]))]) for i in range(20)]))
    P=importlib.import_module('reading_repairs');manifest=P.repair_requests(run,state,1)
    primary=[j for j in manifest['jobs']if j['kind']=='repair']
    assert len(primary)==1 and primary[0]['primary_uses_draft']
    rows=[dict(job=dict(plan_key='p'),value=dict(plans={'p':dict(rooms={'a':[role,'rest']})}))for role in ('office.general','industrial.general')]
    P.apply_repairs(run,1,rows=rows)
    assert mcp.load(run/'read/repair1-conflicts.json')
    assert mcp.load(run/'uncertainties.json') and mcp.load(run/'building.json')['conflicts']


def test_undescribed_area_is_one_question_and_its_answers_never_stop_the_round(reader_engine):
    P=importlib.import_module('reading_repairs')
    block=lambda n:'用途未定大块 '+json.dumps(dict(name=f'未知 {n}',section=dict(z=0,height=3,outline=dict(outer=[[0,0],[n*10,0],[n*10,9]]))),ensure_ascii=False)
    levels=[dict(id='G',h=3,plan='p')];whole='plans.p：G 有 90㎡（91%）没写用途，最大一块在楼轴 X 0–9、Y 1–9。'
    drawn=dict(levels=levels,plans={'p':dict(image='page1',rooms={})});blank=dict(levels=levels,plans={'p':dict(core='q',rooms={}),'q':dict(image='page1')})
    assert P.one_question_per_gap(drawn,[whole,block(1)])==[whole]
    assert P.one_question_per_gap(blank,[whole,block(1)])==[block(1)]
    assert P.one_question_per_gap(drawn,[whole,block(2),block(1)])==[block(2),block(1)]
    assert P.one_question_per_gap(drawn,[whole])==[whole]
    answer=lambda name,role:dict(plans={'p':dict(rooms={name:[role,'rest']})})
    merged=lambda rooms,*values:P.merge_repairs(dict(plans={'p':dict(rooms=rooms)}),list(values))
    data,conflicts=merged({'甲':['office.general','rest'],'乙':['plant.general',0,0,1,1]},answer('余下','retail.general'))
    assert data['plans']['p']['rooms']=={'乙':['plant.general',0,0,1,1],'余':['retail.general','rest']} and not conflicts
    data,conflicts=merged({'未知':['unknown.general','rest']},answer('余','parking.general'),answer('商铺','retail.general'))
    assert data['plans']['p']['rooms']=={'余':['parking.general','rest']} and conflicts
    data,conflicts=merged({'余':['office.general','rest']},answer('余','parking.general'),answer('商铺','retail.general'))
    assert data['plans']['p']['rooms']=={'余':['office.general','rest']} and conflicts
    data,conflicts=P.merge_repairs(dict(plans={'p':dict(rooms='office.general')}),[dict(plans={'p':dict(rooms={'机房':['plant.general',0,0,1,1]})})])
    assert data['plans']['p']['rooms']=={'余':['office.general','rest'],'机房':['plant.general',0,0,1,1]}


def test_follow_up_answer_replaces_the_undecided_note(reader_engine):
    E=importlib.import_module('reading_records');profile=dict(vocabulary={'parking.general':'停车','office.general':'办公'})
    note=lambda levels,use='unknown.general',plan='',why='缺图':dict(levels=levels,plan=plan,use=use,why=why)
    data=dict(levels=[dict(id=k,plan='t'+k[1:]) for k in ('F2','F3','F4','F5')],guesses=['主体用途按办公处理'],
        plans=dict(t2=dict(rooms={'余':['parking.general','rest']}),t3=dict(draft='office.general'),t4={'$ref':'t3'},t5=dict(rooms={'余':['unknown.general','rest']})))
    resolved=dict(floor_notes=[note(['F2','F3']),note(['F4'],plan='a.png',why='窗带相同'),note(['F5'])])
    data['guesses']+=E.floor_notes(resolved['floor_notes'],data['levels'],profile)
    assert data['guesses'][1:]==['2 至 3 楼 没有平面图，用途未能确定。依据：缺图','4 楼 没有平面图，沿用 a.png 的平面，用途未能确定。依据：窗带相同','5 楼 没有平面图，用途未能确定。依据：缺图']
    rows=[dict(job=dict(plan_key=k),value=dict(evidence=f'F{k[1]} 立面为通风带。其余略')) for k in ('t2','t3','t5')]
    E.repair_guesses(data,rows,resolved,profile)
    # A later patch that leaves the use alone also leaves its reason alone.
    E.repair_guesses(data,[dict(job=dict(plan_key='t2'),value=dict(evidence='补一段走廊边界'))],resolved,profile)
    assert data['guesses']==['主体用途按办公处理','2 楼 没有平面图，按停车处理。依据：2 楼 立面为通风带','3 楼 没有平面图，按办公处理。依据：3 楼 立面为通风带',
        '4 楼 没有平面图，沿用 a.png 的平面，按办公处理。依据：窗带相同','5 楼 没有平面图，用途未能确定。依据：缺图']


def test_internal_names_inside_chinese_text_are_replaced(reader_engine):
    E=importlib.import_module('reading_records')
    assert E.human('参考平面page2+1的高度内，见p_page2_1与G/F图',{})=='参考平面所附平面图的高度内，见与首层图'
    assert E.human('office-plan.jpg 图上写明：3m NBA',{})=='office-plan.jpg 图上写明：3m NBA'


def test_neighbouring_floors_treated_alike_share_one_line(reader_engine):
    E=importlib.import_module('reading_records');levels=[dict(id='G'),dict(id='F1-F9'),dict(id='RF')]
    note=lambda levels,use,why:dict(levels=levels,plan='标准层.png' if use=='office.general' else '',use=use,why=why)
    notes=[note(['F7','F8','F9'],'office.general','丙'),note(['F2','F3'],'office.general','甲'),note(['F4','F5'],'office.general','乙'),note(['F1'],'parking.general','丁')]
    assert E.floor_notes(notes,levels,dict(vocabulary={'office.general':'办公','parking.general':'停车'}))==[
        '1 楼 没有平面图，按停车处理。依据：丁','2 至 5 楼 没有平面图，沿用 标准层.png 的平面，按办公处理。依据：甲','7 至 9 楼 没有平面图，沿用 标准层.png 的平面，按办公处理。依据：丙']


def test_boxes_off_the_sheet_are_refused_once_then_dropped(tmp_path,reader_engine):
    prepared(tmp_path/'run');drawing=mcp.load(tmp_path/'run/pack/pack.json')['drawings'][0]
    V=importlib.import_module('reading_votes')
    plan=lambda:dict(rooms={'走廊':['circulation.general',40,10,60,70],'机房':['plant.general',0,0,11,2],'余':['office.general','rest']})
    with pytest.raises(ValueError,match='米格.*0–10.*0–8'):V.off_sheet(plan(),drawing,False)
    value=plan();notes=V.off_sheet(value,drawing,True)
    assert list(value['rooms'])==['机房','余'] and '走廊' in notes[0]
    row=dict(job=dict(kind='plan',target='page1'),value=dict(mode='open',plan=plan(),uncertain='厅的边界不清'))
    V.validate(row,dict(drawings=[drawing]),last=True)
    assert '走廊' not in row['value']['plan']['rooms'] and row['value']['uncertain'][0]=='厅的边界不清' and any(v['name']=='走廊' for v in row['value']['pending_entries'])


def test_a_drawn_floor_missing_from_the_table_is_asked_once_and_noted(tmp_path,reader_engine):
    run=tmp_path/'run';prepared(run);asked=[]
    for _ in range(12):
        reply=reader_engine.next_step(run)
        if reply['done']:break
        answer(run,reply)
        for q in reply['questions']:
            if jobs(run)[q['id']]['kind']=='facts':
                mcp.save(run/'read/answers'/(q['id']+'.json'),dict(text=json.dumps(dict(facts=[],scope_ids='F3')),usage={},seconds=.01,error=None))
            if '有平面图的楼层在层表里没有：F3' in q['text']:asked.append(q['id'])
    assert reply['done'] and len(asked)==3
    guesses=mcp.load(run/'building.json')['guesses']
    assert any('3 楼 的平面' in text and '请核对层数' in text for text in guesses)
    V=importlib.import_module('reading_votes');table=[dict(choice='A',levels=[dict(id='G'),dict(id='F1-F3'),dict(id='M')])]
    assert V.absent_floors(dict(choice='A',remove=['F2']),table,['F1','F2','F4','M1'])==['F2','F4']
    assert V.absent_floors(dict(choice='A',add=[dict(id='F4',h=3)]),table,['F4'])==[]


def test_floor_runs_read_as_ranges(reader_engine):
    E=importlib.import_module('reading_records')
    assert E.floors_text(['G','F3','F4','F5','F7','RF'])=='G、F3-F5、F7、RF'
    assert E.human(E.floors_text(['F3','F4','F5','F7']),{})=='3 至 5 楼、7 楼'


def test_floors_repeating_a_plan_share_its_question(reader_engine):
    P=importlib.import_module('reading_repairs')
    plans=dict(p=dict(image='page1',rooms={'余':['office.general','rest']}),a={'$ref':'p','inferred':True},b={'$ref':'p','outline':[0,0,9,9]},
               c={'$ref':'p','use':{'3':'plant.general'}},d={'$ref':'p','use':{'3':'plant.general'}},e=dict(rooms={'余':['unknown.general','rest']}))
    assert [P.holder(plans,k) for k in 'abcde']==['p','p','c','c','e']
    data=dict(plans=plans,levels=[dict(id=f'F{n}',plan=k,h=3) for n,k in enumerate('abcde',1)])
    block=lambda floor:'用途未定大块 '+json.dumps(dict(name=f'F{floor} 未知 1',section=dict(z=3*(floor-1),height=3,outline=dict(outer=[[0,0],[5,0],[5,5]],holes=[]))),ensure_ascii=False)
    assert [P.issue_plan(data,block(n)) for n in (1,2,3,4,5)]==['p','p','c','c','e']
    assert P.issue_plan(data,'plans.b：F3 有 90㎡ 没写用途')=='p' and P.issue_plan(data,'层表有间隙') is None


def test_floor_words_and_unreadable_pairings(reader_engine):
    E=importlib.import_module('reading_records')
    assert [E.floor_words(t) for t in ('地面层','天台','19至20楼','地下二层','首层平面','某处')]==[['G'],['RF'],['F19','F20'],['B2'],['G'],[]]
    pk=dict(said=[dict(id='Q1',text='a.png 是地面层平面，b.png 是附图')],captions={'i1':'a.png','i2':'b.png'},
            drawings=[dict(id='page1',image='i1',file='page1.png'),dict(id='page2',image='i2',file='page2.png')])
    value=dict(items=[dict(say='a.png 是地面层平面，b.png 是附图',kind='name',check={},**{'from':'Q1'})],
               bindings=[dict(file='a.png',levels='地面层',**{'from':'Q1'}),dict(file='b.png',levels='附图',**{'from':'Q1'}),dict(file='c.png',levels='F1',**{'from':'Q1'})])
    assert E.summary(value,pk)['bindings']=={'page1':'G'}
    assert E.generic('给仿真用。') and not E.generic('给仿真用，停车场要写通风')


def test_confirmed_stair_behind_an_older_box_gets_its_own(reader_engine):
    P=importlib.import_module('reading_repairs')
    drawing=dict(id='page1',image='page1',file='page1.webp',size=[100,80],bbox_px=[0,0,100,80],rails=[],
        candidates=[dict(rotation=0,affine=[[.1,0,0],[0,-.1,8]],shell_m=[[0,0],[10,0],[10,8],[0,8]],fit=1,walls=[])],
        blocks=[dict(id='b',outer=[[10,10],[40,10],[40,30],[10,30]])])
    data=dict(plans=dict(p=dict(image='page1',core={'旧':['stair.general',4,5,6,7]})));job=dict(plan_key='p',candidate_ids=['b'],overlapping=True)
    answered=lambda role:dict(plans=dict(p=dict(use=dict(b=role))))
    role,*box=P.confirmed_cores(answered('stair.general'),job,data,dict(drawings=[drawing]))['plans']['p']['core']['楼梯b']
    assert role=='stair.general' and box==pytest.approx([1,5,4,7],abs=.05)
    assert 'core' not in P.confirmed_cores(answered('storage.general'),job,data,dict(drawings=[drawing]))['plans']['p']
    assert 'core' not in P.confirmed_cores(answered('stair.general'),dict(job,overlapping=False),data,dict(drawings=[drawing]))['plans']['p']


def test_the_remainder_in_question_is_tinted_on_the_drawing(tmp_path,reader_engine):
    P=importlib.import_module('reading_repairs');prepared(tmp_path/'run');drawing=mcp.load(tmp_path/'run/pack/pack.json')['drawings'][0]
    out=dict(spaces=[dict(function='office.general',sections=[dict(outline=dict(outer=[[0,0],[10,0],[10,8],[0,8]],holes=[]))]),
                     dict(function='circulation.general',sections=[dict(outline=dict(outer=[[0,0],[6,0],[6,8],[0,8]],holes=[]))])])
    issue='plans.p：G 有一片 48㎡ 的余区写成了走廊，在楼轴 X 0–6、Y 0–8，最宽处超过 10 米'
    image=P.shaded(tmp_path/'run',out,drawing,drawing['candidates'][0],issue,[0,0,10,8])
    red=lambda at:image.convert('RGB').getpixel((int(image.width*at),int(image.height*.47)))
    assert red(.33)[0]>red(.33)[1]+30 and abs(red(.8)[0]-red(.8)[1])<30
    assert P.shaded(tmp_path/'run',out,drawing,drawing['candidates'][0],'核心筒没画',[0,0,10,8]) is None


def test_a_floor_moved_between_segments_takes_the_nearest_of_its_kind(reader_engine):
    assembly=importlib.import_module('reading_assembly');rows=[dict(id='1',z=[0,4],levels=['G']),dict(id='2',z=[8,12],levels=['F3']),dict(id='3',z=[30,34],levels=['RF'])]
    assert assembly.segment_at_height(rows,2)['id']=='1' and assembly.segment_at_height(rows,7)['id']=='2'
    assert assembly.segment_at_height(rows,29)['id']=='2' and assembly.segment_at_height(rows,28,True)['id']=='3'
    assert assembly.segment_at_height([],2) is None


def test_one_room_written_in_several_ways_reads_the_same(reader_engine):
    M=importlib.import_module('merge');drawing=dict(blocks=[dict(id=str(i)) for i in range(1,13)]+[dict(id='a')])
    plan=M.plan_answer(dict(plan=dict(drop='11、12',join=['6','8'],use={'circulation.lift_lobby':[4,5],'9单':'plant.general',
        'circulation.general':dict(role='circulation.general',blocks=[1,2],merge=True)},
        rooms={'走廊':['circulation.general','6,8'],'仓库':[dict(role='storage.general',blocks=['3/5单'],merge=True)],
               '框':['office.general',[0,0,5,5]],'余':['office.general','rest']})),drawing)['plan']
    assert plan['rooms']=={'走廊':dict(role='circulation.general',blocks=['6','8'],merge=True),'仓库':dict(role='storage.general',blocks=['3'],merge=True),
                           '框':['office.general',0,0,5,5],'余':['office.general','rest'],'circulation.general':dict(role='circulation.general',blocks=['1','2'],merge=True)}
    assert plan['use']=={'4':'circulation.lift_lobby','5':'circulation.lift_lobby','9单':'plant.general'} and plan['join']==[['6','8']]
    assert list(M.blocks.numbers(['25,26','28-30','13?','a电']))==['25','26','28','29','30','13','a']


def test_an_unreadable_entry_is_left_out_without_losing_usable_fields(tmp_path,reader_engine):
    prepared(tmp_path/'run');drawing=mcp.load(tmp_path/'run/pack/pack.json')['drawings'][0]
    V=importlib.import_module('reading_votes')
    row=lambda:dict(job=dict(kind='plan',target='page1'),value=dict(mode='open',plan=dict(use={'甲乙':'office.general'},rooms={'厅':'靠近电梯','余':['office.general','rest']})))
    first=row();V.validate(first,dict(drawings=[drawing]))
    last=row();V.validate(last,dict(drawings=[drawing]),last=True)
    assert list(last['value']['plan']['rooms'])==['余'] and not last['value']['plan']['use']
    assert first['value']==last['value'] and any(n['name']=='厅' for n in last['value']['pending_entries'])


@pytest.mark.parametrize('votes,asked,doubt',[('AAB',0,False),('ABCBB',2,False),('ABCBC',2,True)])
def test_an_undecided_storey_table_is_asked_again_and_never_blocks(tmp_path,reader_engine,votes,asked,doubt):
    run=tmp_path/'run';prepared(run);seen=[]
    for _ in range(12):
        reply=reader_engine.next_step(run)
        if reply['done']:break
        answer(run,reply)
        for q in reply['questions']:
            job=jobs(run).get(q['id']) or next(j for j in mcp.load(run/'read/tables.json')['jobs'] if j['id']==q['id'])
            if job['kind']=='level_choice':
                mcp.save(run/'read/answers'/(q['id']+'.json'),dict(text=json.dumps(dict(choice=votes[job['variant']])),usage={},seconds=.01,error=None));seen.append(q['id'])
    guesses=mcp.load(run/'building.json')['guesses']
    assert len(seen)==3+asked and not any('层表' in e for e in reply['errors']) and any('楼层划分有几种读法' in g for g in guesses)==doubt


def test_a_follow_up_answer_in_the_wrong_field_is_put_right(reader_engine):
    P=importlib.import_module('reading_repairs')
    data=dict(plans=dict(p1=dict(image='page1',core={'梯':['stair.general',0,0,3,6],'电梯':['shaft.lift',3,0,5,2]}),t2={'$ref':'p1'},t9=dict(outline='mesh@30')))
    value=P.in_place(dict(plans=dict(t2=dict(core={'走廊':['circulation.general','rest'],'大井':['shaft.general',0,0,9,9],'新梯':['stair.general',20,0,23,6]}),
                                     t9=dict(core={'房名':['plant.general',1,1,8,8]}))),data,{'plant.general':'设备机房'})
    assert value['plans']['t2']==dict(core={'新梯':['stair.general',20,0,23,6]},rooms={'走廊':['circulation.general','rest']})
    assert value['plans']['t9']==dict(core={},rooms={'设备机房 补':['plant.general',1,1,8,8]}) and '大井' in value['uncertain'][0]


def test_uses_by_block_number_survive_without_a_draft(reader_engine):
    A=importlib.import_module('reading_assembly');drawing=dict(blocks=[dict(id=str(i)) for i in range(1,6)])
    plan=dict(use={'1':'parking.general','2':'parking.general','3':'plant.general','4':'retail.general'},join=[['1','2']],rooms={'余':['retail.general','rest'],'厅':dict(role='circulation.lobby',blocks=['4'])})
    A.settle_blocks(dict(mode='mixed',major_use='retail.general'),plan,drawing)
    assert plan['rooms']['exception_1']==dict(role='parking.general',blocks=['1','2'],merge=True) and 'exception_3' in plan['rooms']
    assert 'exception_4' not in plan['rooms'] and not {'use','draft','join'} & plan.keys()
    bare=dict(use={'1':'parking.general'},rooms={},drop=['5']);A.settle_blocks(dict(mode='mixed',major_use='industrial.general'),bare,drawing)
    assert bare==dict(use={'1':'parking.general'},rooms={},drop=['5'],draft='industrial.general')
    hall=dict(rooms={});A.settle_blocks(dict(mode='open',major_use='office.general'),hall,drawing)
    assert hall['rooms']=={'主要空间':['office.general','rest']}


def test_mode_names_are_not_uses_and_units_fall_back_to_the_main_use(reader_engine):
    M=importlib.import_module('merge');A=importlib.import_module('reading_assembly');drawing=dict(blocks=[dict(id='1'),dict(id='2')])
    value=M.plan_answer(dict(mode='units',major_use='office.general',plan=dict(draft='units',rooms={})),drawing)
    assert 'draft' not in value['plan']
    A.settle_blocks(value,value['plan'],drawing);assert value['plan']['draft']=='office.general'


def test_follow_up_answers_that_cannot_be_applied_leave_the_landed_draft(tmp_path,reader_engine,monkeypatch):
    V=importlib.import_module('reading_votes');bad=lambda:dict(job=dict(kind='repair',target='0',plan_key='t'),value=dict(plans=dict(t=dict(use='lift',draft='units',evidence='x',rooms={'余':['office.general','rest']}))))
    with pytest.raises(ValueError,match='use、draft 写法不对'):V.validate(bad(),dict(drawings=[]))
    last=bad();V.validate(last,dict(drawings=[]),last=True);assert last['value']['plans']['t']==dict(rooms={'余':['office.general','rest']})
    T=importlib.import_module('twobeat');P=importlib.import_module('reading_repairs');run=tmp_path/'run';prepared(run);landed=[]
    monkeypatch.setattr(P,'repair_requests',lambda ws,state,number,closeout=False:dict(jobs=[]) if closeout else (landed.append(mcp.load(ws/'building.json')),mcp.save(ws/f'read/repair{number}.json',dict(jobs=[])),dict(jobs=[1]))[-1])
    monkeypatch.setattr(P,'apply_repairs',lambda ws,number,rows=None:(mcp.save(ws/'building.json',dict(plans='坏')),{}['缺'])[-1])
    audit=T.land
    def land(ws,state):
        audit(ws,state);result=mcp.load(ws/'audit/result.json');mcp.save(ws/'audit/result.json',dict(result,errors=result.get('errors') or ['plans.t：没写用途']))
    monkeypatch.setattr(T,'land',land)
    for _ in range(12):
        reply=reader_engine.next_step(run)
        if reply['done']:break
        answer(run,reply)
    assert reply['done'] and mcp.load(run/'building.json')['plans']==landed[0]['plans'] and '没有用上' in mcp.load(run/'read/state.json')['repair_dropped']


def test_conflicting_remainders_follow_the_main_use_without_inventing_locations(reader_engine):
    M=importlib.import_module('merge');V=importlib.import_module('reading_votes')
    drawing=dict(id='page1+1',image='page1+1',file='a.png',paper=dict(box=[0,0,50,50]),blocks=[dict(id=str(n)) for n in range(1,9)]);walk=['circulation.general','rest'];lobby=['circulation.lift_lobby','rest']
    def plan(**fields):return dict(mode='units',major_use='office.general',plan=dict(dict(draft='office.general',rooms=dict(走廊=walk,电梯厅=lobby)),**fields))
    placed=M.plan_answer(plan(use={'3':'circulation.lift_lobby'}),drawing)['plan'];assert placed['rooms']=={} and placed['use']=={'3':'circulation.lift_lobby'}
    grouped=M.plan_answer(plan(join=[[1,2],[3,4]]),drawing)['plan'];assert grouped['rooms']=={} and grouped['join']==[[1,2],[3,4]]
    named=M.plan_answer(plan(join=[dict(role='电梯厅',blocks=[5])]),drawing)['plan'];assert named['rooms']=={} and named['join']==[[5]]
    listed=M.plan_answer(plan(rooms=[dict(role='circulation.general',blocks=[1,2],merge=True)]),drawing)['plan'];assert listed['rooms']['房间1']['blocks']==['1','2']
    row=lambda:dict(job=dict(kind='plan',target='page1+1'),value=plan())
    first=row();V.validate(first,dict(drawings=[drawing]))
    last=row();V.validate(last,dict(drawings=[drawing]),last=True);assert last['value']['plan']['rooms']=={} and any(v['name']=='电梯厅' for v in last['value']['pending_entries'])
    assert first['value']==last['value']


def test_a_placement_name_still_points_to_its_drawing(reader_engine):
    V=importlib.import_module('reading_votes');pk=dict(drawings=[dict(id='page2+1',image='page2+1',file='b.png')])
    ask=lambda name:dict(job=dict(kind='missing_use',target='12'),value=dict(major_use='office.general',inherit=name,layout='same'))
    for name in ('page2+1','page2+1-1','page2+1:1'):
        row=ask(name);V.validate(row,pk);assert row['value']['inherit']=='page2+1'
    with pytest.raises(ValueError,match='沿用平面'):V.validate(ask('另一张'),pk)
    row=ask('另一张');V.validate(row,pk,last=True);assert 'inherit' not in row['value'] and row['value']['major_use']=='office.general'
