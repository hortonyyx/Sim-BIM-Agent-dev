"""声明修正的离线回归；在引擎根目录运行，不需要模型或真实资料。"""
import importlib
import json
from types import SimpleNamespace as R

import numpy as np
from PIL import Image, ImageDraw
import pytest
import shapely as sh


@pytest.fixture
def api(monkeypatch):
    package = importlib.import_module('src.agent.decl.engine')
    monkeypatch.syspath_prepend(next(iter(package.__path__)))
    names = ('public', 'access', 'plan_doors', 'blocks', 'records', 'facade',
             'shells', 'authoring', 'transom', 'infill')
    return R(**{name: importlib.import_module(name) for name in names})


def cell(p, role='office.general', base='房', **kw):
    return dict(p=p, role=role, base=base, core=False, rest=False, **kw)


def field(api, doors=(), walls=()):
    im = Image.new('L', (240, 200), 255)
    pen = ImageDraw.Draw(im)
    for points, width in walls:
        pen.line([(20*x, 200-20*y) for x, y in points], fill=50, width=width)
    return api.public.Field((np.asarray(im), 20, 0, 10), list(doors), np.eye(3))


def test_corridor_spur(api):
    # 同一条回廊包着窄刺的两边。
    body = sh.box(0, 0, 10, 10)
    spur = sh.box(10, 4, 12, 4.3)
    cells = {'房': cell(body.union(spur)),
             '廊': cell(sh.box(10, 0, 14, 10).difference(spur), 'circulation.corridor')}
    cells['廊']['rest'] = True
    api.public.refine({'block_names': {'1': '房'}}, cells, field(api))
    assert cells['房']['p'].equals(body)
    assert cells['廊']['p'].covers(spur)
    assert sum(c['p'].area for c in cells.values()) == pytest.approx(140)


def narrow_cells(neighbor='office.general', owner='office.general'):
    body = sh.box(0, 0, 8, 8)
    tail = sh.box(8, 3, 11, 3.3)
    cells = {'房': cell(body.union(tail), owner),
             '廊': cell(sh.box(8, 0, 11, 3), 'circulation.corridor'),
             '邻': cell(sh.box(8, 3.3, 11, 7), neighbor)}
    return cells, body, tail


def apply_public(api, cells, tmp_path, monkeypatch):
    # 走既有入口，回退新增的 strips 后仍能运行到几何断言。
    Image.new('L', (8, 8), 255).save(tmp_path/'sheet.png')
    data = (np.full((200, 240), 255, np.uint8), 20, 0, 10)
    monkeypatch.setattr(api.plan_doors, 'raster', lambda *args: data)
    plan = dict(raw={}, c=dict(file='sheet.png', to_world=np.eye(3)))
    layout = dict(plan=plan, cells=cells, removed=[])
    b = R(pack=dict(drawings=[dict(file='sheet.png', id='图', doors=[])]),
          levels=[dict(template='p', layout=layout)], settled=False,
          layout_cells=lambda k, p, c, r: dict(cells=c))
    api.public.apply(b, tmp_path)
    return layout['cells']


def test_strip_between(api, tmp_path, monkeypatch):
    cells, body, tail = narrow_cells()
    cells = apply_public(api, cells, tmp_path, monkeypatch)
    assert cells['房']['p'].equals(body)
    assert cells['廊']['p'].covers(tail)


def test_tail_any(api, tmp_path, monkeypatch):
    cells, body, tail = narrow_cells('stair.general')
    cells = apply_public(api, cells, tmp_path, monkeypatch)
    assert cells['房']['p'].equals(body)
    assert cells['廊']['p'].covers(tail)


def test_hall_tail(api, tmp_path, monkeypatch):
    cells, body, tail = narrow_cells('shaft.general', 'circulation.lobby')
    cells = apply_public(api, cells, tmp_path, monkeypatch)
    assert cells['房']['p'].equals(body)
    assert cells['廊']['p'].covers(tail)


def test_hall_reach(api):
    cells = {'廊': cell(sh.box(0, 4, 6, 6), 'circulation.corridor', base='廊'),
             '房': cell(sh.box(6, 0, 12, 10))}
    door = dict(pt=sh.Point(8, 5), axis=1, width=.9, id='d1', dashed=False)
    ink = [([(0, 4), (8, 4), (8, 4.5)], 2),
           ([(0, 6), (8, 6), (8, 5.5)], 2)]
    api.public.refine({'block_names': {'1': '房'}}, cells, field(api, [door], ink))
    assert cells['廊']['p'].bounds == (0, 4, 8, 6)
    assert sum(c['p'].area for c in cells.values()) == pytest.approx(72)


