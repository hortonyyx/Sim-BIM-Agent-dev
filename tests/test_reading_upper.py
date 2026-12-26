"""Synthetic metre walls only; upper votes must preserve precise drafts."""
import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest
import shapely as sh

from tests.test_reading_next import reader_engine


@pytest.fixture
def upper(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'src/agent/decl/engine'))
    return importlib.import_module('reading_upper')


BOUNDS = [[0, 0, 0], [12, 8, 15]]
LEVELS = [dict(id='G',h=3),dict(id='F1-F3',h=4)]


def part(kind='windows', x=(0, 12), z=(3, 15), **kwargs):
    p = dict(kind=kind,x=list(x),z=list(z),why='synthetic repeated texture')
    if kind=='windows':p.update(first=[4,6],rise=4,width=2,pitch=3)
    return dict(p,**kwargs)


def record(kind='curtain',x=(0,12),z=(3,15),name='S1'):
    return dict(id=name,side='S',boxes=[dict(side='S',kind=kind,x=list(x),z=list(z),confidence=.8)])


def fuse(upper, parts, records=(), repeats=3):
    return upper.reconcile([dict(parts=p) for p in parts],records,BOUNDS,'S',LEVELS,repeats)


def test_wrong_curtain_replaced_without_blank_or_ground(upper):
    p=part()
    ops,doubts=fuse(upper,[[p],[dict(p,width=2.1)],[part('curtain')]], [record()])
    assert any('drop' in o for o in ops)
    windows=[o for o in ops if 'window' in o]
    assert len(windows)==12
    assert {tuple(o['levels']) for o in windows}=={('F1',),('F2',),('F3',)}
    assert all(o['width']==2 and o['window']==[1,3] for o in windows)
    assert all('blank' not in o and 'G' not in o['levels'] for o in ops)
    assert not doubts


def test_correct_precise_windows_and_curtain_stay(upper):
    p=part()
    records=[record('window',(i+.08,i+2.08),(z+.05,z+2.05),f'S{i}-{z}')
             for i in (0,3,6,9) for z in (4,8,12)]
    ops,_=fuse(upper,[[p],[p],[p]],records)
    assert ops==[]
    assert fuse(upper,[[part('curtain')]]*3,[record()])[0]==[]


def test_windows_need_three_solid_votes_and_empty_abstains(upper):
    p=part('solid')
    assert not fuse(upper,[[p],[p],[]],[record('window')])[0]
    ops,_=fuse(upper,[[p],[p],[p]],[record('window')])
    assert ops and all('drop' in o for o in ops)
    ops,doubts=fuse(upper,[[part()],[part('curtain')],[]],[record()])
    assert not ops and doubts


def test_local_vote_keeps_undecided_strip_and_facet_copy(upper):
    ps=[part(x=(0,6)),part('unclear',x=(6,12))]
    ops,doubts=fuse(upper,[ps,ps,ps], [record(),record(name='Sx1')])
    # Half disagreement is not enough to discard a whole curtain candidate.
    assert not any('drop' in o for o in ops)
    assert doubts and all(d['x'][0]>=6 for d in doubts)
    ps=[part(x=(0,8)),part('unclear',x=(8,12))]
    ops,_=fuse(upper,[ps]*3,[record(),record(name='Sx1')])
    assert {o['drop'][0] for o in ops if 'drop' in o}=={'S1','Sx1'}
    assert all(o['x']==[0,12] for o in ops if 'drop' in o)


@pytest.mark.parametrize('bad', [
    dict(x=[12,0],z=[15,3],kind='windows',first=[6,4],rise=4,width=2,pitch=3),
    dict(x=[-1,13],z=[2,16],kind='solid'),
    dict(x=[200,1200],z=[400,1500],kind='windows'),
    dict(x=[0,12],kind='windows'),dict(x=[0,12],z=[3,15],kind='windows',first=[4,6],rise=0,width=2,pitch=3),
    dict(x=[0,12],z=[3,float('nan')],kind='solid'), {}, None,
])
def test_malformed_parts_never_break_assembly(upper,bad):
    value=upper.normalize(dict(parts=[bad],uncertain=[]),BOUNDS,'S')
    ops,doubts=fuse(upper,[[bad],[],[]],[record()])
    assert not ops and doubts
    assert 'parts' in value


def test_medoid_uses_one_real_answer(upper):
    ps=[part(width=2.0),part(width=2.1),part(width=.5)]
    ops,_=fuse(upper,[[p]for p in ps])
    assert {round(o['width'],3) for o in ops if 'window' in o}=={2.0}


