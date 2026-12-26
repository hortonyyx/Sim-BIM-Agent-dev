"""Synthetic metre geometry: only automatic primary-use infill can become access."""
from copy import deepcopy
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import shapely as sh


@pytest.fixture
def enclosure(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'src/agent/decl/engine'))
    return importlib.import_module('core_enclosure')


def cell(role, box, *, rest=False, core=False):
    return dict(role=role, p=sh.box(*box), rest=rest, core=core, base=role)


def ring():
    return dict(stair=cell('stair.general', [2, 2, 4, 8], core=True),
                lift=cell('shaft.lift', [6, 2, 8, 8], core=True),
                plant=cell('plant.general', [4, 2, 6, 4]),
                toilet=cell('service.toilet', [4, 6, 6, 8]))


def fixture(cells, *, drawing=True, raw=None):
    out = sh.box(0, 0, 50, 30)
    claimed = sh.union_all([c['p'] for c in cells.values()])
    cells['primary'] = dict(role='office.general', p=out.difference(claimed), rest=True, core=False, base='primary')
    plan = dict(out=out, rooms={'primary': ('office.general', None)}, raw=raw or {}, c=dict(file='synthetic.webp') if drawing else None)
    b = SimpleNamespace(stats={}, pack=dict(drawings=[]), review=[])
    return b, plan, cells


def public(module, cells):
    return sh.union_all([c['p'] for c in cells.values() if module.hall(c['role'])])


def test_middle_gap_is_a_separate_passage(enclosure):
    b, p, cells = fixture(ring())
    old = deepcopy(cells)
    enclosure.apply(b, 'p', p, cells)
    assert public(enclosure, cells).covers(sh.box(4, 4, 6, 6))
    assert b.stats['core_enclosure'][0]['area_m2'] == pytest.approx(4)
    for n in ('stair', 'lift', 'plant', 'toilet'):
        assert cells[n] == old[n]
    assert sh.union_all([c['p'] for c in cells.values()]).equals(p['out'])


def test_adjoining_hall_absorbs_gap(enclosure):
    cells = ring()
    cells['toilet']['role'] = 'circulation.lift_lobby'
    b, p, cells = fixture(cells)
    enclosure.apply(b, 'p', p, cells)
    assert cells['toilet']['p'].covers(sh.box(4, 4, 6, 6))
    assert not any(n.startswith('core_passage') for n in cells)


def test_shallow_notch(enclosure):
    cells = ring()
    cells.pop('toilet')
    cells['plant']['p'] = sh.box(4, 2, 6, 7)
    b, p, cells = fixture(cells)
    enclosure.apply(b, 'p', p, cells)
    assert public(enclosure, cells).covers(sh.box(4, 7, 6, 8))
    assert not public(enclosure, cells).intersects(sh.box(4, 8.1, 6, 9))


def test_far_cores_do_not_bridge(enclosure):
    from shapely.affinity import translate
    cells = ring()
    cells.update({n+'2': dict(c, p=translate(c['p'], xoff=25)) for n, c in ring().items()})
    b, p, cells = fixture(cells)
    enclosure.apply(b, 'p', p, cells)
    passages = public(enclosure, cells)
    assert len(enclosure.parts(passages)) == 2
    assert passages.intersection(sh.box(9, 0, 26, 30)).is_empty


def test_toilets_inside_units_are_not_core_seeds(enclosure):
    cells = dict(wc1=cell('service.toilet', [2, 2, 4, 4]), wc2=cell('service.toilet', [6, 2, 8, 4]))
    b, p, cells = fixture(cells)
    old = deepcopy(cells)
    enclosure.apply(b, 'p', p, cells)
    assert cells == old
    assert not b.stats


@pytest.mark.parametrize('role', ['office.general', 'industrial.general', 'residential.general', 'hotel.general'])
def test_unit_toilet_cannot_extend_a_real_core(enclosure, role):
    cells = ring()
    cells['wc_in_unit'] = cell('service.toilet', [9, 2, 11, 4])
    b, p, cells = fixture(cells)
    p['rooms']['unit'] = (role, sh.box(8.5, 1, 15, 10))
    clusters = list(enclosure.groups(cells, p, enclosure.DEFAULTS))
    assert all(n != 'wc_in_unit' for cluster in clusters for n, _ in cluster)


