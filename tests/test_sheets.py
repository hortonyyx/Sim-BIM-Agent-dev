"""Published geometry evidence; offline, without provider calls."""
from types import SimpleNamespace as R
import numpy as np
import shapely as sh
from PIL import Image, ImageDraw
from src.agent.decl.review.__main__ import model
from src.agent.decl.review import draw, inferred


def product():
    return dict(levels=[dict(id='L1',z=0)],floors=[dict(id='F1',label='G',level='L1',height=3)],
        spaces=[dict(id='S1',name='单元1',function='office.general',sections=[dict(z=0,height=3,outline=dict(outer=[[0,0],[5,0],[5,4],[0,4]]))]),
                dict(id='S2',name='走廊',function='circulation.general',sections=[dict(z=0,height=3,outline=dict(outer=[[5,0],[7,0],[7,4],[5,4]]))])],
        faces=[dict(id='W1',kind='wall',space='S1',polygon=dict(outer=[[5,0,0],[5,4,0],[5,4,3],[5,0,3]]),regions=[dict(id='W1.1',boundary='space',open=True,adjacent='W2.1')]),
               dict(id='W2',kind='wall',space='S2',polygon=dict(outer=[[5,4,0],[5,0,0],[5,0,3],[5,4,3]]),regions=[dict(id='W2.1',boundary='space',open=True,adjacent='W1.1')])],
        facades=[],openings=[],shades=[dict(id='H1',kind='screen',polygon=dict(outer=[[0,0,3],[5,0,3],[5,0,5],[0,0,5]]))])


def test_virtual_boundary_survives_adjacent_room_outline():
    data=draw.enrich(model(product()),product(),{});f=data.floors[0]
    im=Image.new('RGB',(200,150),'white');proj=lambda p:np.asarray(p)*20+10
    draw.boundaries(ImageDraw.Draw(im),f,proj)
    pixels=[im.getpixel((110,y)) for y in range(12,88)]
    assert (0,139,153) in pixels and (255,255,255) in pixels
    assert (255,32,49) not in pixels


def test_virtual_access_is_connected_but_missing_schematic_door_is_medium():
    data=draw.enrich(model(product()),product(),{});f=data.floors[0]
    issues=inferred.code_issues(data,{'G'})
    assert len(issues)==1 and issues[0]['大小']=='中'
    assert '缺示意门' in issues[0]['现在']
    assert '虚边界' in '\n'.join(draw.plan_rows(f))
    assert inferred.routes(f)[2]['S1']=={'S2'}


def test_published_shades_are_in_shell_and_table():
    from src.agent.decl.review.iso import shell
    p=product();data=draw.enrich(model(p),p,{})
    tri,_=shell(data)
    assert tri[:,:,2].max()==5
    assert 'h1 围屏 0.0–5.0米，标高3.0–5.0' in draw.shade_rows(data)[0]


def test_missing_floor_selection_keeps_ground_separate():
    groups=[(R(z=i,rooms=list(range(i+1))),[str(i)]) for i in range(7)]
    chosen=inferred.selected(groups)
    assert len(chosen)==3 and chosen[0] is groups[0]


def test_opening_prefixes_are_distinct():
    assert len({draw.PREFIX[k] for k in ('open','shutter','louver','door','window','curtain')})==6


def test_adjacent_curtain_pieces_stack_as_one_panel():
    from src.agent.decl.review.inspection import opening_groups, scoped_rows
    ops=[]
    for z,name in [(0,'F7'),(3,'F8')]:
        for x in (23,31,39):
            ops.append(R(actual_kind='curtain',kind='curtain',ident=str(len(ops)),
                level_z=z,level_names=[name],bottom=.42,upper=2.3,axis=0,
                v=np.array([[x,0,z+.42],[x+8,0,z+.42],[x+8,0,z+2.3],[x,0,z+2.3]])))
    groups=opening_groups(ops,lambda _: '玻璃')
    assert len(groups)==1 and len(groups[0])==6
    rows=scoped_rows(groups,[[0,0,60,10]],lambda x,z:(x,z),0,[],lambda _:'玻璃')
    assert len(rows)==1 and '23.0–47.0米，F7–F8' in rows[0]


