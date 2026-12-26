"""平面落地：坐标、声明优先、门、深凹位、退台窗。"""
import importlib
from pathlib import Path
from types import SimpleNamespace
import pytest


@pytest.fixture
def land(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'src/agent/decl/engine'))
    return importlib.import_module('plan_landing')


def row(sh,p,z=(0,3),i=0):
    return dict(id=i,z=list(z),area=p.area,polygons=[dict(outer=list(p.exterior.coords)[:-1],holes=[])])


def test_paper_outline_compares_both_coordinates(land):
    import shapely as sh
    import numpy as np
    transform=np.array([[0,1,0],[-1,0,20],[0,0,1]])
    target=sh.box(0,0,8,20)
    rows=[row(sh,target)]
    levels=[dict(z=0,height=3)]
    assert land.outline(sh.box(0,0,20,8),transform,rows,levels).equals(target)
    assert land.outline(target,transform,rows,levels).equals(target)


def test_clipping_cause_reports_before_counts(land):
    import shapely as sh
    b=SimpleNamespace(review=[],stats={})
    rooms={str(i):('office.general',sh.box(i,0,i+.9,1)) for i in range(10)}
    land.clipping(b,'p',rooms,sh.box(0,0,8,2))
    assert '2/10' in b.review[0] and '坐标' in b.review[0]


def test_occupied_author_overrides_wrong_core_hint(land):
    import shapely as sh
    p=sh.box(0,0,3,3)
    assert land.occupied([dict(p=p,role='shaft.lift',rest=False)],p)
    assert land.occupied([dict(p=p,role='service.toilet',rest=False)],p)
    assert not land.occupied([dict(p=p,role='circulation.general',rest=True)],p)


def test_manual_door_coordinate_resolves_actual_neighbour(land):
    import shapely as sh
    cells={n:dict(p=sh.box(*box),base=n) for n,box in
           [('厕',(0,0,3,4)),('小廊',(3,0,4,4)),('梯',(4,0,7,4))]}
    s,t,w=land.manual_door(cells,'厕',sh.Point(3.2,2),.8)
    assert (s,t)==('厕','小廊') and w.distance(sh.Point(3,2))==0
    with pytest.raises(ValueError,match='0.8'):
        land.manual_door(cells,'厕',sh.Point(1.5,2),.8)
    assert land.manual_door(cells,'厕',sh.Point(0,2),.8)[1] is None


def test_bays_require_cover_depth_and_three_walls(land):
    import shapely as sh
    whole=sh.box(0,0,20,20)
    own=whole.difference(sh.box(10,5,20,11))
    pack=dict(outlines=[row(sh,own),row(sh,whole,(3,6),1)])
    bays=land.covered_bays(pack)
    assert len(bays)==1 and bays[0]['side']=='E' and bays[0]['depth']>=9.9
    shallow=whole.difference(sh.box(17,5,20,11))
    assert not land.covered_bays(dict(outlines=[row(sh,shallow),row(sh,whole,(3,6),1)]))
    assert not land.covered_bays(dict(outlines=[row(sh,own)]))


def test_bay_override_and_low_confidence(land):
    import shapely as sh
    p=sh.box(0,0,20,20).difference(sh.box(10,5,20,11))
    pack=dict(covered_bays=[dict(side='E',box=[10,5,20,11],z=[0,3],depth=10)])
    b=SimpleNamespace(pack=pack,levels=[dict(template='p',z=0,height=3)])
    plan=dict(raw={},out=p,rooms={'库':('storage.general',None)})
    land.apply_bays(b,'p',plan)
    assert plan['rooms']['bay_E_1'][0]=='parking.loading'
    assert plan['bay_rooms']['bay_E_1']['open']
    assert 'bay_E_1' in plan['guess_names']
    plan=dict(raw=dict(bays=dict(E=False)),out=p,rooms={})
    land.apply_bays(b,'p',plan)
    assert not plan['rooms']


def test_roof_windows_only_on_mesh_surface(land):
    import shapely as sh
    b=SimpleNamespace(pack=dict(outlines=[row(sh,sh.box(0,0,20,20))]))
    level=dict(z=0)
    assert not land.window_on_surface(b,level,dict(auto=True),'E',sh.LineString([(12,5),(12,15)]),[0,2])
    assert land.window_on_surface(b,level,dict(auto=True),'E',sh.LineString([(19.5,5),(19.5,15)]),[0,2])
    assert land.window_on_surface(b,level,dict(auto=False),'E',sh.LineString([(12,5),(12,15)]),[0,2])


def test_mesh_inner_room_is_screened_by_outer_mesh(land):
    import shapely as sh
    shell=sh.box(0,0,20,20)
    # 退后墙在网格中存在，也不能承接外围屏贴图的窗排。
    r=row(sh,shell);r['polygons'].append(dict(outer=list(sh.box(8,5,12,15).exterior.coords)[:-1],holes=[]))
    b=SimpleNamespace(pack=dict(outlines=[r]))
    assert not land.window_on_surface(b,dict(z=0),dict(auto=True),'E',sh.LineString([(12,6),(12,14)]),[0,2])


@pytest.mark.parametrize('dashed,offset',[(False,.25),(True,0),(True,.25)])
def test_swing_reads_faint_dashed_and_normal_offset(land,dashed,offset):
    import numpy as np
    import shapely as sh
    from PIL import Image,ImageDraw
    import access
    im=Image.new('L',(240,180),255);draw=ImageDraw.Draw(im)
    # 米格：铰链在 (1,1)，门弧半径一米。
    if dashed:
        for a in range(5,90,14):draw.arc((40,0,120,80),a,a+8,fill=150,width=2)
    else:draw.arc((40,0,120,80),0,90,fill=80,width=2)
    draw.line((80,40,80,80),fill=80,width=2)
    inv=np.array([[40,0,40],[0,40,0],[0,0,1]])
    hit=access.swing(np.asarray(im),inv,sh.LineString([(0,1+offset),(4,1+offset)]),dashed)
    assert hit is not None


def test_lobby_brief_reaches_core_doors(land):
    brief=(Path(land.__file__).parents[1]/'agent_brief.md').read_text('utf8')
    assert '大门画到井梯门前' in brief and '不穿停车、仓库或店' in brief