def test_local_subtraction_preserves_vertical_neighbours(upper):
    c=importlib.import_module('cladding')
    result=c.scoped_pieces((0,12,3,15),[(0,6,7,11)])
    geometry=sh.union_all([sh.box(x,z,X,Z) for x,X,z,Z in result])
    assert geometry.area==120
    assert geometry.covers(sh.box(0,3,12,7))
    assert geometry.covers(sh.box(0,11,12,15))
    row=dict(kind='window',mask='opening',selected={'F2'},window=[1,3],**{'from':0,'to':6})
    assert not c.masks([row])


def test_scoped_edits_land_without_erasing_new_window_or_ground(upper,tmp_path):
    c=importlib.import_module('cladding')
    r=importlib.import_module('readers')
    r.write(tmp_path/'rows.json',[record(z=(0,15))])
    manual=dict(kind='window',aperture='window',key='new',side='S',selected={'F1'},
                window=[1,3],width=2,pitch=3,fit=False,mask='opening',**{'from':0,'to':2})
    b=SimpleNamespace(pack=dict(version=7),rows={'S':[manual],'N':[],'E':[],'W':[]},
        copy_faces={},directives={'S':[('edit',dict(drop=['S1'],x=[0,8],z=[3,15],levels=['F1','F2','F3']))]},
        levels=[dict(id=name,z=z,height=h,part='main') for name,z,h in [('G',0,3),('F1',3,4),('F2',7,4),('F3',11,4)]],
        stats={},errors=[],review=[])
    c.expand(b,tmp_path)
    assert not b.errors
    assert manual in b.rows['S']
    auto=[o for o in b.rows['S'] if o.get('auto')]
    assert any(o['selected']=={'G'} and o['from']==0 and o['to']==12 for o in auto)
    assert all(o['from']>=8 for o in auto if o['selected']!={'G'})


def test_no_quorum_cells_never_gain_model_windows(upper):
    ps=[part(x=(.2,6.3)),part('unclear',x=(6.3,12))]
    ops,doubts=fuse(upper,[ps]*3)
    assert doubts
    assert all(o['to']<=6 for o in ops if 'window' in o)


def test_submetre_candidate_cuts_and_holes_are_exact(upper):
    p=part('solid')
    ops,_=fuse(upper,[[p]]*3,[record('window',x=(.1,.4))])
    assert any(o.get('x')==[.1,.4] for o in ops)
    ring=sh.box(0,0,8,8).difference(sh.box(2,2,6,6))
    strips=sh.union_all(list(upper.opening_rectangles(ring)))
    assert strips.equals(ring)


def test_existing_row_phase_has_priority_over_ruler_phase(upper):
    p=part(first=[4,5],width=2,pitch=3)
    records=[record('window',(i,i+2),(z+1.2,z+2.2),f'S{i}-{z}')
             for i in (0,3,6,9) for z in (4,8,12)]
    ops,_=fuse(upper,[[p]]*3,records)
    assert not ops
    # Removing one actual window leaves exactly that opening to supplement;
    # the adjacent rows keep their measured dimensions.
    ops,_=fuse(upper,[[p]]*3,records[1:])
    assert len(ops)==1 and ops[0]['from']==0 and ops[0]['window']==pytest.approx([2.2,3.2])


def test_rows_follow_measured_high_storey_and_fill_only_missing(upper):
    p=part(z=(3,27),first=[4,6],rise=4)
    windows=[sh.box(0,z,2,z+2) for z in (4,8,12,17.8,22)]
    floors=[dict(z=3,h=4),dict(z=7,h=4),dict(z=11,h=6),dict(z=17,h=4),dict(z=21,h=6)]
    positions=upper.window_positions(p,windows,floors)
    assert (16,18) not in positions and (17.8,19.8) in positions
    assert not any(12<a<17.8 for a,b in positions)


def test_missing_row_interpolates_between_real_neighbours(upper):
    p=part(z=(3,19))
    rows=upper.window_positions(p,[sh.box(0,4,2,6),sh.box(0,12,2,14)],[dict(z=3,h=4)])
    assert (8,10) in rows


def test_isolated_staggered_window_does_not_seed_main_row(upper):
    p=part()
    windows=[sh.box(0,z,12,z+2)for z in (4,8,12)]
    windows.append(sh.box(1,6.3,1.6,7.1))
    rows=upper.window_positions(p,windows,[dict(z=3,h=4)])
    assert not any(6<a<7 for a,b in rows)


def test_floor_relative_rows_and_two_rows_per_floor(upper):
    floors=[dict(z=3,h=4),dict(z=7,h=6),dict(z=13,h=4)]
    p=part(z=(3,17),first=[4,5],rise=4)
    assert upper.window_positions(p,[],floors)==[(4,5),(8,9),(14,15)]
    p.update(rise=2)
    rows=upper.window_positions(p,[],floors)
    assert (10,11) in rows and (12,13) in rows  # retain two rows, do not collapse onto floors


