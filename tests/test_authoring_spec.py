"""每条规范用自造小楼验证成品；不连接模型。"""
import importlib
import json
from pathlib import Path
import copy
import pytest


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'src/agent/decl/engine'))
    return importlib.import_module('authoring')


def little():
    return dict(levels=[dict(id='G-F3',part='塔',h=3.2,plan='p')],plans=dict(p=dict(
        outline=[0,0,12,8],core={'梯':['stair.general',10,6,12,8]},
        rooms={'店':['retail.general',0,0,5,8],'廊':['circulation.general',5,0,7,8],
               '办':['office.general',7,0,12,8]},
        doors=[['办','廊',[7,3],1]],dashed=[['办','廊']],
        windows=[['店','廊',[5,4],2,[.8,2.5]]])),
        facades=dict(S=[{'door':[5.5,6.5]}],N=[{'curtain':True,'from':0,'to':10}]),
        materials=dict(wall='浅灰石材',window='深色反光玻璃'))


@pytest.fixture
def landed(engine,tmp_path):
    go=importlib.import_module('go')
    def land(data):
        ws=tmp_path/str(len(list(tmp_path.iterdir())))
        ws.mkdir()
        (ws/'building.json').write_text(json.dumps(data,ensure_ascii=False),encoding='utf8')
        assert go.run(ws/'building.json')==0, (ws/'audit/result.json').read_text(encoding='utf-8-sig')
        return ws,*[json.loads((ws/f'out/{s}.json').read_bytes()) for s in ('building','materials','evidence')]
    return land


def test_01_crs_only_from_original_user_words(engine,tmp_path):
    assert engine.user_crs([{'text':'香港长开道，坐标 E838000 N820000'}]) is None
    assert engine.user_crs([{'text':'使用香港1980方格网'}])=='EPSG:2326'
    prepare=importlib.import_module('prepare')
    pack=dict(mesh_frame=dict(yaw_degrees=20),said=[],bearings=dict(grid=dict(east_m=838000,north_m=820000),crs='EPSG:2326',true_deg={'N':20}))
    config=dict(coordinate_system=dict(crs='EPSG:2326'),warn=set())
    prepare.resolve_north(pack,config,tmp_path)
    assert pack['bearings']['true_deg'] is None and 'coordinate_system' not in config
    pack['said']=[{'text':'EPSG:2326'}]
    prepare.resolve_north(pack,config,tmp_path)
    assert pack['bearings']['true_deg'] and pack['bearings']['crs']=='EPSG:2326'
    pack['bearings']['grid']['east_m']=1
    prepare.resolve_north(pack,config,tmp_path)
    assert pack['bearings']['true_deg'] is None


def test_02_parts_and_shared_levels(engine,landed):
    d=little();d['levels'].append(dict(id='G-F3',z=0,part='停车楼',h=3.2,plan='park'))
    d['plans']['park']=dict(outline=[15,0,20,8],rooms='parking.general')
    _,B,_,_=landed(d)
    assert {p['name'] for p in B['parts']}=={'塔','停车楼'}
    assert len(B['levels'])==4 and len(B['floors'])==8


def test_03_material_scope_and_patches_keep_rooms(engine,landed):
    d=little();d['materials']['wall']=[dict(say='浅灰石材',part='塔'),dict(say='白色铝板',facade='W',levels='F1',**{'from':1,'to':6,'z':[3.7,5.4]})]
    ws,B,M,_=landed(d)
    assert len(B['spaces'])==13  # 4×店廊办＋一口贯通楼梯。
    assert M['patches']
    entries={m['id']:m for m in M['entries']}
    assert any(entries[p['entry']]['category']=='metal' for p in M['patches'])
    used={v for r in M['regions'].values() for v in r.values()}|{p['entry'] for p in M['patches']}|set(M['openings'].values())|set(M['shades'].values())
    assert set(entries)==used  # 覆写后没人用的默认材料不出表
    html=(ws/'out/Sim-BIM.html').read_text(encoding='utf8')
    geo=json.JSONDecoder().raw_decode(html.split('window.GEO = ',1)[1])[0]
    ids={p['id'] for p in M['patches']}
    assert any(p.get('material_patch') in ids for rows in geo['visible_wall_parts'].values() for p in rows)


@pytest.mark.parametrize('text,category',[('透明玻璃','glass_clear'),('有色玻璃','glass_tinted'),('茶色玻璃','glass_tinted'),('蓝色反光玻璃','glass_reflective'),('不透明玻璃','glass_opaque'),('奇怪未知板','unknown')])
def test_04_glass_categories(engine,text,category):
    assert engine.material(text)['category']==category
    assert engine.material(dict(say='定制板',**{'as':'metal','tone':'dark'}))['tone']=='dark'


