"""依据、唯一屋面用途、原件管辖和无图平面的离线回归。"""
import copy
import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest
import shapely as sh


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'src/agent/decl/engine'))
    return importlib.import_module('records')


def evidence(engine,core=False,direct=True,measured=True):
    delivery=importlib.import_module('delivery')
    plans={'map':dict(raw={'image':'sheet'},direct_image='sheet'),
           'guess':dict(raw={'image':'sheet'},direct_image=None)}
    b=SimpleNamespace(plans=plans,drawings={'sheet':{'input':'plan.png'}},cores={'梯':('stair.general',None,'map')},
                      levels=[dict(id='G',template='guess'),dict(id='F1',template='map')])
    cell=dict(base='梯' if core else '店',core=core)
    E={'records':[],'assumptions':[],'conflicts':[]}
    ev=delivery.Evidence(E,dict(warn=set()))
    floors=['F1','F2'] if core and measured else ['F2'] if direct else ['F1']
    engine.space_evidence(b,cell,floors,'S1',ev)
    return ev,E


def test_01_no_plan_room_does_not_borrow_template_evidence(engine):
    ev,_=evidence(engine,direct=False)
    for field in ('geometry','function'):
        row=ev.rows['S1',field]
        assert row['basis']=='inferred' and row['confidence']==1
        assert 'refs' not in row and '量取' not in row['note']


def test_01_direct_plan_room_uses_current_grades(engine):
    ev,_=evidence(engine)
    assert ev.rows['S1','geometry']['basis']=='observed'
    assert ev.rows['S1','geometry']['confidence']==4
    assert ev.rows['S1','function']['confidence']==5
    assert ev.rows['S1','geometry']['refs']==[{'input':'plan.png'}]


def test_01_stack_observed_with_separate_continuity_note(engine):
    ev,E=evidence(engine,core=True)
    assert ev.rows['S1','geometry']['basis']=='observed'
    assert 'F1' in E['assumptions'][0]['text'] and 'G' in E['assumptions'][0]['text']
    assert '贯通' in E['assumptions'][0]['text']
    assert E['assumptions'][0]['refs']==[{'input':'plan.png'}]


def test_01_borrowed_core_without_measured_floor_is_derived(engine):
    ev,_=evidence(engine,core=True,direct=False,measured=False)
    row=ev.rows['S1','geometry']
    assert row['basis']=='derived' and row['confidence']==4
    assert row['refs']==[{'input':'plan.png'}] and '贯通' in row['note']


@pytest.mark.parametrize('note,opened,direct,basis',[
    ('按声明坐标投影',False,True,'observed'),
    ('按声明坐标投影',True,True,'inferred'),
    ('取相邻可通行空间最长共墙中点',False,True,'inferred'),
    ('按声明坐标投影',False,False,'inferred'),
    ('电梯共墙上的门洞或缺口',False,False,'derived'),
])
def test_01_symbolic_and_generated_doors_are_not_measured(engine,note,opened,direct,basis):
    b=SimpleNamespace(drawings={'sheet':{'input':'plan.png'}},levels=[dict(id='G',template='p')],
                      plans={'p':dict(direct_image='sheet' if direct else None)})
    old=dict(id='G:door:1',source_refs=['drawing: sheet'],assumptions=[note])
    row=engine.opening_evidence(b,old,dict(kind='door',regions=['R']),{'R':({'open':opened},)})
    assert row.get('basis','inferred')==basis
    if basis=='inferred':assert '量取' not in row['note'] and 'refs' not in row


def roof_fixture():
    topology=importlib.import_module('topology')
    polygon={'outer':[[0,0,6],[10,0,6],[10,10,6],[0,10,6]]}
    pl=topology.Plane('ceiling',polygon['outer'])
    r=dict(id='C.1',boundary='outdoor')
    f=dict(id='C',space='S',kind='ceiling',polygon=polygon,regions=[r])
    B=dict(floors=[dict(id='F1'),dict(id='F2')],spaces=[dict(id='S',floors=['F1','F2'])],faces=[f],roof_areas=[],facades=[],shades=[])
    b=SimpleNamespace(levels=[dict(id='G',part='低部',z=0,height=3,template='p'),dict(id='F1',part='高部',z=3,height=3,template='p')],data={})
    return b,B,{'C.1':(r,f,pl,pl.project(polygon))}


