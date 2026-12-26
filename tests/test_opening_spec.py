"""开口补漏：全部用小楼、假图，离线运行。"""

import pytest

@pytest.mark.parametrize('mode',['join','both_recessed','wall_material','unequal_height','exact','no_texture','covered','blank'])
def test_curtain_corner_requires_one_reached_peer_and_matching_texture(engine,tmp_path,mode):
    import json
    from PIL import Image,ImageDraw
    import numpy as np
    facade=importlib.import_module('facade');declare=importlib.import_module('declare')
    bounds=[[0,0,0],[12,12,3]]
    data=dict(levels=[dict(id='G',part='body',h=3,plan='p')],
              plans=dict(p=dict(outline=[[0,0],[10,0],[12,3],[12,12],[0,12]],rooms='office.general')),
              facades=dict(S=[dict(curtain=True,glass_z=[.2,2.4],**{'from':0,'to':9.7 if mode=='both_recessed' else 10})],
                           E=[dict(curtain=True,glass_z=[.2,2.1 if mode=='unequal_height' else 2.4],exact=mode=='exact',**{'from':.24,'to':12})]))
    pack=dict(version=7,bounds=bounds,drawings=[],outlines=[],facts={},mesh_frame=None)
    if mode in ('covered','blank'):
        data['facades']['E'].append(dict(levels='G',**({'curtain':True,'glass_z':[.2,2.4]} if mode=='covered' else {'blank':True}),**{'from':0,'to':.24}))
    transom=importlib.import_module('transom')
    if mode!='no_texture':
        for side,name in (('S','South'),('E','East')):
            im=Image.new('RGB',(688,688),(40,85,115))
            if mode=='wall_material' and side=='E':
                _,at=transom.camera(bounds,side,im.size);a,b=at(0,3);c,d=at(.24,0)
                ImageDraw.Draw(im).rectangle((a,b,c,d),fill=(175,135,95))
            im.save(tmp_path/(name+'.webp'),lossless=True)
    b=declare.Building(data,pack);b.layout();facade.openings(b,tmp_path)
    joined=[o for o in b.levels[0]['opens'] if o['kind']=='window' and any('East' in s for s in o['source_refs'])
            and min(np.linalg.norm(np.array(o[p])-np.array([10,0])) for p in ('p1','p2'))<.002]
    assert bool(joined)==(mode in ('join','covered'))
    assert bool(b.stats.get('curtain_corners'))==(mode=='join')
    if mode=='join':
        assert len(b.stats['curtain_corners'])==1
        assert any(min(np.linalg.norm(np.array(p)-np.array([10,0])) for p in (q['a'],q['c']))<.002 for q in b.stats['opaque_bands'] if q['side']=='E')

import copy
import importlib
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import shapely as sh

from test_authoring_spec import engine, landed, little


def lift_building(stops=None):
    core={'role':'shaft.lift','box':[0,3,2,5]}
    if stops is not None:core['stops']=stops
    return dict(levels=[dict(id='G-F2',h=3.2,plan='p')],plans=dict(p=dict(
        outline=[0,0,8,8],core={'L1':core,'L2':['shaft.lift',0,5,2,7]},
        rooms={'厅':['circulation.lift_lobby',2,0,4,8],
               '店':['retail.general','rest']})),facades={'S':[{'door':[2.4,3.6]}]})


def width(o):
    p=np.array(o['polygon']['outer'])
    return np.linalg.norm(np.ptp(p[:,:2],axis=0))


def lift_openings(B,name):
    spaces={s['id']:s for s in B['spaces']}
    shaft={s['id'] for s in B['spaces'] if s['function']=='shaft.lift' and
           min(p[1] for p in s['sections'][0]['outline']['outer'])==(3 if name=='L1' else 5)}
    regions={r['id']:f['space'] for f in B['faces'] for r in f['regions']}
    return [o for o in B['openings'] if o['kind']=='door' and any(regions[r] in shaft for r in o['regions'])]


def test_lift_doors_stops_dimensions_and_evidence(engine,landed):
    _,B,_,E=landed(lift_building(['G','F2']))
    one=lift_openings(B,'L1');two=lift_openings(B,'L2')
    assert len(one)==2 and len(two)==3
    assert all(abs(width(o)-1.1)<.001 for o in one+two)
    assert all(abs(np.ptp(np.array(o['polygon']['outer'])[:,2])-2.1)<.001 for o in one+two)
    assert len({round(np.mean(np.array(o['polygon']['outer'])[:,0]),3) for o in one+two})==1
    assert all(any(o['id'] in r['targets'] and r['basis']=='inferred' for r in E['records']) for o in one+two)


