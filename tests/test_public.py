"""以独立米格小图核对公共边、图上门与补门。"""
import importlib
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw
import pytest
import shapely as sh


@pytest.fixture
def api(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'src/agent/decl/engine'))
    return SimpleNamespace(**{k:importlib.import_module(k) for k in ('public','plan_doors','blocks')})


def room(name,box,role='circulation.general',rest=False):
    return dict(p=sh.box(*box),role=role,base=name,core=False,rest=rest)


def symbol(x,y,axis=0):
    return dict(pt=sh.Point(x,y),axis=axis,width=.9,id='d1',dashed=False)


def sheet(api,doors=(),walls=()):
    img=Image.new('L',(240,200),255)
    draw=ImageDraw.Draw(img)
    for line,weight in walls:
        draw.line([(20*x,200-20*y) for x,y in line],fill=60,width=weight)
    return api.public.Field((np.asarray(img),20,0,10),list(doors),np.eye(3))


def test_recess_stops_at_symbol_keeps_manual_and_area(api):
    field=sheet(api,[symbol(8,5,1)],[
        ([(0,4),(8,4),(8,4.5)],2), ([(0,6),(8,6),(8,5.5)],2)])
    plan=dict(block_names={'2':'office'})
    cells={'hall':room('hall',(0,4,6,6),rest=True),
           'office':room('office',(6,0,12,10),'office.general')}
    fixed={k:dict(v) for k,v in cells.items()}
    api.public.refine({},fixed,field)
    assert fixed==cells
    api.public.refine(plan,cells,field)
    assert cells['hall']['p'].bounds==(0,4,8,6)
    assert sum(v['p'].area for v in cells.values())==72
    assert not cells['office']['p'].intersects(sh.Point(7,5))


def test_coarse_wall_dashes_and_leak_veto(api):
    hall=sh.box(0,4,6,6)
    end=sh.LineString([(6,4),(6,6)])
    for walls in ([([(6,4),(6,6)],6)],
                  [([(6,y),(6,y+.22)],1) for y in np.arange(4,6,.45)],[]):
        assert not list(sheet(api,walls=walls).extensions(hall,end))
    cells={'a':room('a',(0,0,2,2)),'b':room('b',(2,0,8,6),'office.general')}
    assert not api.public.transfer(cells,'a','b',sh.box(2,0,7,2))


def test_gap_between_segments_and_lobby_is_virtual(api):
    cells={'west':room('west',(0,1,4,3),rest=True),
           'east':room('east',(4,1,8,3),rest=True),
           'lift':room('lift',(2,3,6,7),'circulation.lift_lobby')}
    field=sheet(api)
    assert list(api.public.bridges([sh.box(0,1,3,3),sh.box(4,1,8,3)],field))
    api.public.refine({},cells,field)
    assert len(cells)==2 and cells['west']['p'].area==16
    layout=dict(plan={'raw':{}},cells=cells,field=field)
    assert not api.plan_doors.assign(layout)
    virtual={}
    api.plan_doors.boundaries(layout,virtual)
    assert sum(w.length for group in virtual.values() for w in group)==4


def test_real_passage_doors_survive_merge(api):
    field=sheet(api,[symbol(4,5,1)])
    cells={'a':room('a',(1,4,4,6),rest=True),'b':room('b',(4,4,8,6),rest=True)}
    api.public.refine({},cells,field)
    assert len(cells)==2


def test_manual_near_symbol_uses_actual_pair_once_and_drop(api):
    cells={'west':room('west',(0,1,4,6),'office.general'),'east':room('east',(4,1,8,6))}
    field=sheet(api,[symbol(4,3,1)])
    plan=dict(raw={})
    layout=dict(plan=plan,cells=cells,field=field)
    assert len(api.plan_doors.assign(layout))==1
    notes=[]
    def note(path,message):
        notes.append(message)
    assert api.plan_doors.manual(layout,sh.Point(3.25,3),'wrong','east',note,'p')
    assert 'west' in notes[0] and 'east' in notes[0]
    assert not api.plan_doors.manual(layout,sh.Point(3.1,3),'west','east',note,'p')
    plan['raw']['drop']=['d1']
    assert not api.plan_doors.assign(dict(plan=plan,cells=cells,field=field))
    assert list(api.blocks.numbers(['1-2','d1','a']))==['1','2','a']


def test_clearance_shafts_and_unit_to_unit_forbidden(api):
    for width,role in ((.3,'circulation.general'),(2,'shaft.general'),(2,'shaft.lift'),(2,'office.general')):
        cells={'a':room('a',(0,1,4,5),'office.general'),'b':room('b',(4,1,4+width,5),role)}
        layout=dict(plan={'raw':{}},cells=cells,field=sheet(api,[symbol(4,3,1)]))
        assert not api.plan_doors.assign(layout)