def test_shop_adjacent_to_core_is_untouched(enclosure):
    cells = ring()
    cells['shop'] = cell('retail.general', [4, 4, 6, 6])
    b, p, cells = fixture(cells)
    old = deepcopy(cells)
    p['rooms']['shop'] = ('retail.general', cells['shop']['p'])
    enclosure.apply(b, 'G', p, cells)
    assert cells == old
    assert not b.stats


def test_wall_thick_strip_does_not_become_a_passage(enclosure):
    cells = ring()
    cells['lift']['p'] = sh.box(4.2, 2, 8, 8)
    cells['plant']['p'] = sh.box(4, 2, 4.2, 4)
    cells['toilet']['p'] = sh.box(4, 6, 4.2, 8)
    b, p, cells = fixture(cells)
    enclosure.apply(b, 'p', p, cells)
    assert public(enclosure, cells).is_empty
    assert cells['plant']['p'].area > .4
    assert cells['stair']['p'].equals(sh.box(2, 2, 4, 8))


@pytest.mark.parametrize('drawing,raw', [(False, {}), (True, {'core': 'other'})])
def test_no_plan_or_shaft_only_inheritance(enclosure, drawing, raw):
    b, p, cells = fixture(ring(), drawing=drawing, raw=raw)
    old = deepcopy(cells)
    enclosure.apply(b, 'F2', p, cells)
    assert cells == old


def test_full_template_reference_is_consistent(enclosure):
    a, p, cells = fixture(ring(), raw={'$ref': 'standard'})
    other = deepcopy(cells)
    b = deepcopy(a)
    enclosure.apply(a, 'F2', p, cells)
    enclosure.apply(b, 'F3', p, other)
    assert cells == other


def test_missing_access_is_review_only_and_located(enclosure):
    b, p, cells = fixture(ring(), drawing=False)
    b.levels = [dict(id='F7', layout=dict(cells=cells))]
    enclosure.audit(b)
    assert len(b.review) == 2
    assert all('F7 层' in r and '不挨任何通道' in r for r in b.review)
    assert any('stair' in r for r in b.review)
    assert any('lift' in r for r in b.review)


def test_frozen_configuration(enclosure, tmp_path):
    (tmp_path/'read').mkdir()
    (tmp_path/'read/state.json').write_text(json.dumps(dict(profile=dict(core_enclosure=dict(link_m=1.1, enabled=False)))), encoding='utf8')
    b, p, cells = fixture(ring())
    enclosure.configure(b, tmp_path)
    old = deepcopy(cells)
    enclosure.apply(b, 'p', p, cells)
    assert cells == old
    assert b.core_enclosure['link_m'] == 1.1
    assert b.core_enclosure['thin_m'] == enclosure.DEFAULTS['thin_m']


def test_printed_four_sides_bound_the_enclosure(enclosure):
    identity = [[1, 0, 0], [0, 1, 0]]
    candidate = dict(affine=identity, rotation=0)
    drawing = dict(file='synthetic.webp', paper=candidate, candidates=[candidate], rails=[
        [0, 1.5, 1.5, 8.5], [0, 8.5, 1.5, 8.5], [1, 1.5, 1.5, 8.5], [1, 8.5, 1.5, 8.5]])
    p = dict(c=dict(candidate, file='synthetic.webp'))
    support = sh.union_all([c['p'] for c in ring().values()])
    shell = enclosure.measured_shell(p, support, enclosure.DEFAULTS, [drawing])
    assert shell.equals(sh.box(1.5, 1.5, 8.5, 8.5))
    drawing['rails'].pop()
    assert enclosure.measured_shell(p, support, enclosure.DEFAULTS, [drawing]) is None