@pytest.mark.parametrize('kind',['slab','rail','fin','screen'])
def test_05_shades_are_not_rooms(engine,landed,kind):
    d=little();d['facades']['W']=[{kind:[1,6],'z':4,'depth':1.1,'height':1.3,'purpose':'遮挡'}]
    _,B,_,_=landed(d)
    assert B['shades'] and all(h['kind']==kind for h in B['shades'])
    assert len(B['spaces'])==13


def test_06_roof_use_clipped_to_roof(engine,landed):
    d=little();d['roof_areas']=[dict(part='塔',use='equipment',box=[0,0,6,4])]
    _,B,_,_=landed(d)
    assert B['roof_areas'] and all(r['use']=='equipment' for r in B['roof_areas'])
    assert len(B['spaces'])==13


def test_07_spandrel_on_every_curtain_floor(engine,landed):
    _,B,_,_=landed(little())
    for o in B['openings']:
        if o['kind']!='window' or not all(v[1]==8 for v in o['polygon']['outer']):continue
        hi=max(p[2] for p in o['polygon']['outer'])
        assert min(abs(hi-(3.2*n-.6)) for n in (1,2,3,4))<.002
    # 板带不只是留白，材质明确为不透明玻璃。
    _,_,M,_=landed(little())
    opaque={m['id'] for m in M['entries'] if m['category']=='glass_opaque'}
    assert any(p['entry'] in opaque for p in M['patches'])
    assert all(m.get('tone')=='dark' for m in M['entries'] if m['id'] in opaque)


def test_08_only_cut_slivers_removed(engine):
    cladding=importlib.import_module('cladding')
    levels=[dict(id='G',z=0,height=3),dict(id='F1',z=3,height=3)]
    assert [l['id'] for l,*_ in cladding.floors(dict(kind='curtain',z=[.5,3.4]),levels)]==['G']
    assert len(list(cladding.floors(dict(kind='window',z=[3.1,3.5]),levels)))==1
    assert len(list(cladding.floors(dict(kind='curtain',z=[3.1,3.5]),levels)))==1


def test_cut_fragments_do_not_erase_real_transoms_or_high_windows(engine,landed):
    d=little();d['facades']['N'].append(dict(window=[.5,2.4],**{'from':0,'to':10,'width':10,'pitch':10,'exact':True}))
    d['facades']['W']=[dict(window=[.3,.7],**{'from':1,'to':3,'width':2,'exact':True})]
    d['facades']['E']=[dict(window=[.05,3.15],**{'from':2,'to':4,'width':2,'exact':True})]
    _,B,_,_=landed(d)
    north=[o for o in B['openings'] if o['kind']=='window' and all(v[1]==8 for v in o['polygon']['outer'])]
    assert north and all(max(v[2] for v in o['polygon']['outer'])-min(v[2] for v in o['polygon']['outer'])>.6 for o in north)
    west=[o for o in B['openings'] if o['kind']=='window' and all(v[0]==0 for v in o['polygon']['outer'])]
    assert west and all(abs(max(v[2] for v in o['polygon']['outer'])-min(v[2] for v in o['polygon']['outer'])-.4)<.002 for o in west)
    east=[o for o in B['openings'] if o['kind']=='window' and all(v[0]==12 for v in o['polygon']['outer'])]
    assert east and all(max(v[2] for v in o['polygon']['outer'])-min(v[2] for v in o['polygon']['outer'])>3 for o in east)


def test_spandrel_rounding_never_deletes_a_room(engine,landed):
    d=little();d['levels'][0]['h']=3.14159
    _,B,_,_=landed(d)
    assert len(B['spaces'])==13


def test_explicit_patch_takes_priority_over_automatic_spandrel(engine,landed):
    d=little();d['materials']['wall']=[dict(say='浅灰石材'),dict(say='白色铝板',facade='N',levels='F1',**{'from':0,'to':4,'z':[5.8,6.4]})]
    _,B,M,_=landed(d)
    entries={m['id']:m for m in M['entries']}
    assert any(entries[p['entry']]['category']=='metal' for p in M['patches'])


def test_09_identical_floor_geometry(engine,landed):
    _,B,_,_=landed(little())
    floors={f['label']:f for f in B['floors']}
    assert floors['F1'].get('identical_group')==floors['F2'].get('identical_group') is not None