def test_dash_near(api):
    faces = [sh.box(1, 1, 7, 4), sh.box(1, 4, 7, 7)]
    gray = np.full((180, 180), 255, np.uint8)
    for x in range(20, 140, 12):
        gray[85:88, x:x+6] = 30  # 边线偏离虚线三十厘米。
    inv = np.array([[20, 0, 0], [0, 20, 0], [0, 0, 1]])
    assert len(api.blocks.virtual_edges(faces, inv, gray)) == 1
    gray[79:82, 20:140] = 30
    assert not api.blocks.virtual_edges(faces, inv, gray)


def crack():
    p = sh.box(0, 0, 4, 4)
    q = sh.union_all([sh.box(4, 0, 4.25, 4), sh.box(4, 4, 8, 8)])
    return p, q, sh.LineString([(4, 0), (4, 4)])


def test_door_room(api):
    # 两间都有宽敞主体，但共墙外侧只是一条窄缝。
    p, q, wall = crack()
    cells = {'梯': cell(p, 'stair.general'), '廊': cell(q, 'circulation.corridor')}
    layout = dict(cells=cells, plan={'raw': {}}, isolated=set(), has_halls=True)
    b = R(aperture_details={})
    level = dict(layout=layout, owners={'廊': 's1'}, opens=[
        dict(kind='door', space='廊', other_space=None, id='d1')])
    calls = []
    api.access.connect(b, level, lambda *args: calls.append(args), lambda *args: None)
    assert not calls


def test_door_room3(api):
    p, q, _ = crack()
    layout = dict(plan={'raw': {}}, cells={
        '梯': cell(p, 'stair.general'), '廊': cell(q, 'circulation.corridor')})
    assert '廊' not in api.access.routes(layout)
    assert layout['isolated'] == {'廊'}


def test_door_reach(api):
    cells = {'梯': cell(sh.box(0, 1, 4, 6), 'stair.general'),
             '廊': cell(sh.box(4, 1, 8, 6), 'circulation.corridor')}
    symbol = dict(pt=sh.Point(3.42, 3), axis=1, width=.9, id='d1', dashed=False)
    layout = dict(plan={'raw': {}}, cells=cells, field=field(api, [symbol]))
    assert len(api.plan_doors.assign(layout)) == 1
    symbol['dashed'] = True
    assert not api.plan_doors.assign(dict(plan={'raw': {}}, cells=cells, field=field(api, [symbol])))


def test_swing_reach(api, monkeypatch):
    wall = sh.LineString([(3, 1), (3, 5)])
    def arc(gray, inv, w, dashed=False):
        return (1, sh.Point(3.4, 3), .9) if abs(w.centroid.x-3.4) < .01 else None
    monkeypatch.setattr(api.access, '_swing', arc)
    hit = api.access.swing(np.zeros((1, 1)), np.eye(3), wall)
    assert hit and hit[1].distance(sh.Point(3, 3)) < 1e-6
    assert api.access.swing(np.zeros((1, 1)), np.eye(3), wall, True) is None


@pytest.fixture
def review(api):
    return importlib.import_module('src.agent.decl.review.inferred')


def floor(name, z, rooms, links=()):
    return R(name=name, names=[name], z=z, h=3, rooms=rooms, links=list(links),
             virtual=[], data=R(regions={}))


def room(ident, p, code, name=None):
    return R(ident=ident, p=p, code=code, name=name or ident, z=0, end=9)


def link(*pair, kind='door'):
    return R(pair=list(pair), kind=kind, line=[(4, 1), (4, 2)])


def test_door_room2(review):
    rooms = [room('梯', sh.box(0, 0, 4, 4), 'stair.general'),
             room('店', sh.box(4, 0, 8, 4), 'retail.general')]
    data = R(floors=[floor('G', 0, rooms, [link('梯', '店'), link('店')])])
    issues = review.code_issues(data, set())
    issue = next((q for q in issues if q['现在'].startswith('楼梯出口；')), None)
    assert issue is not None
    assert issue['大小'] == '中' and '不穿过店铺' in issue['应该']
    data.floors[0].links.append(link('梯'))
    assert not any(q['现在'].startswith('楼梯出口；') for q in review.code_issues(data, set()))


def test_stair_toilet(review):
    rooms = [room('梯', sh.box(0, 0, 4, 4), 'stair.general'),
             room('厕', sh.box(4, 0, 8, 4), 'service.toilet')]
    data = R(floors=[floor('G', 0, rooms, [link('梯', '厕')])])
    issues = review.code_issues(data, set())
    assert any(q['现在'].startswith('楼梯门开错；') and q['大小'] == '大' for q in issues)
    rooms[1].code = 'circulation.corridor'
    assert not any(q['现在'].startswith('楼梯门开错；') for q in review.code_issues(data, set()))