def test_02_stack_roof_matches_only_cap_floor(engine):
    b,B,regions=roof_fixture()
    authoring=importlib.import_module('authoring')
    # 一个低部的普通露台保证该条声明本身有实际命中。
    r,f,pl,q=regions['C.1'];f=copy.deepcopy(f);f.update(id='D',space='T')
    f['regions'][0]['id']='D.1'
    f['polygon']={'outer':[[20,0,3],[30,0,3],[30,10,3],[20,10,3]]}
    pl=importlib.import_module('topology').Plane('ceiling',f['polygon']['outer'])
    regions['D.1']=(f['regions'][0],f,pl,pl.project(f['polygon']))
    B['spaces'].append(dict(id='T',floors=['F1']))
    b.data={'roof_areas':[dict(part='低部',use='terrace'),dict(part='高部',use='equipment')]}
    authoring.roof_and_shades(b,B,regions)
    assert [(r['regions'],r['use']) for r in B['roof_areas']]==[(['D.1'],'terrace'),(['C.1'],'equipment')]


def test_02_later_roof_use_clips_earlier_and_validation_catches_overlap(engine):
    _,B,regions=roof_fixture()
    pl=regions['C.1'][2]
    B['roof_areas']=[dict(id='R1',regions=['C.1'],use='terrace'),
                     dict(id='R2',regions=['C.1'],use='equipment',polygon=pl.lift(sh.box(0,0,4,10)))]
    assert engine.roof_conflicts(B)
    with pytest.raises(ValueError,match='屋面用途重叠'):
        importlib.import_module('strict').geometry(B,{})
    engine.exclusive_roofs(B,regions)
    assert not engine.roof_conflicts(B)
    areas={r['use']:pl.project(r.get('polygon',B['faces'][0]['polygon'])).area for r in B['roof_areas']}
    assert areas=={'terrace':60,'equipment':40}
    B['roof_areas'].append(dict(id='R3',regions=['C.1'],use='green'))
    engine.exclusive_roofs(B,regions)
    assert len(B['roof_areas'])==1 and B['roof_areas'][0]['use']=='green'


def test_03_source_image_does_not_follow_core_reference(engine):
    plans={'p':{'image':'page'},'borrow':{'core':'p'},'same':{'$ref':'p'},'custom':{'$ref':'p','image':None}}
    assert engine.direct_image(plans,'borrow') is None
    assert engine.direct_image(plans,'same')=='page'
    assert engine.direct_image(plans,'custom') is None


def test_03_original_covers_union_of_direct_subplans_and_all_model_floors(engine,monkeypatch,tmp_path):
    delivery=importlib.import_module('delivery')
    docs=[dict(name='sheet',path='sheet.pdf',type='pdf',sha256='x'),dict(name='mesh',path='mesh.glb',type='glb',sha256='y')]
    monkeypatch.setattr(delivery.intake,'originals',lambda *args:docs)
    monkeypatch.setattr(delivery.ledger,'resolve',lambda *args:{'sheet-1.png':{'input':'sheet'},'sheet-2.png':{'input':'sheet'}})
    monkeypatch.setattr(delivery.ledger,'materials',lambda *args:None)
    b=SimpleNamespace(pack=dict(drawings=[dict(id='a',image='sheet-1.png',file='a.png'),dict(id='b',image='sheet-2.png',file='b.png')],said=[]),
                      levels=[dict(template=k) for k in ('borrow','a','a','b')],
                      plans={k:dict(raw={'image':k},direct_image=None if k=='borrow' else k) for k in ('borrow','a','b')})
    for l in b.levels:l['part']='楼'
    c=dict(warn=set(),omit_originals=True,inputs={'sheet':dict(covers=['F1','F2','F3','F4'])})
    P,_,_,_=delivery.documents(tmp_path,b,tmp_path,c,dict(model='m'))
    assert P['omitted'][0]['covers']==['F2','F3','F4']
    assert P['omitted'][1]['covers']==['F1','F2','F3','F4']
    assert 'covers' not in next(r for r in P['resources'] if r['name']=='words')


def rest_fixture(role='parking.general',image=None):
    b=SimpleNamespace(data={},levels=[dict(id='G',template='p',part='楼')],stats={},review=[])
    plan=dict(raw={},direct_image=image,transform=None)
    cells={'左店':dict(p=sh.box(0,0,4,10),role='retail.general',core=False),
           '右店':dict(p=sh.box(5.2,0,10,10),role='retail.general',core=False)}
    return b,plan,cells,[sh.box(4,0,5.2,10)],('余区',role),sh.box(0,0,10,10)