def test_manual_lift_floor_does_not_add_second_door(engine,landed):
    d=lift_building();d['plans']['p']['doors']=[['L1','厅',[2,3.8],1.2]]
    _,B,_,_=landed(d)
    assert len(lift_openings(B,'L1'))==3
    assert all(abs(width(o)-1.2)<.001 for o in lift_openings(B,'L1'))


def test_lift_forbidden_neighbours_report_once_and_gap_observed(engine,tmp_path):
    access=importlib.import_module('access')
    cells={'L':dict(role='shaft.lift',base='L',p=sh.box(0,0,2,2)),
           'WC':dict(role='service.toilet',base='WC',p=sh.box(2,0,4,2))}
    layout=dict(cells=cells,plan=dict(raw={},out=sh.box(0,0,4,2),specs={}))
    l=dict(id='G',part='主体',layout=layout,opens=[])
    b=SimpleNamespace(cores={},levels=[l]);notes=[]
    access.lift_doors(b,l,lambda *a,**k:pytest.fail('不应向厕所开门'),tmp_path,{},lambda *a:notes.append(a))
    assert len(notes)==1 and 'L' in notes[0][1]
    gray=np.full((100,100),255,dtype=np.uint8);gray[50,10:31]=0;gray[50,66:91]=0
    inv=np.array([[20,0,10],[0,20,50],[0,0,1]])
    assert access.lift_gap(('fake',gray,inv),sh.LineString([(0,0),(4,0)]))
    assert access.lift_gap(('fake',np.full_like(gray,255),inv),sh.LineString([(0,0),(4,0)])) is None


def test_draft_virtual_finds_replaced_corridor_only_on_parallel_overlap(engine):
    facade=importlib.import_module('facade')
    cells={n:dict(base=n,role=role,p=p) for n,role,p in [
        ('单元','office.general',sh.box(0,0,4,6)),('新廊','circulation.general',sh.box(4,0,6,6)),
        ('隔壁','office.general',sh.box(0,6,4,8))]}
    layout=dict(cells=cells,plan=dict(raw={},virtual=[(None,None,sh.LineString([(4.2,1),(4.2,5)]))]))
    result=facade.declared_dashed(layout,lambda *a:None,'p')
    assert set(result)=={('单元','新廊')}
    assert sum(w.length for w in result['单元','新廊'])==pytest.approx(4)


def test_window_sliver_removed_but_true_narrow_window_survives(engine,landed):
    d=little();d['facades']['S']=[{'window':[.8,2.4],'from':3,'to':5.02,'width':2.02,'pitch':3},
                                {'window':[.8,2.4],'from':8,'to':8.2,'width':.2,'pitch':1},
                                {'door':[5.5,6.5]}]
    _,B,_,E=landed(d)
    widths=[width(o) for o in B['openings'] if o['kind']=='window']
    assert not any(0<w<.03 for w in widths)
    assert any(abs(w-.2)<.001 for w in widths)
    assert any('窄窗' in r['text'] for r in E['assumptions'])


def test_door_crossing_partition_kept_whole_and_short_wall_skipped(engine,landed):
    d=little();d['facades']['S']=[{'door':[4.8,6]}]
    _,B,_,_=landed(d)
    assert all(width(o)>=.6-.001 for o in B['openings'] if o['kind']=='door')
    assert any(abs(width(o)-1.2)<.001 for o in B['openings'] if o['kind']=='door')


def test_overlap_cleanup_never_leaves_small_door(engine):
    b=SimpleNamespace(stats={},origins={},aperture_details={})
    l=dict(owners={'a':'G'},opens=[dict(id='d',kind='door',space='a',p1=[0,0],p2=[.25,0])])
    engine.clean_fragments(b,l)
    assert not l['opens'] and b.stats['small_doors']==1


def test_blank_preserves_manual_openings(engine,landed):
    d=little();d['facades']['S']=[{'blank':True,'levels':'G'},{'door':[5.5,6.5]},
        {'window':[.8,2.4],'from':1,'to':3,'width':2,'pitch':3}, {'open':[8,10],'height':2.8}]
    _,B,_,_=landed(d)
    ground=[o for o in B['openings'] if np.max(np.array(o['polygon']['outer'])[:,2])<3.2]
    assert {'door','window','void'}<={o['kind'] for o in ground}