def test_repeated_texture_offsets_share_geometry_but_real_change_survives(engine):
    from types import SimpleNamespace
    layout={}
    rows=[dict(auto=True,selected={fid},side='N',key='N1',kind='window',window=[lo,hi],**{'from':1,'to':4,'width':3,'pitch':3})
          for fid,lo,hi in [('F1',.8,2.4),('F2',.82,2.42),('F3',1.2,2.6)]]
    b=SimpleNamespace(levels=[dict(id='F'+str(n),height=3.2,layout=layout) for n in (1,2,3)],rows={'N':rows},stats={})
    engine.repeat_rows(b)
    assert rows[0]['window']==rows[1]['window'] and rows[2]['window']==[1.2,2.6]


def test_10_virtual_hall_boundary_keeps_schematic_door(engine,landed):
    ws,B,M,_=landed(little())
    regions={r['id']:r for f in B['faces'] for r in f['regions']}
    doors=[o for o in B['openings'] if o['kind']=='door' and regions[o['regions'][0]].get('open')]
    assert len(doors)==4 and all(len(o['regions'])==2 and o['id'] not in M['openings'] for o in doors)
    html=(ws/'out/Sim-BIM.html').read_text(encoding='utf8')
    assert 'o.schematic?new THREE.LineDashedMaterial' in html


def test_scanned_door_arc_on_virtual_boundary_is_kept(engine):
    access=importlib.import_module('access')
    import shapely as sh
    wall=sh.LineString([(0,0),(4,0)]);arc=(1,sh.Point(2,0),1)
    for virtual in (False,True):
        layout=dict(cells={},routes={'廊'},unit_doors={'店':(1,4,'廊',wall,arc)},more_doors=[],
                    dashed={('店','廊'):[wall]} if virtual else {})
        calls=[]
        access.unit_doors(layout,[dict(kind='open',space='店',other_space='廊',p1=[0,0],p2=[4,0])],lambda *a,**kw:calls.append((a,kw)),None,{})
        assert len(calls)==int(virtual)


def test_11_interior_window_has_both_sides(engine,landed):
    _,B,M,_=landed(little())
    windows=[o for o in B['openings'] if o['kind']=='window' and len(o['regions'])==2]
    assert len(windows)==4 and all(o['id'] in M['openings'] for o in windows)


def test_12_links_skylight_and_group(engine,landed):
    d=little();d['levels']=[dict(id='G-F1',part='塔',h=3.2,plan='p'),dict(id='F2',part='塔',h=3.2,plan='top')]
    d['plans']['top']={'$ref':'p','skylights':[['店',[1,1,3,3]]]}
    d['escalators']=[[['G','店'],['F1','店']]]
    d['groups']=[dict(kind='suite',name='店廊',spaces=[['G','店'],['G','廊']])]
    _,B,_,_=landed(d)
    assert len(B['escalators'])==1 and len(B['groups'])==1
    assert any(o['kind']=='window' and len({v[2] for v in o['polygon']['outer']})==1 for o in B['openings'])


def test_13_part_uses_inferred_and_overridden(engine,landed):
    _,B,_,_=landed(little())
    assert B['parts'][0]['uses']==['retail','office']
    d=little();d['parts']={'塔':{'uses':['office']}}
    _,B,_,_=landed(d)
    assert B['parts'][0]['uses']==['office']
    d=little();d['plans']['p']['rooms']='plant.general';d['plans']['p'].pop('windows');d['plans']['p'].pop('doors');d['plans']['p'].pop('dashed')
    _,B,_,_=landed(d)
    assert B['parts'][0]['uses'][0]=='plant'


def test_14_internal_ledger_stays_out_and_guesses_are_readable(engine,landed):
    d=little();d['guesses']=['缺立面资料，北面按连续玻璃暂定。']
    ws,B,M,E=landed(d)
    assert not (ws/'out/uncertainties.json').exists()
    assert any(r['text']==d['guesses'][0] for r in E['assumptions'])
    assert importlib.import_module('strict').check(ws/'out')
    (ws/'out/uncertainties.json').write_text('[]')
    with pytest.raises(ValueError,match='内部清单'):
        importlib.import_module('strict').check(ws/'out')


def test_15_conflict_preserves_both_values_and_choice(engine,landed):
    d=little();text='甲图写三层，乙图写四层，按甲图三层建。'
    d['conflicts']=[{'say':text}]
    _,_,_,E=landed(d)
    assert [c['text'] for c in E['conflicts']]==[text]


def test_brief_stays_short_and_names_user_visible_assumptions(engine):
    brief=Path(__file__).resolve().parents[1]/'src/agent/decl/agent_brief.md'
    text=brief.read_text(encoding='utf-8-sig')
    assert len(text)<=6121
    assert '按地址补' not in text and '只写假定了什么、凭什么' in text
    assert '一个原因一条' in text and '先对原图核每一条' in text


