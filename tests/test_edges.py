"""屋面边线逐条验收；全部自造几何，无楼名、外网或模型调用。"""


def test_roof_open_attached_strips_and_small_setback_corner_refresh_cache(edge):
    roof=sh.box(0,0,36,24);body=sh.box(0,9,36,24)
    arms=sh.box(0,0,.2,9).union(sh.box(35.8,0,36,9))
    p=dict(outlines=[row([0,6],roof),row([6,7],body.union(arms)),row([7,10],body)],roof_edges=[])
    before=edge.room_shell(body.union(arms))
    rings=edge.measure(p)
    line=sh.union_all([sh.LineString(e) for r in rings for e in r['edges']])
    assert line.distance(sh.Point(0,4))<.01 and line.distance(sh.Point(36,4))<.01
    assert not line.intersects(sh.Point(0,16))
    assert edge.room_shell(body.union(arms)).equals(before)
    # A short L at a setback is real even when it covers little of the whole rim.
    roof=sh.box(0,0,60,40);terrace=sh.Polygon([(0,32),(0,40),(8,40)])
    body=roof.difference(terrace)
    rail=sh.box(0,32,.2,40).union(sh.box(0,39.8,8,40))
    rings=edge.measure(dict(outlines=[row([0,6],roof),row([6,7],body.union(rail)),row([7,10],body)]))
    line=sh.union_all([sh.LineString(e) for r in rings for e in r['edges']])
    assert line.distance(sh.Point(0,36))<.01 and line.distance(sh.Point(4,40))<.01
    # Same thin strip inside a broad roof is still equipment evidence only.
    assert not edge.measure(dict(outlines=[row([0,6],roof),row([6,7],sh.box(20,15,20.2,24))]))

import copy
import importlib
import math
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
import shapely as sh


@pytest.fixture
def edge(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'src/agent/decl/engine'))
    return importlib.import_module('edges')


def row(z, *ps):
    return dict(z=z,polygons=[dict(outer=list(p.exterior.coords)[:-1],
                                 holes=[list(r.coords)[:-1] for r in p.interiors]) for p in ps])


def pack(height=1.2, gap=False, inner=False):
    roof=sh.box(0,0,20,20)
    ring=roof.difference(roof.buffer(-.2,join_style=2))
    if gap: ring=ring.difference(sh.box(7,-1,10,1))
    if inner: ring=sh.box(7,7,13,13).difference(sh.box(7.2,7.2,12.8,12.8))
    return dict(outlines=[row([0,3],roof),row([3,3+height],ring)],mesh_frame={})


def scene(edge, data=None, roof=None, machine=None):
    roof=roof if roof is not None else sh.box(0,0,20,20)
    machine=machine if machine is not None else sh.box(7,7,13,13)
    levels=[dict(id='G',part='塔',z=0,height=3,template='p'),
            dict(id='RF',part='塔',z=3,height=2,template='m')]
    b=NS(data=data or {},levels=levels,plans=dict(p={'out':roof},m={'out':machine}),
         pack={'outlines':[]},review=[],roof_markers=[],stats={})
    B=dict(floors=[dict(id='F1'),dict(id='F2')],spaces=[dict(id='S1',floors=['F1']),dict(id='S2',floors=['F2'])],
           facades=[],shades=[],roof_areas=[dict(use='terrace')])
    regions={}
    for index,(shape,l) in enumerate(((roof,levels[0]),(machine,levels[1])),1):
        for j,(a,c) in enumerate(edge.segments(shape)):
            fid=f'D{index}-{j}'
            B['facades'].append(dict(id=fid,baseline=[a,c]))
            polygon={'outer':[[*a,l['z']],[*c,l['z']],[*c,l['z']+l['height']],[*a,l['z']+l['height']]]}
            regions[f'W{index}-{j}']=(dict(facade=fid,boundary='outdoor'),
                   dict(kind='wall',space='S'+str(index),polygon=polygon),NS(wall=True,a=a,b=c),None)
    roofp=roof.difference(machine)
    regions['R']=(dict(boundary='outdoor'),dict(kind='ceiling',space='S1',polygon=dict(
        outer=[[*p,3] for p in roofp.exterior.coords[:-1]],
        holes=[[[*p,3] for p in h.coords[:-1]] for h in roofp.interiors])),None,None)
    return b,B,regions