def test_door_seat(review):
    lift = room('井', sh.box(0, 0, 4, 4), 'shaft.lift')
    hall = room('廊', sh.box(4, 0, 8, 4), 'circulation.corridor')
    upper = room('上廊', hall.p, hall.code, '廊')
    data = R(floors=[floor('G', 0, [lift, hall], [link('井', '廊'), link('廊')]),
                     floor('F1', 3, [lift, upper])])
    issues = review.code_issues(data, set())
    assert len(issues) == 1
    assert '别层的门在(4.0,1.5)，这层那里是 廊' in issues[0]['现在']


def test_shaft_front(review):
    stair = room('梯', sh.box(0, 0, 4, 4), 'stair.general')
    hall = room('厅', sh.box(4, 0, 8, 4), 'circulation.lobby')
    data = R(floors=[floor('G', 0, [stair, hall], [link('梯', '厅'), link('厅')]),
                     floor('F1', 3, [stair, hall])])
    issues = review.code_issues(data, set())
    assert len(issues) == 1 and '挑空的上半截' in issues[0]['现在']
    assert '井梯口 2 米以外' in issues[0]['现在']


def test_rest_front(api):
    out = sh.box(0, 0, 10, 10)
    cells = {'厅': cell(sh.box(1, 0, 6, 10), 'circulation.lobby')}
    gap = out.difference(cells['厅']['p'])
    b = R(data={'facades': {'W': [{'door': [4, 6]}]}}, levels=[], stats={}, review=[])
    left = api.records.merge_rest(b, 'p', {'raw': {}}, cells,
                                  list(sh.get_parts(gap)), ('余', 'office.general'), out)
    assert cells['厅']['p'].covers(sh.box(0, 0, 1, 10))
    assert cells['厅']['p'].area + sum(p.area for p in left) == pytest.approx(100)


def test_multi_front(api):
    out = sh.box(0, 0, 10, 10)
    cells = {'厅': cell(sh.box(1, 0, 6, 10), 'circulation.lobby', over=True),
             '余': cell(out.difference(sh.box(1, 0, 6, 10)))}
    # 使用连通的余区，避免把两块余区伪装成一间。
    cells['厅']['p'] = sh.box(.5, 1, 6, 10)
    cells['余']['p'] = out.difference(cells['厅']['p'])
    cells['余'].update(rest=True, base='余')
    plan = dict(raw={}, out=out)
    layout = dict(plan=plan, cells=cells, removed=[])
    b = R(levels=[dict(template='p', layout=layout)], settled=False,
          data={'facades': {}}, layout_cells=lambda k, p, c, r: dict(cells=c))
    # 旧流程没有这个后处理；退回时按原流程保留布局，仍比较实际几何。
    margins = getattr(api.public, 'margins', lambda b: None)
    margins(b)
    assert layout['cells']['厅']['p'].covers(sh.box(0, 1, .5, 10))
    assert sum(c['p'].area for c in layout['cells'].values()) == pytest.approx(100)


def test_main_door(api):
    p = sh.union_all([sh.box(0, 0, 2, 8), sh.box(2, 2, 8, 8), sh.box(8, 0, 10, 8)])
    cells = {'厅': cell(p, 'circulation.lobby')}
    opens = [dict(id='glass', space='厅', other_space=None, kind='window', p1=[2, 2], p2=[8, 2], z=[0, 3]),
             dict(id='side', space='厅', other_space=None, kind='door', p1=[0, 3], p2=[0, 4], z=[0, 2.4])]
    ranking = {'glass': dict(aperture='curtain', purpose='大堂', side='S')}
    doors = list(api.facade.storefronts(cells, opens, ranking))
    assert len(doors) == 1 and doors[0][1].length == pytest.approx(1.5)
    assert sh.LineString([(2, 2), (8, 2)]).covers(doors[0][1])


def test_ground_void(api):
    valid = np.ones((50, 80), bool)
    valid[:12] = False
    gray = np.broadcast_to((60+50*(np.arange(50) % 2))[:, None], (50, 80)).astype(float)
    info = dict(scale=10, valid=valid, g=gray, street=0)
    boxes = [dict(kind='opening', x=[1, 4], z=[0, 3], default='待认')]
    api.infill.street('S', info, boxes)
    assert boxes[0]['default'] == '待认'  # 路面外的横纹不能判卷闸。
    valid[:] = True
    api.infill.street('S', info, boxes)
    assert boxes[0]['default'] == 'loading'


def shell_case(api, ref):
    # 三段纯矩形截面，上层底部只有一小截较宽。
    rows = []
    for z, width in [([0, 3], 10), ([3, 3.4], 10), ([3.4, 6], 8)]:
        rows.append(dict(z=z, area=width*8, polygons=[
            dict(outer=[[0, 0], [width, 0], [width, 8], [0, 8]], holes=[])]))
    b = R(data={'plans': {'p': {'outline': ref}}}, facts=[], review=[],
          levels=[dict(id='G', z=0, height=3, template='p', part='主体'),
                  dict(id='F1', z=3, height=3, template='p', part='主体')],
          pack=dict(drawings=[], outlines=rows, roof_edges=[],
                    storey_geometry=dict(roofs=[], exposed_roofs=[], decks=[])))
    b.outline = importlib.import_module('declare').Building.outline.__get__(b)
    return b