def test_fallback_uses_gap_no_thick_wall_or_stair_middle(api):
    cells={'st':room('st',(0,1,3,8),'stair.general'),'h':room('h',(3,1,6,8))}
    w=sh.LineString([(3,1),(3,8)])
    walls=[([(3,1),(3,1.5)],6), ([(3,2.5),(3,8)],6)]
    layout=dict(cells=cells,field=sheet(api,walls=walls),matches=[],plan={'raw':{}})
    score,pt=api.plan_doors.fallback(layout,'st','h',w)
    assert abs(pt.y-2)<.25
    layout['field']=sheet(api,walls=[([(3,1),(3,8)],6)])
    assert not api.plan_doors.fallback(layout,'st','h',w)
    layout['field']=sheet(api)
    assert abs(api.plan_doors.fallback(layout,'st','h',w)[1].y-4.5)>2


def test_double_door_and_overlay(api):
    pair=[dict(axis=0,width=1.,center=[x,4],hinge=[h,4]) for x,h in [(4.5,4),(5.5,6)]]
    door,=api.plan_doors.pairs(pair)
    assert door['width']==2 and door['center']==[5,4]
    pic=Image.new('RGB',(490,490),'white')
    api.plan_doors.mark(pic,dict(box=[0,0,10,10]),dict(doors=[dict(door,id='d1')]))
    assert pic.getpixel((245,285))[1]>pic.getpixel((245,285))[0]


def test_real_arc_and_empty_image(api):
    im=Image.new('L',(180,180),255)
    data=dict(paper=dict(box=[0,0,9,9],affine=[[.05,0,0],[0,-.05,9]]))
    api.plan_doors.survey(im,data)
    assert not data['doors']
    draw=ImageDraw.Draw(im)
    draw.line([(0,90),(70,90),(70,70)],0,2)
    draw.line([(90,90),(179,90)],0,2)
    draw.arc((50,70,90,110),270,360,fill=20,width=1)
    api.plan_doors.survey(im,data)
    assert len(data['doors'])==1
    assert sh.Point(data['doors'][0]['center']).distance(sh.Point(4,4.5))<.15



def test_lift_does_not_open_into_crack_or_filled_wall(api):
    cells={'a':room('a',(0,2,3,7),'shaft.lift'),'b':room('b',(3,2,6,7))}
    wall=sh.LineString([(3,2),(3,7)])
    layout=dict(cells=cells,field=sheet(api))
    assert api.plan_doors.lift_clear(layout,'a','b',wall,None)
    layout['field']=sheet(api,walls=[([(3,2),(3,7)],8)])
    assert not api.plan_doors.lift_clear(layout,'a','b',wall,None)
    cells['b']['p']=sh.box(3,2,3.25,7)
    layout['field']=sheet(api)
    assert not api.plan_doors.lift_clear(layout,'a','b',wall,None)


def test_no_fallback_for_a_room_with_a_door(api):
    cells={'a':room('a',(0,2,3,7),'office.general'),'b':room('b',(3,2,6,7))}
    layout=dict(cells=cells,field=sheet(api),matches=[],plan={'raw':{}},
                hosts=list(api.plan_doors.shared(cells)),isolated=set(),has_halls=True)
    def fail(*args,**kw):
        pytest.fail('unexpected additional door')
    api.plan_doors.complete(layout,[dict(space='a',other_space='b',kind='door')],fail,fail,'doors')


def test_drop_also_excludes_the_fallback_location(api):
    cells={'a':room('a',(0,2,3,4),'office.general'),'b':room('b',(3,2,6,4))}
    layout=dict(cells=cells,field=sheet(api,[symbol(3,3,1)]),matches=[],plan={'raw':{'drop':['d1']}})
    assert api.plan_doors.fallback(layout,'a','b',sh.LineString([(3,2),(3,4)])) is None


def test_dashed_line_without_a_door_and_x_do_not_create_symbols(api):
    im=Image.new('L',(180,180),255)
    draw=ImageDraw.Draw(im)
    for y in range(0,180,10):
        draw.line((80,y,80,y+6),fill=100,width=2)
    draw.rectangle((100,40,146,86),outline='black',width=2)
    draw.line((100,40,146,86),fill='black',width=1)
    draw.line((100,86,146,40),fill='black',width=1)
    data=dict(paper=dict(box=[0,0,9,9],affine=[[.05,0,0],[0,-.05,9]]))
    api.plan_doors.survey(im,data)
    assert not data['doors']


def test_narrow_passage_only_split_at_doors(api):
    p=sh.union_all([sh.box(1,1,9,3),sh.box(4,3,5,7),sh.box(1,7,9,9)])
    cells={'passage':dict(room('passage',p.bounds,rest=True),p=p)}
    field=sheet(api,[symbol(4.5,3.1),dict(symbol(4.5,6.9),id='d2')])
    api.public.refine({},cells,field)
    assert len(cells)==3
    assert sh.union_all([c['p'] for c in cells.values()]).equals(p)