def test_lift_stops_only_check_selected_storeys_and_merge():
    p=product()
    p['levels'] += [dict(id='L2',z=3),dict(id='L3',z=6)]
    p['floors'] += [dict(id='F2',label='F1',level='L2',height=3),dict(id='F3',label='RF',level='L3',height=3)]
    p['spaces'][0]['function']='shaft.lift'
    p['spaces'][0]['sections'][0]['height']=9
    p['spaces'][1]['sections'][0]['height']=9
    data=draw.enrich(model(p),p,{})
    data.building=R(cores={'lift':('shaft.lift',sh.box(0,0,5,4),'p')},
        plans={'p':dict(specs={'lift':dict(stops=['F1'])})},aliases={},
        levels=[dict(id=n,label=n,z=z,part='a') for n,z in [('G',0),('F1',3),('RF',6)]])
    issues=inferred.code_issues(data,set())
    assert len(issues)==1
    assert 'F1没有电梯门' in issues[0]['现在']
    assert 'G没有' not in issues[0]['现在'] and 'RF' not in issues[0]['现在']


def test_room_table_has_neighbors_and_no_separate_door_rows():
    p=product();data=draw.enrich(model(p),p,{})
    rows=draw.plan_rows(data.floors[0])
    assert len(rows)==2 and '虚边界：r2' in rows[0]
    assert '(' not in rows[0] and '门：无' in rows[0]


def test_curtain_origin_propagates_from_source_row():
    p=product();p['facades']=[dict(id='E1',baseline=[[0,0],[7,0]])]
    p['faces']=[dict(id='W1',kind='wall',space='S1',polygon=dict(outer=[[0,0,0],[7,0,0],[7,0,3],[0,0,3]]),
        regions=[dict(id='W1.1',boundary='outdoor',facade='E1'),dict(id='W1.2',boundary='outdoor',facade='E1')])]
    p['openings']=[dict(id='O'+str(i),kind='window',origin='U1',regions=[rid],
        polygon=dict(outer=[[x,0,.4],[x+2,0,.4],[x+2,0,2.3],[x,0,2.3]])) for i,(x,rid) in enumerate([(0,'W1.1'),(2,'W1.2'),(4,'W1.2')])]
    m=dict(entries=[dict(id='M1',category='glass_opaque')],regions={'W1.1':dict(exterior='M1')})
    data=draw.enrich(model(p),p,m,{'O0':'curtain'})
    assert len(data.ops)==3 and all(o.kind=='curtain' for o in data.ops)


def test_void_and_whole_open_outdoor_region_are_in_plan():
    p=product();p['faces'][0]['regions']=[dict(id='W1.1',boundary='outdoor',open=True)]
    data=draw.enrich(model(p),p,{})
    f=data.floors[0]
    assert any(o.kind=='open' and o.pair==['S1'] for o in f.links)
    assert '对外：敞口 4.0米' in draw.plan_rows(f)[0]
    im=Image.new('RGB',(200,150),'white')
    draw.plan_links(ImageDraw.Draw(im),f,lambda p:np.asarray(p)*20+10)
    assert any(im.getpixel((110,y))!= (255,255,255) for y in range(12,88))


def test_explicit_window_source_beats_opaque_neighbor():
    p=product();data=draw.enrich(model(p),p,{})
    # Source classification is authoritative even when a host has opaque cladding.
    p['facades']=[dict(id='E1',baseline=[[0,0],[5,0]])]
    p['faces'][0]['regions']=[dict(id='W1.1',boundary='outdoor',facade='E1')]
    p['openings']=[dict(id='O1',kind='window',regions=['W1.1'],polygon=dict(outer=[[0,0,.3],[2,0,.3],[2,0,2.2],[0,0,2.2]]))]
    m=dict(entries=[dict(id='M',category='glass_opaque')],regions={'W1.1':dict(exterior='M')})
    data=draw.enrich(model(p),p,m,{'O1':'window'})
    assert data.ops[0].kind=='window'