def test_round2_north_tolerance_and_large_conflict(engine):
    assert engine.north_override(359.8,.1,True)==(None,False)
    assert engine.north_override(20,20.5,True)==(None,False)
    assert engine.north_override(20,21,True)==(None,True)
    assert engine.north_override(None,21,False)==(21,False)


def test_round2_zero_requires_datum_and_defaults_to_entry(engine,landed):
    d=little();d['levels'][0]['z']=1.5;d['about']={'zero':0}
    _,B,_,_=landed(d)
    assert B['site']['zero_level']==1.5
    assert all(all(z==1.5 for _,z in f['ground_line']) for f in B['facades'])
    d['facts']=[{'say':'水平基准 ±0.00','from':'Q1'}]
    _,B,_,_=landed(d)
    assert B['site']['zero_level']==0
    assert any(f['kind']=='floor' and any(r['boundary']=='ground' for r in f['regions']) for f in B['faces'])


def test_round2_mesh_wall_foot_is_sloped_and_cached(engine,tmp_path,monkeypatch):
    import numpy as np
    from types import SimpleNamespace
    site=importlib.import_module('site_info');prepare=importlib.import_module('prepare')
    path=tmp_path/'mesh.glb';path.touch()
    v=np.array([[0,0,.2],[10,0,1.2],[10,0,6],[0,0,6]])
    mesh=SimpleNamespace(_operation_parts=lambda *a:([(SimpleNamespace(faces=np.array([[0,1,2],[0,2,3]])),v,None)],None))
    monkeypatch.setattr(prepare,'MeshObservation',lambda p:mesh)
    pack=dict(mesh_path=str(path),mesh_frame=dict(yaw_degrees=0,translation_m=[0,0,0]))
    f=site.wall_ground(pack,tmp_path,3)
    assert f([0,0],[10,0],1.5)==[[0,.2],[10.,1.2]]
    monkeypatch.setattr(prepare,'MeshObservation',lambda p:pytest.fail('应复用纯测量缓存'))
    assert site.wall_ground(pack,tmp_path,3)([0,0],[10,0],1.5)==[[0,.2],[10.,1.2]]


def test_round2_one_part_warning_ignores_roof(engine):
    from types import SimpleNamespace
    import shapely as sh
    b=SimpleNamespace(levels=[dict(id='F'+str(i),template='p',part='主体',z=i*3,layout={'plan':{'out':sh.box(0,0,w,10)}}) for i,w in enumerate([20,20,10,10,2])],review=[])
    engine.part_hint(b)
    assert len(b.review)==1 and '200.0㎡' in b.review[0] and '100.0㎡' in b.review[0]
    b.review=[]
    for r in b.levels[2:4]:r['layout']['cells']={'设备':{'role':'plant.general'}}
    engine.part_hint(b)
    assert b.review==[]


def test_round2_unknown_uses_common_construction_and_uses_is_derived(engine,landed):
    d=little();d['materials']['floor']='unknown'
    _,B,M,E=landed(d)
    assert all(m['description'].lower()!='unknown' for m in M['entries'])
    assert any(m['category']=='concrete' for m in M['entries'])
    assert any(r['field']=='uses' and r['basis']=='derived' and B['parts'][0]['id'] in r['targets'] for r in E['records'])


def test_round2_brief_storefront_and_inputs(engine):
    text=(Path(__file__).resolve().parents[1]/'src/agent/decl/agent_brief.md').read_text(encoding='utf-8-sig')
    assert '招牌下沿' in text and '贴膜、拉帘的玻璃还是玻璃' in text and '"inputs":{"文件名":"是什么"}' in text


def test_round2_input_description_priority(engine):
    words=[{'text':'这是原件。a.png 是标准层平面。坐标另见说明。'}]
    assert engine.input_what('手写说明','a.png','png',words)=='手写说明'
    assert engine.input_what(None,'a.png','png',words)=='a.png 是标准层平面'
    assert engine.input_what(None,'b.png','png',words,True)=='平面图'
    assert engine.input_what(None,'b.glb','glb',words)=='三维模型'
    assert engine.input_what(None,'b.png','png',[])=='图片'
    assert engine.input_what(None,'b.pdf','pdf',[])=='文字资料'


def test_round2_soil_cut_rounding_preserves_regions(engine):
    import topology,shapely as sh
    pl=topology.Plane('wall',[[0,0,0],[0,5,0],[0,5,4],[0,0,4]])
    q=sh.Polygon([(0,0),(4.998,0),(4.9996,2),(4.9998,0),(5,0),(5,4),(0,4)])
    rows=topology.published_wall_parts(pl,q)
    assert rows and sum(p.area for p in rows)>19.99
    project=importlib.import_module('strict').projection()(pl.lift(pl.base))
    assert all(project(pl.lift(p)).is_valid for p in rows)