@pytest.mark.parametrize('kind',['slab','rail','fin','screen','skin'])
@pytest.mark.parametrize('reverse',[False,True])
def test_explicit_wall_one_piece_first_point_clamp(edge,kind,reverse):
    wall=[[20,4],[20,16]]
    if reverse:wall.reverse()
    b,B,R=scene(edge,dict(facades={'E':[dict(wall=wall,**{kind:[-2,40]},z=3,height=1)]}))
    edge.land(b,B,R)
    assert len(B['shades'])==1
    shade=B['shades'][0]
    assert shade['on'] in {h['id'] for h in B['facades']+B['floors']}
    assert shade['polygon']['outer'][0][:2]==wall[0]
    if kind!='fin':assert shade['polygon']['outer'][1][:2]==wall[1]
    assert any('截到' in s for s in b.review)
    if kind not in ('fin','slab'):
        assert all(v[0]==20 for v in shade['polygon']['outer'])


def test_explicit_subrange_is_distance_not_facade_coordinate(edge):
    b,B,R=scene(edge,dict(facades={'E':[dict(wall=[[20,16],[20,4]],rail=[2,5],z=3)]}))
    edge.land(b,B,R)
    assert [v[:2] for v in B['shades'][0]['polygon']['outer'][:2]]==[[20,14],[20,11]]


@pytest.mark.parametrize('kind',['rail','screen'])
def test_roof_marker_eave_not_machine_wall(edge,kind):
    b,B,R=scene(edge,dict(facades={'E':[{kind:[0,20],'levels':'RF'}]}))
    edge.land(b,B,R)
    assert len(B['shades'])==1
    assert all(v[0]==20 for v in B['shades'][0]['polygon']['outer'])
    assert B['roof_areas']==[dict(use='terrace')]


def test_chamfers_face_both_sides(edge):
    roof=sh.Polygon([(2,0),(18,0),(20,2),(20,18),(18,20),(2,20),(0,18),(0,2)])
    b,B,R=scene(edge,dict(facades={'E':[dict(rail=[0,20],levels='RF')]}),roof=roof)
    edge.land(b,B,R)
    assert len(B['shades'])==3
    assert {tuple(v[:2]) for h in B['shades'] for v in h['polygon']['outer']} >= {(18,0),(20,2),(20,18),(18,20)}


def test_upper_building_touching_eave_cut_out(edge):
    b,B,R=scene(edge,dict(facades={'E':[dict(rail=[0,20],levels='RF')]}),machine=sh.box(10,6,20,14))
    edge.land(b,B,R)
    assert len(B['shades'])==2
    assert all(not 6.01<v[1]<13.99 for h in B['shades'] for v in h['polygon']['outer'])


def test_no_outdoor_edge_falls_back_to_wall(edge):
    b,B,R=scene(edge,dict(facades={'E':[dict(rail=[0,20],levels='G')]}))
    edge.land(b,B,R)
    assert len(B['shades'])==1
    assert min(v[2] for v in B['shades'][0]['polygon']['outer'])==0


def test_does_not_fall_back_when_range_misses_eave(edge):
    b,B,R=scene(edge,dict(facades={'E':[dict(rail=[30,40],levels='RF')]}))
    edge.land(b,B,R)
    assert not B['shades']


@pytest.mark.parametrize('kind',['slab','fin','skin'])
def test_other_shades_keep_wall_workflow(edge,kind):
    b,B,R=scene(edge,dict(facades={'E':[{kind:[7,13],'levels':'RF'}]}))
    edge.land(b,B,R)
    assert len(B['shades'])==1
    assert 12.9<B['shades'][0]['polygon']['outer'][0][0]<14


def test_ring_measure_closed_and_cached(edge):
    p=pack();rings=edge.measure(p)
    assert len(rings)==1 and rings[0]['closed']
    assert rings[0]['z']==3 and rings[0]['top']==4.2
    assert edge.measure(p) is rings
    assert '已自动落' in edge.summary(p)


def test_gaps_preserved(edge):
    rings=edge.measure(pack(gap=True))
    assert len(rings)==1 and not rings[0]['closed']
    assert not sh.union_all([sh.LineString(e) for e in rings[0]['edges']]).intersects(sh.Point(8.5,0))


def test_short_gap_not_filled_by_edge_tolerance(edge):
    roof=sh.box(0,0,20,20)
    ring=roof.difference(roof.buffer(-.2,join_style=2)).difference(sh.box(7,-1,7.2,1))
    rings=edge.measure(dict(outlines=[row([0,3],roof),row([3,4],ring)]))
    assert len(rings)==1 and not rings[0]['closed']
    assert not sh.union_all([sh.LineString(e) for e in rings[0]['edges']]).intersects(sh.Point(7.1,0))


def test_varying_height_is_measured_per_span(edge):
    roof=sh.box(0,0,20,20)
    ring=roof.difference(roof.buffer(-.2,join_style=2))
    p=dict(outlines=[row([0,3],roof),row([3,4],ring),row([4,5],sh.box(19.8,0,20,20))])
    b,B,R=scene(edge);b.pack=p;edge.land(b,B,R)
    assert {round(max(v[2] for v in h['polygon']['outer']),2) for h in B['shades']}=={4,5}
    assert sum(h['kind']=='screen' for h in B['shades'])==1