def test_blank_version7_suppresses_only_automatic_rows(engine,tmp_path):
    d=little();d['facades']['S']=[{'blank':True,'levels':'G'},{'door':[5.5,6.5]},
        {'window':[.8,2.4],'from':1,'to':3,'width':2,'pitch':3}, {'open':[8,10],'height':2.8}]
    pack=dict(version=7,drawings=[],bounds=None,outlines=[],mesh_frame=None,said=[],
              storeys=[],reading={},notes=[],street={})
    b=importlib.import_module('declare').Building(d,pack);b.layout()
    # 模拟底稿自动窗；同面同层手写的三种开口均须留下。
    auto=copy.deepcopy(b.rows['S'][2]);auto.update(auto=True,key='auto',**{'from':10,'to':11,'width':1})
    b.rows['S'].append(auto)
    importlib.import_module('facade').openings(b,tmp_path)
    ground=next(l for l in b.levels if l['id']=='G')
    exterior=[o for o in ground['opens'] if o['other_space'] is None and all(abs(p[1])<.001 for p in (o['p1'],o['p2']))]
    assert {'door','window','open'}<={o['kind'] for o in exterior}
    assert not any(10<=min(o['p1'][0],o['p2'][0])<11 and o['kind']=='window' for o in exterior)


def test_no_image_uses_world_axes_and_referenced_core_stays_put(engine,landed):
    d=little();d['frame']={'up':'E'}
    _,B,_,_=landed(d)
    d.pop('frame');_,C,_,_=landed(d)
    assert B['spaces']==C['spaces'] and B['openings']==C['openings']


@pytest.mark.parametrize('object_ref',[False,True])
def test_rotated_core_reference_keeps_source_position(engine,tmp_path,object_ref):
    import json
    c=dict(rotation=270,affine=[[0,-.1,8],[-.1,0,10]],shell_m=[[0,0],[8,0],[8,10],[0,10]],fit=1,walls=[])
    pack=dict(drawings=[dict(id='page1',image='page1',file='fake.webp',bbox_px=[0,0,100,80],
                             candidates=[c],rails=[],blocks=[])],
              bounds=None,outlines=[],mesh_frame=None,said=[],storeys=[],reading={},notes=[],street={})
    d=dict(frame={'up':'E'},levels=[dict(id='G',h=3,plan='p'),dict(id='F1',h=3,plan='s')],
           plans=dict(s=dict(image='page1',outline=[0,0,8,10],core={'L':['shaft.lift',2,2,4,4]},rooms='office.general'),
                      p=dict(outline=[0,0,8,10],core={'$ref':'s'} if object_ref else 's',
                             rooms={'shop':['retail.general',0,0,3,2],'hall':['circulation.general','rest']})))
    b=importlib.import_module('declare').Building(d,pack);b.layout()
    assert b.plans['p']['transform'] is None
    assert b.plans['p']['prelean_rooms']['shop'][1].bounds==pytest.approx((0,0,3,2))
    positions=[cell['p'] for l in b.levels for cell in l['layout']['cells'].values() if cell['role']=='shaft.lift']
    assert len(positions)==2 and positions[0].equals(positions[1])
    assert positions[0].bounds==pytest.approx((2,6,4,8),abs=.1)


def test_no_image_explicit_up_turns_only_own_geometry(engine,landed):
    d=little();d['plans']['p']['up']='S'
    _,B,_,_=landed(d)
    shafts=[s for s in B['spaces'] if s['function']=='stair.general']
    assert shafts and max(p[0] for p in shafts[0]['sections'][0]['outline']['outer'])==2


def test_access_requires_reaching_lift(engine):
    access=importlib.import_module('access')
    cells={'hall':dict(role='circulation.lobby',base='hall',p=sh.box(0,0,3,3)),
           'lift':dict(role='shaft.lift',base='lift',p=sh.box(5,0,7,2))}
    layout=dict(cells=cells,isolated=set(),has_halls=True,plan=dict(specs={}))
    l=dict(id='G',part='主体',layout=layout,owners={'hall':'G'},opens=[dict(id='d',kind='door',space='hall',other_space=None)])
    b=SimpleNamespace(cores={},aperture_details={},levels=[l]);notes=[]
    access.connect(b,l,lambda *a:None,lambda *a:notes.append(a))
    assert any('lift' in message for _,message in notes)


def test_empty_roof_marker_matches_existing_ceiling(engine,landed):
    d=little();d['levels'].append(dict(id='RF1',part='塔',h=.8,plan='cap'))
    d['plans']['cap']=dict(outline=[0,0,12,8],rooms={})
    d['roof_areas']=[dict(levels='RF1',use='equipment')]
    _,B,_,_=landed(d)
    assert B['roof_areas'] and all(f['label']!='RF1' for f in B['floors'])


def test_brief_driveway_and_shorter_than_accepted_copy():
    p=Path(__file__).resolve().parents[1]/'src/agent/decl/agent_brief.md'
    text=p.read_text(encoding='utf-8')
    assert '道闸' in text and '卷帘写 `loading`' in text and '"stops"' in text
    old=p.parents[4].parent/'round3-baseline/src/agent/decl/agent_brief.md'
    if old.exists():assert len(text)<=len(old.read_text(encoding='utf-8'))