def test_mesh_plain(api):
    b = shell_case(api, 'mesh')
    api.shells.assign(b)
    upper = b.levels[1]['template']
    assert upper != b.levels[0]['template']
    assert b.outline(b.data['plans'][upper]['outline']).area == 64


def test_own_section(api):
    b = shell_case(api, 'mesh@3.2')
    api.shells.assign(b)
    upper = b.levels[1]['template']
    assert b.outline(b.data['plans'][upper]['outline']).area == 64
    assert any('只切到本层一小截' in s for s in b.review)


def test_column_evidence(api):
    levels = [dict(id='F'+str(i), z=i*3, height=3) for i in range(3)]
    boxes = [dict(kind='window', x=[x, x+1.5], z=[l['z']+.6, l['z']+2.4])
             for l in levels for x in (1, 4, 7, 10)]
    own = boxes[4]
    own['x'] = [1.4, 2.9]
    records = [dict(side='S', boxes=boxes)]
    bounds = [[0, 0, 0], [12, 8, 9]]
    gray = np.full((448, 568), 220., dtype=float)
    _, at = api.transom.camera(bounds, 'S', gray.shape[::-1])
    a, b = at(1.4, 5.4), at(2.9, 3.6)
    gray[int(a[1]):int(b[1]), int(a[0]):int(b[0])] = 50
    api.transom.normalize_windows(records, levels, {'S': Image.fromarray(gray.astype('uint8'))}, bounds)
    assert own['x'] == [1.4, 2.9]  # 让出的条带确实是玻璃。
    api.transom.normalize_windows(records, levels)
    assert own['x'] == [1., 2.5]


def test_sheet_open(api):
    draw = importlib.import_module('src.agent.decl.review.draw')
    vertices = [[0, 0, 0], [3, 0, 0], [3, 0, 3], [0, 0, 3]]
    product = dict(openings=[dict(id='o1', polygon=dict(outer=vertices))])
    source = [dict(kind='window', exterior=True, vertices=vertices,
                   source_refs=['inference: South S[0]'])]
    draft = dict(facades={'S': [dict(door=[0, 3])]})
    assert draw.opening_sources(product, source, draft) == {'o1': 'window'}
    source[0]['kind'] = 'void'
    assert draw.opening_sources(product, source, draft) == {'o1': 'open'}


def test_patch_spur(api):
    topology = importlib.import_module('topology')
    delivery = importlib.import_module('delivery')
    vertices = [[0, 0, 0], [4, 0, 0], [4, 0, 3], [0, 0, 3]]
    plane = topology.Plane('wall', vertices)
    regions = {'r1': ({}, dict(kind='wall'), plane, plane.base)}
    good = dict(region='r1', slot='exterior', entry='m1', polygon=plane.lift(sh.box(0, 0, 1, 1)))
    bad = dict(good, polygon=dict(outer=[[0, 0, 0], [1, 0, 1], [0, 0, 1], [1, 0, 0]]))
    materials = dict(entries=[dict(id='m1')], regions={}, openings={}, shades={}, patches=[bad, good])
    ev = delivery.Evidence(dict(records=[], assumptions=[], conflicts=[]), dict(warn=set()))
    api.authoring.apply_materials(R(levels=[], data={}, stats={}, pack={}),
                                 dict(floors=[], spaces=[], shades=[]), materials, ev, regions, {})
    assert len(materials['patches']) == 1
    assert materials['patches'][0]['polygon'] == good['polygon']
    assert materials['patches'][0]['id'] == 'N1'


def test_code_recheck(api, tmp_path, monkeypatch):
    inspection = importlib.import_module('src.agent.inspection')
    Questions = importlib.import_module('src.agent_runtime.questions').Questions
    issue = dict(在哪='F1 单元', 现在='单元无入口', 应该='设置门', 凭什么='平面', 大小='大', 把握='高')
    rounds = []
    def generate(run, out, code_only=False):
        rounds.append(code_only)
        inspection.save(out/'code-findings.json', [issue] if len(rounds) < 3 else [])
        return [] if code_only else [dict(id='unpictured', text='核通路', signature='v1', images=[], scope={})]
    asked = []
    def ask(self, questions):
        asked.extend(q['id'] for q in questions)
        for q in questions:
            inspection.save(self.path(q), dict(text=json.dumps(dict(问题=[dict(issue, 在哪='G 大门')], 看不清=[]))))
        self.answers = self.load_answers()
    monkeypatch.setattr(inspection, 'generate', generate)
    monkeypatch.setattr(Questions, 'ask', ask)
    inspection.save(tmp_path/'out/building.json', {})
    inspection.inspect(tmp_path, {}, dict(rev=1))
    second = inspection.inspect(tmp_path, {}, dict(rev=2))
    assert rounds == [False, True] and asked == ['unpictured']
    assert not second['issues']
    ledger = inspection.load(tmp_path/'inspection/issues.json')
    assert next(r for r in ledger if r['题号'] == 'unpictured')['状态'] == '已交改'
    assert second['stop_reason'] == '代码查出的大错没有减少，留底交稿'