def test_04_narrow_rest_merges_without_losing_area(engine):
    b,plan,cells,gaps,rest,out=rest_fixture()
    left=engine.merge_rest(b,'p',plan,cells,gaps,rest,out)
    assert not left and sh.union_all([c['p'] for c in cells.values()]).equals(out)
    assert sum(c['p'].area for c in cells.values())==pytest.approx(out.area)
    assert b.stats['rest_merged']=={'p':1} and '1 块' in b.review[0]


def test_04_only_hall_neighbor_can_absorb_noncirculation_strip(engine):
    b,plan,cells,gaps,rest,out=rest_fixture()
    for c in cells.values():c['role']='circulation.general'
    assert not engine.merge_rest(b,'p',plan,cells,gaps,rest,out)
    assert sh.union_all([c['p'] for c in cells.values()]).equals(out)


def test_04_narrow_pieces_after_node_alignment_are_merged(engine):
    b,plan,cells,gaps,rest,out=rest_fixture()
    cells['碎块']=dict(p=gaps[0],role=rest[1],base=rest[0],rest=True,core=False)
    engine.merge_cells(b,'p',plan,cells,out)
    assert '碎块' not in cells
    assert sh.union_all([c['p'] for c in cells.values()]).equals(out)


@pytest.mark.parametrize('role,image',[('circulation.general',None),('parking.general','page')])
def test_04_measured_and_circulation_rest_stay(engine,role,image):
    b,plan,cells,gaps,rest,out=rest_fixture(role,image)
    before=copy.deepcopy(cells)
    assert engine.merge_rest(b,'p',plan,cells,gaps,rest,out)==gaps
    assert cells==before


@pytest.mark.parametrize('door',[True,False])
def test_04_door_and_driveway_retain_their_rest_space(engine,door):
    b,plan,cells,gaps,rest,out=rest_fixture()
    if door:plan['raw']['doors']=[['左店','余区',[4,5],1]]
    else:b.data={'facades':{'S':[{'open':[4,5.2]}]}}
    assert engine.merge_rest(b,'p',plan,cells,gaps,rest,out)==gaps


def coordinate_fixture():
    p=dict(core='map',rooms={'店':['retail.general',0,0,8,18],'厅':['circulation.lobby',8,0,10,18]})
    data={'plans':{'map':dict(image='sheet',core={'梯':['stair.general',8,18,10,20]}),'guess':p}}
    b=SimpleNamespace(data=data,stats={},review=[])
    basis=dict(to_world=[[1,0,100],[0,1,200],[0,0,1]],local=True,drawing='sheet')
    return b,p,sh.box(100,200,110,220),basis


def test_05_obvious_drawing_coordinates_and_hall_contact(engine):
    b,p,out,basis=coordinate_fixture()
    assert engine.coordinates(b,'guess',p,out,basis,p) is not None
    trial=b.stats['coordinate_trials']['guess']
    assert trial['axis_outside']==1 and trial['drawing_outside']==0
    assert trial['contacts']==[0,1] and 'sheet' in b.review[0]


def test_05_both_plausible_keeps_building_axes(engine):
    b,p,_,basis=coordinate_fixture()
    assert engine.coordinates(b,'guess',p,sh.box(-10,-10,220,240),basis,p) is None
    assert not b.review


def test_05_large_room_cannot_dilute_small_room_outside_rate(engine):
    b,p,out,basis=coordinate_fixture()
    # 仅一间偏出 6%，其他房间全在两种读法共同覆盖的轮廓内。
    basis['to_world']=[[1,0,1],[0,1,0],[0,0,1]]
    p['rooms']={'店':['retail.general',0,0,1,1],'厅':['circulation.lobby',5,0,15,10]}
    out=sh.box(.06,-1,30,30)
    assert engine.coordinates(b,'guess',p,out,basis,p) is not None
    assert b.stats['coordinate_trials']['guess']['axis_outside']<.05


def test_05_mixed_coordinates_report_names_without_guessing(engine):
    b,p,out,basis=coordinate_fixture()
    p['rooms']['本地店']=['retail.general',101,201,108,218]
    assert engine.coordinates(b,'guess',p,out,basis,p) is None
    assert b.stats['coordinate_trials']['guess']['mixed']
    assert '轮廓外房间：店、厅' in b.review[0] and '本地店' not in b.review[0]


@pytest.mark.parametrize('up',[True,False])
def test_05_explicit_up_and_no_image_core_are_not_guessed(engine,up):
    b,p,out,basis=coordinate_fixture()
    if up:p['up']='N'
    else:b.data['plans']['map'].pop('image')
    assert engine.coordinates(b,'guess',p,out,basis,p) is None
    assert not b.stats