def test_explicit_z_on_cap_level_selects_its_roof(edge):
    b,B,R=scene(edge,dict(facades={'E':[dict(rail=[0,20],levels='G',z=3)]}))
    edge.land(b,B,R)
    assert len(B['shades'])==1
    assert all(v[0]==20 for v in B['shades'][0]['polygon']['outer'])


def test_selected_upper_part_can_anchor_adjacent_podium_roof(edge):
    b,B,R=scene(edge,dict(facades={'E':[dict(rail=[0,20],levels='RF')]}))
    b.levels[0]['part']='裙'
    edge.land(b,B,R)
    assert len(B['shades'])==1 and all(v[0]==20 for v in B['shades'][0]['polygon']['outer'])


def test_measured_chamfers_take_precedence_over_rectangular_draft(edge):
    b,B,R=scene(edge,dict(facades={'E':[dict(rail=[0,20],levels='RF')]}))
    roof=sh.Polygon([(2,0),(18,0),(20,2),(20,18),(18,20),(2,20),(0,18),(0,2)])
    ring=roof.difference(roof.buffer(-.2,join_style=2))
    b.pack=dict(outlines=[row([0,3],roof),row([3,4],ring,sh.box(7,7,13,13))])
    edge.land(b,B,R)
    authored=[h for h in B['shades'] if h['id'] not in b.edge_observed]
    assert len(authored)==3


def test_texture_tone_is_low_confidence_fallback(edge,tmp_path):
    from PIL import Image
    b,B,R=scene(edge,dict(facades={'E':[dict(rail=[0,20],levels='RF')]}))
    edge.land(b,B,R);b.edge_pack_dir=tmp_path;b.pack['bounds']=[[0,0,0],[20,20,5]]
    Image.new('RGB',(288,138),'white').save(tmp_path/'East.webp')
    class Evidence:
        rows={}
        def record(self,t,f,**kw):self.rows[t,f]=kw
    ev=Evidence();M=dict(entries=[],shades={})
    edge.finish(b,B,M,ev,R)
    assert M['entries'][0]['tone']=='light' and M['entries'][0]['category']=='finish'
    assert ev.rows[B['shades'][0]['id'],'material']['basis']=='inferred'


@pytest.mark.parametrize('height',[.1,.299])
def test_less_than_thirty_centimetres_ignored(edge,height):
    assert not edge.measure(pack(height=height))


def test_exactly_thirty_centimetres_is_included(edge):
    rings=edge.measure(pack(height=.3))
    assert len(rings)==1 and rings[0]['top']-rings[0]['z']==pytest.approx(.3)


def test_internal_equipment_not_roof_ring(edge):
    assert not edge.measure(pack(inner=True))


def test_machine_walls_not_thin_ring(edge):
    p=pack();p['outlines'][1]=row([3,6],sh.box(7,7,13,13))
    assert not edge.measure(p)


def test_thin_machine_wall_with_closed_roof_is_only_question(edge):
    p=pack(height=3)
    p['outlines'].append(row([6,6.2],sh.box(0,0,20,20)))
    assert not edge.measure(p)
    assert any('封顶' in q['reason'] for q in p['roof_edge_questions'])


def test_small_internal_equipment_top_is_only_question(edge):
    large=sh.box(0,0,50,50);equipment=sh.box(20,20,30,30)
    ring=equipment.difference(equipment.buffer(-.2,join_style=2))
    p=dict(outlines=[row([0,3],large),row([3,6],equipment),row([6,7],ring)])
    assert not edge.measure(p)
    assert any('设备或机房' in q['reason'] for q in p['roof_edge_questions'])


def test_chamfer_ring_closed_despite_float_projection(edge):
    roof=sh.Polygon([(1.17,3.18),(3.13,1.14),(14.23,1.14),(18.21,6.07),
                     (18.21,17.11),(14.19,22.32),(4.18,22.32),(1.17,18.01)])
    ring=roof.difference(roof.buffer(-.2,join_style=2))
    rings=edge.measure(dict(outlines=[row([0,3],roof),row([3,5],ring)]))
    assert len(rings)==1 and rings[0]['closed']


def test_suspended_sign_does_not_borrow_far_below_roof(edge):
    p=pack();p['outlines'].insert(1,row([3,6],sh.box(7,7,13,13)))
    p['outlines'][2]['z']=[6,8]
    assert not edge.measure(p)