def test_inferred_question(api, tmp_path, monkeypatch):
    inspection = importlib.import_module('src.agent.decl.review.inspection')
    # 只测出题；模型成品和声明解析已有独立测试，这里提供一个无图单层。
    p = dict(levels=[dict(id='l1', z=0)], floors=[dict(id='f1', label='G', level='l1', height=3)],
             spaces=[dict(id='s1', name='大厅', function='circulation.lobby', sections=[
                 dict(z=0, height=3, outline=dict(outer=[[0, 0], [8, 0], [8, 6], [0, 6]]))])],
             faces=[], openings=[], facades=[], shades=[])
    for name, data in [('pack/pack.json', dict(drawings=[], bounds=[[0, 0, 0], [8, 6, 3]])),
                       ('out/building.json', p), ('building.json', {})]:
        path = tmp_path/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding='utf8')
    building = R(levels=[dict(id='G', template='p', z=0)], plans={'p': {'c': None}}, rows={})
    monkeypatch.setattr(inspection.declare, 'Building', lambda *args: building)
    monkeypatch.setattr(inspection.rescue, 'defaults', lambda *args: None)
    qs = inspection.generate(tmp_path, tmp_path/'sheets')
    question = next(q for q in qs if q['id'] == 'unpictured')
    assert '推断可有多解，说得通就不报' in question['text']
    assert '开口是玻璃、卷帘还是门由立面那几题判，这里不判' in question['text']
    assert '楼梯首层能否出去' in question['text']


def test_band_cover(api, tmp_path):
    declare = importlib.import_module('declare')
    draft = dict(levels=[dict(id='G', h=4, plan='p')],
                 plans={'p': dict(outline=[0, 0, 8, 6], rooms='office.general')},
                 facades={})
    pack = dict(drawings=[], outlines=[], bounds=None, mesh_frame=None,
                storey_geometry=dict(roofs=[], exposed_roofs=[], decks=[]))
    b = declare.Building(draft, pack)
    b.layout()
    # 候选只覆盖部分层高，板带也不能扩到层顶。
    b.rows['S'] = [dict(kind='curtain', aperture='curtain', key='玻璃', side='S',
                        selected={'G'}, auto=True, confidence=.9, purpose='',
                        glass_z=[0, 2.8], spandrel=.6, **{'from': 0, 'to': 8})]
    api.facade.openings(b, tmp_path)
    bands = b.stats.get('opaque_bands', [])
    assert not bands
    assert any(o['kind'] == 'window' and o['z'] == [0, 2.8] for o in b.levels[0]['opens'])


def test_last_rejected_candidate_is_removed(api):
    """整面唯一的候选被贴图否掉时，不能留在结果里。"""
    valid = np.ones((50, 80), bool)
    valid[:20] = False
    info = dict(scale=10, valid=valid, g=np.full((50, 80), 100.), rgb=np.full((50, 80, 3), 100.), lintel=4, street=0)
    box = dict(kind='opening', x=[1, 4], z=[0, 3], default='open', confidence=.5)
    pack = {}
    result = api.infill.refine(pack, {'S': info}, {'S': [dict(id='S1', kind='opening', boxes=[box])]})
    assert not [b for row in result['S'] for b in row['boxes']]
    assert [row['id'] for row in pack['retired_rows']] == ['S1']


def test_partial_progress_counts_places(review):
    """三部电梯缺门改成剩一部，条数一样，处数少了，算有进步。"""
    line = lambda n: '电梯井：G没有电梯门；定位：' + '；'.join(f'G 电梯井 {i} 横向1.0–2.0米、纵向3.0–4.0米' for i in range(n))
    assert review.places([line(3)]) == 3 and review.places([line(1)]) == 1
    assert review.places(['G 没有对外的门', line(2)]) == 3