def test_small_asked_boundary_gap_inherits_upper_material(upper):
    bounds=[[0,0,0],[12,8,15]]
    p=part('solid',z=(4,15))
    values=[dict(parts=[p]) for _ in range(3)]
    ops,_=upper.reconcile(values,[record(z=(3,15))],bounds,'S',LEVELS,ground_top=4)
    assert any(o['z'][0]==3 for o in ops if 'drop' in o)
    assert all('G' not in o['levels']for o in ops)


def test_rejected_curtain_keeps_only_confirmed_glass_cells(upper):
    ps=[part('solid',x=(0,9.2)),part('curtain',x=(10,12))]
    ops,_=fuse(upper,[ps,[part('solid',x=(0,8.9)),part('curtain',x=(10,12))],ps],[record()])
    removed=sh.union_all([sh.box(o['x'][0],o['z'][0],o['x'][1],o['z'][1])for o in ops if 'drop'in o])
    assert removed.covers(sh.box(9,3,10,15))
    assert not removed.intersects(sh.box(10.01,3,12,15))


def test_upper_images_reuse_preparation_and_cache(upper,tmp_path,monkeypatch):
    from PIL import Image
    import reading_assets as assets
    import readers as r
    (tmp_path/'pack').mkdir()
    Image.new('RGB',(250,300),'white').save(tmp_path/'pack/South.webp')
    Image.new('RGB',(50,60),'white').save(tmp_path/'pack/South.jpg')
    r.write(tmp_path/'pack/pack.json',dict(bounds=BOUNDS,mesh_frame=None))
    monkeypatch.setattr(assets.prepare,'render',lambda *a,**k:pytest.fail('clean prepared pixels must be reused'))
    assets.warm_upper(tmp_path,dict(prompts=dict(upper='{"parts":[]}')))
    path=tmp_path/'read/assets/upper-clean-S.jpg'
    assert Image.open(path).size==(250,300)
    before=path.read_bytes()
    monkeypatch.setattr(assets.Image,'open',lambda *a,**k:pytest.fail('cached upper images must not be decoded again'))
    assets.warm_upper(tmp_path,dict(prompts=dict(upper='{"parts":[]}')))
    assert path.read_bytes()==before


def test_validation_keeps_old_operations_and_new_parts(upper):
    v=importlib.import_module('reading_votes')
    for value in (dict(parts=[part()]),dict(operations=[dict(drop=['S1'])])):
        row=dict(job=dict(kind='upper',target='S'),value=value)
        v.validate(row,dict(bounds=BOUNDS))
        assert row['value']==value


def test_parts_cannot_smuggle_ground_operations(upper):
    value=dict(parts=[part()],operations=[dict(blank=True,levels='G',**{'from':0,'to':12})])
    upper.normalize(value,BOUNDS,'S')
    assert 'operations' not in value
    ops,_=upper.reconcile([value]*3,[],BOUNDS,'S',LEVELS)
    assert all('G' not in op['levels'] and 'blank' not in op for op in ops)


def test_new_prompt_context_does_not_offer_candidates(upper,monkeypatch,tmp_path):
    q=importlib.import_module('reading_questions')
    r=importlib.import_module('readers')
    profile=r.read(r.ENGINE/'reader_profile.json')
    assert profile['readers']['upper']['repeats']==3
    text=profile['prompts']['upper']
    assert text.startswith('只看首层以上。') and '没有大错' not in text
    # Snapshots carry full resolution; no hidden resizing by emit.
    from PIL import Image
    path=tmp_path/'wall.jpg'
    Image.new('RGB',(2400,1900),'white').save(path)
    job=q.question(tmp_path,profile,'upper','S',[path],dict(side='S',ground_top=3))
    assert 'bands' not in job['text'] and 'ground_top' in job['text']


def test_empty_upper_ballots_finish_next_and_record_abstentions(tmp_path,reader_engine,monkeypatch):
    from tests.test_reading_next import prepared,drive
    import readers as r
    import reading_assets as assets
    from PIL import Image
    run=tmp_path/'empty-upper'
    prepared(run)
    pack=r.read(run/'pack/pack.json')
    pack['bounds'][1][2]=9
    pack['outlines'][0]['z']=[0,9]
    r.write(run/'pack/pack.json',pack)
    (run/'pack/pack.md').write_text('{"levels":[{"id":"G","h":3,"plan":"base"},{"id":"F1-F2","h":3,"plan":"base"}]}',encoding='utf8')
    Image.new('RGB',(300,300),'white').save(run/'pack/South.jpg')
    monkeypatch.setattr(assets,'upper_elevation',lambda *args:run/'pack/South.jpg')
    reply,_=drive(reader_engine,run)
    assert reply['done']
    doubts=r.read(run/'uncertainties.json')
    assert any(d['path']=='upper/S' and d['reason']=='米格未过半，保留底稿' for d in doubts)
    assert not r.read(run/'building.json')['facades'].get('S')