@pytest.mark.parametrize('height,kind',[(1.5,'rail'),(1.501,'screen')])
def test_auto_height_and_room_invariant(edge,height,kind):
    b,B,R=scene(edge);b.pack=pack(height=height)
    before=copy.deepcopy(B['spaces']);edge.land(b,B,R)
    assert len(B['shades'])==4 and all(h['kind']==kind for h in B['shades'])
    assert B['spaces']==before and B['roof_areas']==[dict(use='terrace')]
    assert any('自动落 1 圈' in s for s in b.review)


def test_blank_keeps_auto_drop_removes_named_ring(edge):
    b,B,R=scene(edge,dict(facades={'N':[dict(blank=True)]}));b.pack=pack()
    edge.land(b,B,R);assert len(B['shades'])==4
    b,B,R=scene(edge,dict(facades={'N':[dict(drop=['P1'])]}));b.pack=pack()
    edge.land(b,B,R);assert not B['shades']


def test_author_override_same_roof_side_only(edge):
    b,B,R=scene(edge,dict(facades={'N':[dict(rail=[0,20],levels='RF',height=1.1)]}));b.pack=pack(height=2)
    edge.land(b,B,R)
    assert len(B['shades'])==4
    assert sum(h['kind']=='rail' for h in B['shades'])==1
    assert len(b.edge_observed)==3


def test_author_different_elevation_does_not_override(edge):
    b,B,R=scene(edge,dict(facades={'N':[dict(rail=[0,20],z=0,levels='G')]}));b.pack=pack()
    edge.land(b,B,R)
    assert len(b.edge_observed)==4


def test_rebuild_refreshes_facade_ids(edge):
    b,B,R=scene(edge,dict(facades={'E':[dict(rail=[0,20],levels='RF')]}))
    edge.land(b,B,R)
    for f in B['facades']:f['id']='new-'+f['id']
    for r,_,_,_ in R.values():
        if 'facade' in r:r['facade']='new-'+r['facade']
    B['shades']=[]
    edge.land(b,B,R)
    assert B['shades'] and all(h['on'].startswith('new-') for h in B['shades'])


def test_removed_empty_roof_is_still_a_rail_anchor(edge):
    b,B,R=scene(edge,dict(facades={'E':[dict(rail=[0,20],levels='RF')],'W':[dict(drop=['P1'])]}))
    roof=b.levels.pop();edge.remember_roofs(b,[roof]);edge.remember_roofs(b,[roof])
    B['floors'].pop();B['spaces'].pop()
    R={k:v for k,v in R.items() if v[1]['space']=='S1'}
    b.pack=pack()
    edge.land(b,B,R)
    assert len(b.roof_markers)==1 and len(B['shades'])==1
    assert min(v[2] for v in B['shades'][0]['polygon']['outer'])==3


def test_podium_occupied_segment_and_multiple_ids(edge):
    podium=sh.box(0,0,30,30);tower=sh.box(0,0,20,20)
    ring1=podium.difference(podium.buffer(-.2,join_style=2))
    ring2=tower.difference(tower.buffer(-.2,join_style=2))
    p=dict(outlines=[row([0,3],podium),row([3,4],tower.union(ring1)),row([4,6],tower),row([6,7],ring2)])
    rings=edge.measure(p)
    assert [r['id'] for r in rings]==['P1','P2']
    # 连在塔楼实体上的细条可能不独立成环，必须保守、不凭空补齐。
    assert all(r['z'] in (3,6) for r in rings)


def test_material_rules_override_defaults_and_observed_refs(edge):
    import authoring
    b,B,R=scene(edge,dict(materials={'shade':'白色铝板'}));b.pack=pack();b.mesh=[dict(input='mesh')]
    edge.land(b,B,R)
    class Evidence:
        rows={}
        def record(self,t,f,**kw):self.rows[t,f]=kw
    ev=Evidence();M=dict(entries=[],regions={},openings={},shades={},patches=[])
    authoring.apply_materials(b,B,M,ev,R,{})
    assert all(e['category']=='metal' for e in M['entries'])
    assert all(ev.rows[h['id'],'geometry']['basis']=='observed' for h in B['shades'])
    assert all(ev.rows[h['id'],'geometry']['refs']==[dict(input='mesh')] for h in B['shades'])


def test_default_material_low_confidence(edge):
    b,B,R=scene(edge);b.pack=pack();edge.land(b,B,R)
    class Evidence:
        rows={}
        def record(self,t,f,**kw):self.rows[t,f]=kw
    ev=Evidence();M=dict(entries=[],shades={})
    edge.finish(b,B,M,ev,R)
    assert all(ev.rows[h['id'],'material']['basis']=='inferred' for h in B['shades'])
    assert all('低把握' in ev.rows[h['id'],'material']['note'] for h in B['shades'])