def test_deep_external_recess_is_not_filled_by_narrow_mouth(enclosure):
    cells = dict(stair=cell('stair.general', [2, 2, 4, 22], core=True),
                 lift=cell('shaft.lift', [6, 2, 8, 22], core=True),
                 plant=cell('plant.general', [4, 2, 6, 4]))
    b, p, cells = fixture(cells)
    enclosure.apply(b, 'p', p, cells)
    assert public(enclosure, cells).is_empty


def test_reclassified_remainder_is_not_primary_infill(enclosure):
    cells = ring()
    b, p, cells = fixture(cells)
    cells['primary']['role'] = 'plant.general'
    old = deepcopy(cells)
    enclosure.apply(b, 'p', p, cells)
    assert cells == old


def test_existing_connections_cover_adjacent_vestibule_and_hall(enclosure):
    import access
    cells = dict(stair=cell('stair.general', [0, 0, 2, 4], core=True),
                 hall=cell('circulation.general', [2, 0, 4, 4]),
                 vestibule=cell('circulation.vestibule', [4, 0, 6, 4]),
                 lift_lobby=cell('circulation.lift_lobby', [6, 0, 8, 4]))
    layout = dict(cells=cells)
    doors = []
    access.connect_halls(layout, [], lambda a, z, edge: doors.append({a, z}))
    assert {'stair', 'hall'} in doors
    assert {'hall', 'vestibule'} in doors
    assert {'vestibule', 'lift_lobby'} in doors


def test_rails_follow_candidate_frame_when_paper_origin_differs(enclosure):
    candidate = dict(affine=[[1, 0, 10], [0, 1, 20]], rotation=0)
    drawing = dict(file='synthetic.webp', paper=dict(affine=[[1, 0, 0], [0, 1, 0]]),
                   candidates=[candidate], rails=[
                       [0, 1.5, 1.5, 8.5], [0, 8.5, 1.5, 8.5], [1, 1.5, 1.5, 8.5], [1, 8.5, 1.5, 8.5]])
    support = sh.union_all([c['p'] for c in ring().values()])
    shell = enclosure.measured_shell(dict(c=dict(candidate, file='synthetic.webp')), support, enclosure.DEFAULTS, [drawing])
    assert shell.equals(sh.box(1.5, 1.5, 8.5, 8.5))


def test_slanted_intersection_cannot_export_a_zero_width_face(enclosure):
    # A Boolean cut at a slanted outside edge used to leave both near-duplicate
    # vertices and a paper-thin triangle that collapsed during mm publication.
    wedge = sh.Polygon([[12.73, .05], [13.125, .05132186352213429],
                        [13.125, .0513218635221343], [12.785467217346275, .05014042333505386]])
    for p in enclosure.parts(wedge):
        ring = list(p.exterior.coords)
        assert p.is_valid
        assert all(a != z for a, z in zip(ring, ring[1:]))
        assert p.area > 0


def test_subcentimetre_passage_keeps_original_primary_use(enclosure):
    cells = ring()
    cells['plant']['p'] = sh.Polygon([[4, 2], [6, 2], [6, 4], [5, 4], [5, 4.005], [4, 4.005]])
    b, p, cells = fixture(cells)
    old = deepcopy(cells)
    enclosure.apply(b, 'p', p, cells)
    assert cells == old
    assert public(enclosure, cells).is_empty


def test_default_profile_matches_rule_defaults(enclosure):
    profile = json.loads(Path(enclosure.__file__).with_name('reader_profile.json').read_text('utf8'))
    assert profile['core_enclosure'] == enclosure.DEFAULTS


def test_propagated_foreign_shafts_do_not_seed_a_local_enclosure(enclosure):
    b, p, cells = fixture(ring())
    b.aliases = {}
    p['core'] = {'stair': ('stair.general', cells['stair']['p'])}
    cells['stair']['base'] = 'stair'
    cells['lift']['base'] = 'from_another_drawing'
    old = deepcopy(cells)
    enclosure.apply(b, 'p', p, cells)
    assert cells == old
