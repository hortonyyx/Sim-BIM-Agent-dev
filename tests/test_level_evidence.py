"""Synthetic levels only; no building records or reference answers."""
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests.test_reading_next import reader_engine, prepared, answer, jobs


@pytest.fixture
def evidence(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'src/agent/decl/engine'))
    return importlib.import_module('level_evidence')


def height(scope, value=3, text='层高 3m', **kw):
    return dict(kind='height', quantity='floor_height', scope_ids=scope, value=value, unit='m', text=text, **kw)


def facts(*rows, sequence=None, scope='G,F1-F3'):
    return {'drawing':dict(facts=list(rows), scope_ids=scope, sequence=sequence or [])}


def raw():
    return [dict(id='G',h=3,z=0),*[dict(id='F'+str(i),h=3) for i in range(1,4)]]


def pack(total=12, bands=3):
    return dict(level_hints=dict(rise=3,z=[0,total],why=['街面','主屋面']),
                storeys=[dict(z=[3,total],bands=bands,kind='窗带')])


def choices():
    return [dict(choice='A',levels=raw()),dict(choice='B',levels=raw()[:-1]),dict(choice='C',levels=raw()[:-2])]


def test_all_printed_auto_despite_top_two_window_rows(evidence):
    f=facts(height('G,F1-F3'), sequence=['B1','G','F1','F2','F3'])
    c=evidence.enrich(choices(),pack(bands=4),raw(),f)[-1]
    assert c['automatic'] and len(c['levels'])==4
    assert not any(r['id'].startswith('B') for r in c['levels'])
    assert c['basement_note']['printed_ids']==['B1']
    assert c['evidence']['window_rows'][0]['count']==4
    assert set(c['provenance'].values())=={'图上写明'}


def test_half_printed_without_sequence_is_standalone(evidence):
    c=evidence.enrich(choices(),pack(),raw(),facts(height('F1-F2')))[-1]
    assert c['printed'] and not c.get('automatic')
    assert c['provenance']=={'G':'拟合','F1':'图上写明','F2':'图上写明','F3':'拟合'}


def test_paired_elevations_constrain_difference_not_mesh_datum(evidence):
    a=dict(kind='elevation',scope_ids='F1',value=102,unit=None,text='102.0')
    b=dict(a,scope_ids='F3',value=107.4,text='107.4')
    c=evidence.enrich(choices(),pack(),raw(),facts(a,b))[-1]
    assert [r['h'] for r in c['levels']][1:3]==[2.7,2.7]
    assert c['levels'][0]['z']==0
    assert c['provenance']['F1']=='由两处标高推出'
    assert c['elevation_constraints'][0]['span_m']==5.4
    assert not c.get('automatic')


def test_pairs_preserve_explicit_height_and_flag_conflict(evidence):
    a=dict(kind='elevation',scope_ids='F1',value=10,unit='m',text='10m')
    b=dict(a,scope_ids='F3',value=14,text='14m')
    c=evidence.enrich(choices(),pack(),raw(),facts(a,b,height('F1',5,'5m')))[-1]
    assert c['levels'][1]['h']==5
    assert c['elevation_constraints'][0]['conflict']


def test_final_pair_check_uses_common_datum_difference(evidence):
    a=dict(kind='elevation',scope_ids='F1',value=102,unit='m',text='102m')
    b=dict(a,scope_ids='F3',value=107.4,text='107.4m')
    f=facts(a,b)
    assert any('两处图注标高' in i['reason'] for i in evidence.audit(raw(),f))
    rows=raw();rows[1]['h']=rows[2]['h']=2.7
    assert not evidence.audit(rows,f)


def test_jump_numbering_is_from_sequence(evidence):
    f=facts(sequence=['G','F1','F2','F5','F6','RF'],scope='F1-F6')
    c=evidence.enrich(choices(),pack(),raw(),f)[-1]
    assert [r['id'] for r in c['levels']]==['G','F1','F2','F5','F6']
    assert c['evidence']['skipped_ids']==['F3','F4']
    issues=evidence.audit(c['levels'],f)
    assert not any(set(v.get('absent',[])) & {'F3','F4'} for v in issues)


def test_conflicting_printed_values_never_auto(evidence):
    f=facts(height('G,F1-F3'),height('F3',4,'4m'))
    c=evidence.enrich(choices(),pack(),raw(),f)[-1]
    assert not c.get('automatic') and c['evidence']['conflicts']
    assert any('互相矛盾' in i['reason'] for i in evidence.audit(c['levels'],f))


@pytest.mark.parametrize('value,unit,text',[(float('nan'),'m','坏'),(True,'m','坏'),(3,'m','??m'),(3,'m','\ufffd\ufffd'),(None,'米','层高 ????'),(-3,'m','-3m')])
def test_garbled_or_invalid_is_not_a_printed_constraint(evidence,value,unit,text):
    f=facts(dict(kind='height',quantity='floor_height',scope_ids='G,F1-F3',value=value,unit=unit,text=text),scope='G')
    assert not evidence.collect(f)['heights']