def test_picked_windows_count_within_one_storey(api):
    """一组编号跨两层、存放顺序也乱时，点名第几个仍按同一层里的坐标数。"""
    from bays import rank, select
    box = lambda x, z: dict(x=[x, x + 1], z=[z, z + 1])
    row = dict(boxes=[box(9, 1), box(3, 1), box(6, 5), box(0, 5), box(6, 1)])
    assert [rank(row, b) for b in row['boxes']] == [3, 1, 2, 1, 2]
    assert [b['x'][0] for i, b in enumerate(row['boxes']) if select(row, b, i, dict(only=[1]))] == [3, 0]


def test_garage_without_a_way_out(review):
    """没有平面的首层：车库只有人行门不算能开出去；和有车口的车库敞开相通才算。"""
    wide = lambda *pair, kind='loading': R(pair=list(pair), kind=kind, line=[(0, 0), (3, 0)])
    rooms = [room('车甲', sh.box(0, 0, 10, 10), 'parking.general'), room('车乙', sh.box(10, 0, 20, 10), 'parking.general'),
             room('堂', sh.box(20, 0, 30, 10), 'circulation.lobby')]
    def found(links, pictured=()):
        issues = review.code_issues(R(floors=[floor('G', 0, rooms, links)]), set(pictured))
        return [q for q in issues if q['现在'].startswith('停车库开不进车')]
    issue, = found([wide('车甲'), link('车乙', '堂'), wide('堂')])
    assert issue['大小'] == '大' and '车乙' in issue['现在'] and '车甲' not in issue['现在']
    assert not found([wide('车甲'), wide('车甲', '车乙', kind='open')])
    assert not found([link('车乙', '堂')], pictured=['G'])


def test_upper_windows_can_be_picked_and_losses_are_told(api):
    """上部窗排也能点名；没用上的立面项和门要排进回执，重叠的门不占地方。"""
    from bays import validate_selection
    from digest import digest
    validate_selection(dict(only=[2]), dict(boxes=[{}, {}]))
    with pytest.raises(ValueError):
        validate_selection(dict(only=[3]), dict(boxes=[{}, {}]))
    filler = [f'别的提醒 {i}' for i in range(9)]
    said = digest([*filler, '已去掉立面项 facades.E[0]，原因 编号不对', '已去掉门 甲，原因 洞口重叠', '已去掉门 乙，原因 两房无共墙'])
    assert 'facades.E[0]' in said[0] and '门 乙' in said[0] and not any('门 甲' in s for s in said[:1])


def test_low_top_storey_becomes_a_roof_step(api):
    """屋顶高出不到 1.5 米的一截并成同层高低两段；别处点到这层时只提醒，不改。"""
    import roofstep
    def doc(**kw):
        return R(review=[], data=dict(levels=[dict(id='F1', h=3, plan='a'), dict(id='RF', part='塔', z=6, h=3.4, plan='low'),
                                              dict(id='RF1', part='塔', z=9.4, h=.9, plan='high')],
                                      plans=dict(a={}, low={}, high={}), materials=dict(wall=[dict(say='灰', part='塔')]), **kw))
    b = doc()
    roofstep.fold(b)
    top = b.data['levels'][-1]
    assert (top['id'], top['part'], top['z'], top['h'], top['plan']) == ('RF', '塔高段', 6, 4.3, 'high')
    assert [r['part'] for r in b.data['materials']['wall']] == ['塔', '塔高段'] and '不算一层' in b.review[0]
    named = doc(facades=dict(N=[dict(door=[1, 2], levels='RF1')]))
    roofstep.fold(named)
    assert named.data['levels'][-1]['id'] == 'RF1' and '改法' in named.review[0]
    other = doc(facades=dict(N=[dict(door=[1, 2], levels='RF')]))
    roofstep.fold(other)
    assert other.data['levels'][-1]['id'] == 'RF'


def test_entrance_glass_runs_through_the_slab(api):
    """高过首层的大门玻璃接着做到上一层；停在首层的不多做。"""
    from cladding import floors
    levels = [dict(id='G', z=0, height=4), dict(id='F1', z=4, height=3.6), dict(id='F2', z=7.6, height=3.6)]
    tall = list(floors(dict(kind='opening', x=[0, 9], z=[0, 5.9]), levels, 0, True))
    assert [(l['id'], lo, hi) for l, lo, hi in tall] == [('G', 0, 4), ('F1', 0, 1.9)]
    assert [l['id'] for l, _, _ in floors(dict(kind='opening', x=[0, 9], z=[0, 4.3]), levels, 0, True)] == ['G']


def test_half_pitch_guess_is_not_a_missing_window(api):
    """按节距推的候选和量到的窗叠在一起，就不再建议补窗。"""
    from cladding import clashes
    real = [dict(side='W', x=[0, 1.9], z=[6, 8]), dict(side='W', x=[3, 4.9], z=[6, 8])]
    guess = lambda a, b, side='W': dict(side=side, x=[a, b], z=[6, 8.2], row_added=True)
    assert clashes(guess(1.7, 3.2), real) and not clashes(guess(5.9, 7.8), real) and not clashes(guess(1.7, 3.2, 'E'), real)