def test_curtain_different_heights_split():
    from src.agent.decl.review.inspection import opening_groups, scoped_rows
    ops=[]
    for x,X,low in [(0.7,7.5,1.3),(7.5,26.6,0),(26.6,33.1,1.3)]:
        ops.append(R(actual_kind='curtain',ident=str(x),level_z=70,level_names=['F20'],bottom=low,upper=2.84,axis=0,has_band=True,
            v=np.array([[x,0,70+low],[X,0,70+low],[X,0,72.84],[x,0,72.84]])))
    groups=opening_groups(ops,lambda _: '玻璃')
    assert len(groups)==3
    rows=scoped_rows(groups,[[0,69,34,74]],lambda x,z:(x,z),0,[],lambda _:'玻璃')
    assert sum('1.30–2.84' in r for r in rows)==2


def test_recheck_includes_numbers_findings_and_decision_without_unrelated_issues():
    from src.agent.inspection import recheck_text
    issue=dict(在哪='首层',现在='封口',应该='敞开',凭什么='原图',大小='大',把握='高')
    q=dict(id='numbers',scope=dict(global_scope=True,kind='numbers'),text='完整短表')
    ledger=[dict(issue,题号='numbers',状态='驳回',处置=dict(决定='驳回',说明='成品本来就是敞口'))]
    text=recheck_text(q,[dict(题号='numbers',问题=[issue]),dict(题号='roof',问题=[dict(issue,在哪='无关屋顶')])],ledger)
    assert '主笔：驳回' in text and '成品本来就是敞口' in text
    assert '无关屋顶' not in text and text.endswith('完整短表')


def test_unit_door_to_another_unit_reports_nearest_corridor():
    p=product()
    p['spaces'].insert(1,dict(id='S3',name='单元2',function='office.general',sections=[dict(z=0,height=3,outline=dict(outer=[[-2,0],[0,0],[0,4],[-2,4]]))]))
    p['faces'][0]['regions'][0].pop('open')
    p['faces'][1]['regions'][0].pop('open')
    p['faces'].append(dict(id='W3',kind='wall',space='S3',polygon=dict(outer=[[0,0,0],[0,4,0],[0,4,3],[0,0,3]]),regions=[dict(id='W3.1',boundary='space')]))
    p['openings']=[dict(id='O1',kind='door',regions=['W1.1','W3.1'],polygon=dict(outer=[[0,1,0],[0,2,0],[0,2,2],[0,1,2]]))]
    data=draw.enrich(model(p),p,{})
    issues=inferred.code_issues(data,{'G'})
    assert len(issues)==1 and '通到单元2' in issues[0]['现在']
    assert '最近走廊边界' in issues[0]['现在'] and '差5.0米' in issues[0]['现在']


def test_source_rows_distinguish_loading_from_open_and_window():
    p=product()
    vertices=[[0,0,0],[0,2,0],[0,2,2],[0,0,2]]
    p['openings']=[dict(id='O1',kind='void',regions=[],polygon=dict(outer=vertices))]
    raw=[dict(kind='open',exterior=True,vertices=vertices,purpose='装卸',source_refs=['mesh: West Wg2'])]
    draft=dict(facades={'W':[dict(use='Wg2',**{'as':'loading'})]})
    assert draw.opening_sources(p,raw,draft)=={'O1':'loading'}
    raw[0]['purpose']='';raw[0]['source_refs']=['mesh: West W[0]']
    draft['facades']['W']=[dict(window=[.3,2.2],exact=True)]
    assert draw.opening_sources(p,raw,draft)=={'O1':'window'}


def test_common_rule_tolerances_and_material_open_note():
    from src.agent.decl.review.inspection import RULE
    assert '0.2米以内不算问题' in RULE
    assert '净高和层高、房间面积和建筑面积不能直接比' in RULE
    p=product();p['faces'][0]['regions']=[dict(id='W1.1',boundary='outdoor',facade='E1')]
    p['facades']=[dict(id='E1',baseline=[[5,0],[5,4]])]
    p['openings']=[dict(id='O1',kind='void',regions=['W1.1'],polygon=p['faces'][0]['polygon'])]
    text='\n'.join(inferred.materials(p,{},{}))
    assert '敞口（开着，看到的是里面）' in text