def test_imperial_mixed_fraction_and_clear_height(evidence):
    f=height('F1',None,'9′-7½″');f['unit']='′、″'
    assert evidence.metres(f)==pytest.approx(2.9337)
    assert evidence.collect(facts(dict(f,quantity='clear_height')))['heights']=={}


def test_auto_strict_two_percent_boundary(evidence):
    assert not evidence.enrich(choices(),pack(12/.98),raw(),facts(height('G,F1-F3')))[-1].get('automatic')


def test_scope_mapping_retains_printed_skip_and_specific_plan(evidence):
    C=importlib.import_module('reading_common')
    f=facts(sequence=['G','F1','F2','F5'],scope='F1-F5')
    p=dict(drawings=[dict(id='plan',image='drawing')])
    assert C.scope_map(p,dict(facts=f))['plan']==['F1','F2','F5']


def test_post_selection_checks_heights_and_unused_plan(evidence):
    f=facts(height('F1'),scope='F1,F8')
    levels=[dict(id='G',h=3,plan='a'),dict(id='F1',h=3.1,plan='a')]
    issues=evidence.audit(levels,f,{'other':'F1,F8'},dict(a=dict(image='elsewhere')))
    assert any('超过3%' in i['reason'] for i in issues)
    assert any(i.get('absent')==['F8'] for i in issues)
    assert any('未被任何' in i['reason'] for i in issues)


def test_no_evidence_is_byte_stable(evidence):
    before=json.dumps(choices())
    assert json.dumps(evidence.enrich(choices(),pack(),raw(),{}))==before


def test_vote_auto_ignores_model_edits_and_records_choice(evidence,tmp_path):
    V=importlib.import_module('reading_votes')
    R=importlib.import_module('readers')
    c=evidence.enrich(choices(),pack(),raw(),facts(height('G,F1-F3')))
    R.write(tmp_path/'read/candidates.json',c)
    state=dict(profile=dict(readers=dict(level_choice=dict(quorum=2,numeric_tolerance_m=.1))))
    rows=[dict(job=dict(kind='level_choice'),value=dict(choice='A',changes=[dict(id='F1',h=9)]))]*3
    levels,bindings=V.layer_vote(tmp_path,state,rows)
    assert levels==c[-1]['levels'] and bindings=={} and 'unresolved' not in state


def test_auto_bypasses_questions_and_survives_landing(reader_engine,tmp_path):
    R=importlib.import_module('readers')
    ws=tmp_path/'automatic'
    prepared(ws)
    p=R.read(ws/'pack/pack.json')
    p['level_hints']=dict(z=[0,3],why=['街面','主屋面'],rise=3)
    R.write(ws/'pack/pack.json',p)
    first=reader_engine.next_step(ws)
    answer(ws,first)
    job=next(j for j in jobs(ws).values() if j['kind']=='facts')
    R.write(ws/'read/answers'/(job['id']+'.json'),dict(text=json.dumps(dict(facts=[height('G')],scope_ids='G'))))
    second=reader_engine.next_step(ws)
    assert all(jobs(ws)[q['id']]['kind']!='level_choice' for q in second['questions'])
    assert '代码直接采用' in R.read(ws/'read/level-decision.json')['reason']
    answer(ws,second)
    result=reader_engine.next_step(ws)
    assert result['done']
    b=R.read(ws/'building.json')
    assert b['levels'][0]['h']==3
    assert any('代码直接采用' in f.get('say','') for f in b['facts'])


def test_unit_number_gaps_only_suggest_skip_when_count_agrees(evidence):
    r=[dict(id='G',h=3),*[dict(id='F'+str(i),h=3) for i in range(1,7)]]
    f=facts(dict(kind='unit',text='1、2、3、5、6、7、8'),scope='F1-F8')
    # One missing unit number cannot explain two missing physical floors.
    c=evidence.enrich(choices(),pack(21),r,f)
    assert not any(x.get('numbering_support') for x in c)
    r.append(dict(id='F7',h=3))
    c=evidence.enrich(choices(),pack(24),r,f)[-1]
    assert c['evidence']['skipped_ids']==['F4']
    assert [x['id'] for x in c['levels']]==['G','F1','F2','F3','F5','F6','F7','F8']


def test_printed_checks_keep_units_scope_and_fraction_after_compilation(evidence):
    E=importlib.import_module('reading_records')
    H=importlib.import_module('heights')
    printed=height('F7-F8',None,'樓高：9′-7½″');printed['unit']='′、″'
    f=facts(*[dict(kind='floor',text=str(i)) for i in range(10)],printed)
    records=E.records({},dict(facts=f),[],{})
    assert len(records['facts'])==6
    body=SimpleNamespace(levels=[dict(id='F'+str(i),part='main') for i in range(1,9)])
    assert H.annotations(body,records['facts'])=={'F7':2.9337,'F8':2.9337}
    assert H.annotations(body,[dict(say='图上写明：樓高：3m')])=={}