def test_dashed_boundary_survives_small_shifts(api):
    """单元边被核心筒对齐挪了 5 厘米，整条虚线仍算两间之间的分界；隔开的不算。"""
    line = sh.LineString([(0, 0), (0, 10)])
    left = sh.box(-5, 0, 0, 10)
    right = sh.union_all([sh.box(0, 7, 5, 10), sh.box(.05, 0, 5, 7)])
    assert api.blocks.along(line, left, right).length == pytest.approx(10)
    assert api.blocks.along(line, left, sh.box(1, 0, 5, 10)).length == 0


def test_lifts_reached_from_the_door(review):
    """没有平面的首层：大堂要走得到每部电梯，不能穿店铺。"""
    rooms = [room('堂', sh.box(0, 0, 10, 10), 'circulation.lobby'), room('廊', sh.box(20, 0, 30, 10), 'circulation.general'),
             room('店', sh.box(10, 0, 20, 10), 'retail.general'), room('梯甲', sh.box(2, 10, 4, 12), 'shaft.lift'),
             room('梯乙', sh.box(22, 10, 24, 12), 'shaft.lift')]
    base = [link('堂'), link('堂', '梯甲'), link('廊', '梯乙'), link('店', '廊'), link('堂', '店')]
    found = lambda links, seen=(): [q['现在'] for q in review.code_issues(R(floors=[floor('G', 0, rooms, links)]), set(seen))
                                    if q['现在'].startswith('大门走不到电梯')]
    said, = found(base)
    assert '梯乙' in said and '梯甲' not in said
    assert not found([*base, link('堂', '廊')]) and not found(base, ['G'])


def test_questions_do_not_name_one_buildings_rooms():
    """查错题是通用的，不能写某张图上的缩写。"""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / 'src/agent/decl'
    for name in ('review/inspection.py', 'check_brief.md', 'agent_brief.md'):
        text = (root / name).read_text('utf8')
        assert 'E.C' not in text and 'D 核' not in text, name


def test_corridor_end_keeps_a_crumb(api):
    """走廊补到门前，相邻单元剩一小块碎角时归走廊；剩得大就不动。"""
    hall, unit = sh.box(0, 0, 10, 2), sh.union_all([sh.box(10, -5, 16, 2.3), sh.box(9.7, 2, 10, 2.3)])
    cells = dict(廊=cell(hall, 'circulation.corridor'), 甲=cell(unit))
    whole = hall.area + unit.area
    assert api.public.transfer(cells, '廊', '甲', sh.box(10, 0, 11.2, 2.3))
    assert cells['廊']['p'].area + cells['甲']['p'].area == pytest.approx(whole)
    assert cells['廊']['p'].bounds[2] == 11.2 and cells['甲']['p'].geom_type == 'Polygon'
    big = dict(廊=cell(hall, 'circulation.corridor'), 甲=cell(sh.union_all([unit, sh.box(8, 2, 10, 2.3)])))
    assert not api.public.transfer(big, '廊', '甲', sh.box(10, 0, 11.2, 2.3))


def test_door_names_and_narrow_shared_wall(api):
    """点名的那间共墙不够宽，门收窄放下；没点名的不将就。"""
    from plan_landing import manual_door
    cells = {'甲': cell(sh.box(0, 0, 4, 4), base='甲'), '廊': cell(sh.box(4, 0, 6, .9), base='廊')}
    s, t, wall = manual_door(cells, '甲', sh.Point(4, .5), 1.1, '廊')
    assert (s, t) == ('甲', '廊') and wall.length == pytest.approx(.9)
    with pytest.raises(ValueError):
        manual_door(cells, '甲', sh.Point(4, .5), 1.1)


def test_extra_up_on_a_floor_without_drawing(api):
    """没有图的平面多写了 up：楼轴坐标在外框里、转过去出界的，按楼轴读。"""
    from records import better_on_axes
    out = sh.box(0, 0, 30, 80)
    b = R(data=dict(plans=dict(g=dict(rooms=dict(堂=['circulation.lobby', 1, 20, 12, 30], 店=['retail.general', 1, 40, 12, 70], 余=['storage.general', 'rest'])))))
    turned = np.array([[0, 1, 0], [-1, 0, 80], [0, 0, 1.]])
    assert better_on_axes(b, 'g', out, turned) and not better_on_axes(b, 'g', out, np.eye(3))
    paper_like = R(data=dict(plans=dict(g=dict(rooms=dict(堂=['circulation.lobby', 20, 1, 60, 25])))))
    assert not better_on_axes(paper_like, 'g', out, turned)


def street_pack(said='样例大厦，长开道16号', face='W', labels=(('CHEUNG HOI ROAD 長開道', .5, .9), ('東業街', .4, .1)), fits=(.3, .97, .3, .97), **more):
    """一张上下各有一条街名的平面；fits 依次是上边朝北、西、南、东的贴合度。"""
    sheet = dict(id='p1', image='a.png', bbox_px=[100, 200, 900, 800], candidates=[dict(rotation=90 * i, fit=f) for i, f in enumerate(fits)])
    return dict(said=[dict(id='Q1', text=said)], captions={}, notes=[], level_ground=dict(side=face), labels={'a.png': [list(v) for v in labels]},
                reading={'a.png': dict(size=[1000, 1000])}, drawings=[sheet], turns={'a.png': 0}, **more)


def test_address_street_tells_which_way_the_drawing_faces(api):
    """地址那条街在图下边、大门在西面，上边就朝东；英文地址、侧边的街名一样推。"""
    import streets
    up = lambda *a, **k: {i: v['up'] for i, v in streets.facing(street_pack(*a, **k)).items()}
    assert up() == {'p1': 'E'} and up(face='E') == {'p1': 'W'}
    assert up('16 Cheung Hoi Road, Kowloon') == {'p1': 'E'}
    side = (('長開道', .95, .5),)
    assert up(labels=side, face='N', fits=(.3, .97, .3, .97)) == {'p1': 'W'}
    assert up(labels=(('長開道', .05, .5),), face='N', fits=(.3, .97, .3, .97)) == {'p1': 'E'}


def test_address_street_stays_silent_without_solid_ground(api):
    """缺地址、街名对不上、只是标题里的地址、两边都有、图放不进去，都不说。"""
    import streets
    for k in (dict(said='样例大厦'), dict(said='样例大厦，长基街3号'), dict(face=None), dict(face='N'),
              dict(labels=(('長開道 16 號', .5, .9),)), dict(labels=(('16 CHEUNG HOI ROAD', .5, .9),), said='16 Cheung Hoi Road'),
              dict(labels=(('長開道', .5, .9), ('長開道', .5, .1))), dict(labels=(('長開道', .5, .5),)), dict(labels=(('長開道', None, None),))):
        assert streets.facing(street_pack(**k)) == {}, k


def test_drawing_laid_the_wrong_way_is_a_big_finding(api, review):
    import streets
    def issues(way):
        plans = dict(std=dict(c=dict(drawing='p1', up=way)), ground=dict(c=None))
        return [q['现在'] for q in review.code_issues(R(floors=[floor('G', 0, [], [])], building=R(pack=street_pack(), plans=plans, cores={})), set())]
    assert issues('W')[0].startswith('图纸放反了；') and '上边朝 E' in issues('W')[0]
    assert not issues('E')
    assert any('up 写 E' in v for v in streets.describe(street_pack()))


def test_brick_wide_gap_between_wells_is_not_a_room(api):
    """管井贴到旁边的电梯；隔得远、贴过去会压到别的井，都不动；电梯自己不动。"""
    import crumbs
    use = lambda role: dict(well='shaft').get(role, role)
    lift = sh.box(18.1, 12, 20.5, 20)
    cores = dict(井=('well', sh.box(16.3, 14.6, 18.0, 16.7), 'p'), 梯=('lift', lift, 'p'))
    crumbs.weld(cores, use)
    assert cores['井'][1].bounds == (16.3, 14.6, 18.1, 16.7) and cores['梯'][1].equals(lift)
    far = dict(井=('well', sh.box(16.3, 14.6, 17.9, 16.7), 'p'), 梯=('lift', lift, 'p'))
    crumbs.weld(far, use)
    assert far['井'][1].bounds[2] == 17.9
    below = dict(井=('well', sh.box(18.5, 9.9, 20, 11.95), 'p'), 梯=('lift', lift, 'p'), 柱=('stair', sh.box(19, 11.96, 19.5, 12), 'p'))
    crumbs.weld(below, use)
    assert below['井'][1].bounds[3] == 11.95 or below['井'][1].intersection(below['柱'][1]).area < 1e-6


def test_crumb_joins_the_neighbour_it_touches_most(api):
    import crumbs
    cells = dict(房=cell(sh.box(0, 0, 5, 5)), 碎=cell(sh.box(0, 5, 5, 5.2), 'plant.general'), 厅=cell(sh.box(0, 5.2, 5, 8), 'circulation.corridor'),
                 井=dict(cell(sh.box(5, 0, 7, 2)), core=True), 缝=cell(sh.box(5, 2, 7, 2.1), 'plant.general'))
    total = sum(c['p'].area for c in cells.values())
    assert crumbs.sweep(cells) and '碎' not in cells and '缝' in cells
    assert sum(c['p'].area for c in cells.values()) == pytest.approx(total)
