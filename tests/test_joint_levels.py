"""Synthetic anchor reconciliation and full landing through ledger and shells."""
import importlib
import json
from copy import deepcopy
from pathlib import Path
import numpy as np
import pytest
from tests.test_reading_next import prepared


@pytest.fixture
def joint(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'src/agent/decl/engine'))
    for n in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS'):
        monkeypatch.setenv(n,'1')
    return importlib.import_module('joint_levels')


def inputs(span=17.6):
    raw=[dict(id='G',z=0,h=4),dict(id='F1',h=4),*[dict(id='F'+str(i),h=3.2) for i in range(2,9)]]
    choices=[dict(levels=raw,choice='A')]
    geom=dict(roofs=[dict(z=9.5,area_m2=380)],decks=[],exposed_roofs=[dict(z=8,area_m2=80)])
    pk=dict(level_hints=dict(z=[0,30.4],why=['街面','主屋面']),storeys=[dict(z=[9,30],rise=3.2,bands=7)],storey_geometry=geom)
    ev=dict(heights={},elevations=dict(F2=102,F8=102+span),terraces=[dict(scope=['F2'],text='FLAT ROOF')],
            scopes={'low':['F2'],'top':['F8']},skipped=[],sequence=[],conflicts=[])
    return choices,pk,raw,ev,geom


def test_span_has_one_fewer_storey_than_label_difference(joint):
    choices,pk,raw,ev,geom=inputs()
    c=joint.candidate(choices,pk,raw,ev,geom,3.2)
    assert [r['id'] for r in c['levels']]==['G','F1','F2','F3','F5','F6','F7','F8']
    assert c['evidence']['physical_span_count']==5
    assert c['skipped_ids']==['F4'] and c['numbering_uncertain']
    p=joint.positions(c['levels'])
    assert p['F8']-p['F2']==pytest.approx(17.6)
    assert p['F2']==8 and c['levels'][2]['h']==4.8
    assert [r['h'] for r in c['levels'][3:7]]==[3.2]*4
    S=importlib.import_module('storey_physics')
    c=S.constrain(choices,pk,raw,ev)[0]
    assert c['automatic'] and c['evidence']['joint_checks']['window_matches']


def test_explicit_skip_wins_over_common_guess(joint):
    choices,pk,raw,ev,geom=inputs()
    ev['skipped']=['F5']
    c=joint.candidate(choices,pk,raw,ev,geom,3.2)
    assert c['skipped_ids']==['F5'] and not c['numbering_uncertain']


def test_section_count_and_riser_ratio_are_independent_of_labels(joint):
    choices,pk,raw,ev,geom=inputs()
    pattern=['tall','tall','tall',*['standard']*4,'tall']
    section=[dict(id=None,relative_height=r) for r in pattern]
    section[2].update(id='F2',risers=30)
    section[3].update(risers=20)
    ev['sections']=[dict(source='inset',rows=section)]
    c=joint.candidate(choices,pk,raw,ev,geom,3.2)
    assert c and c['evidence']['transition_ratio_hypothesis']==1.5
    assert joint.comparisons(c,ev,geom,3.2)['section_matches']
    ev['sections'][0]['rows'].append(dict(relative_height='standard'))
    assert joint.candidate(choices,pk,raw,ev,geom,3.2) is None


def test_section_may_draw_the_top_storey_like_the_others(joint):
    choices,pk,raw,ev,geom=inputs()
    pattern=['tall','unclear','unclear',*['standard']*5]
    ev['sections']=[dict(source='inset',rows=[dict(id=None,relative_height=r) for r in pattern])]
    c=joint.candidate(choices,pk,raw,ev,geom,3.2)
    assert c and joint.comparisons(c,ev,geom,3.2)['section_matches']


def test_answers_that_do_not_splice_are_taken_whole(joint,tmp_path,monkeypatch):
    """Three sound tables whose field votes leave a gap under F7: the one meeting the measurements stays whole."""
    V=importlib.import_module('reading_votes');R=importlib.import_module('readers');S=importlib.import_module('storey_physics')
    choices,pk,raw,ev,geom=inputs()
    rows=[dict(id='G',z=0,h=5.4),*[dict(id='F'+str(i),h=3.2) for i in range(1,8)],dict(id='F8',h=5.3)]
    R.write(tmp_path/'read/candidates.json',[dict(choice='A',levels=rows)])
    R.write(tmp_path/'pack/pack.json',pk);R.write(tmp_path/'read/resolved.json',dict(facts={}))
    monkeypatch.setattr(S,'mesh_evidence',lambda pk:geom)
    def said(f2,rest,top,skip=('F4',)):
        z=8+f2;edits=[dict(id='F1',h=2.6),dict(id='F2',z=8,h=f2)]
        for n in ('F3','F4','F5','F6','F7'):
            if n in skip:continue
            edits.append(dict(id=n,z=round(z,3),h=rest));z+=rest
        return dict(job=dict(kind='level_choice'),value=dict(choice='A',changes=[*edits,dict(id='F8',z=round(z,3),h=top)],remove=list(skip)))
    state=dict(profile=dict(readers=dict(level_choice=dict(quorum=2,numeric_tolerance_m=.15))))
    answers=[said(3.2,3.2,3.1,()),said(4.2,3.33,5.3),said(4.8,3.2,5.3)]
    levels,_=V.layer_vote(tmp_path,state,answers)
    assert joint.stacked(levels) and [r['id'] for r in levels]==['G','F1','F2','F3','F5','F6','F7','F8']
    assert [r['h'] for r in levels[2:]]==[4.8,3.2,3.2,3.2,3.2,5.3]


@pytest.mark.parametrize('kind',['height','span','conflict'])
def test_unreconcilable_constraints_do_not_auto_adopt(joint,kind):
    choices,pk,raw,ev,geom=inputs()
    if kind=='height':ev['heights']['F2']=3.2
    if kind=='span':ev['elevations']['F8']=150
    if kind=='conflict':ev['conflicts']=[dict(id='F2')]
    assert joint.candidate(choices,pk,raw,ev,geom,3.2) is None
    S=importlib.import_module('storey_physics')
    assert not any(c.get('automatic') for c in S.constrain(choices,pk,raw,ev))


def row(z,outer,holes=None):
    from shapely.geometry import Polygon
    return dict(z=z,polygons=[dict(outer=outer,holes=holes or [])],area=Polygon(outer,holes or []).area)


def test_notch_roof_is_dominant_outside_tower_not_parapet(joint):
    base=[[0,0],[20,0],[20,20],[0,20]]
    tower=[[0,0],[8,0],[8,5],[12,5],[12,0],[20,0],[20,20],[0,20]]
    pk=dict(bounds=[[0,0,0],[20,20,30]],outlines=[row([0,8],base),row([8,9.5],[[0,0],[1,0],[1,20],[0,20]]),row([9.5,30],tower)])
    ts=[]
    def quad(x,y,X,Y,z):
        ts.extend([[[x,y,z],[X,y,z],[X,Y,z]],[[x,y,z],[X,Y,z],[x,Y,z]]])
    quad(8,0,12,5,8)
    quad(8,0,12,2,9.5) # parapet crown, smaller in the exposed residual
    quad(0,5,20,20,9.5) # tower-covered faces do not count as exposed roof
    roofs=joint.exposed_roofs(pk,np.array(ts),np.ones(len(ts)))
    assert len(roofs)==1 and roofs[0]['z']==8
    assert roofs[0]['area_m2']==20 and roofs[0]['other_surfaces'][0]['z']==9.5


def test_short_parapet_uses_tower_but_never_crops_floor_below_roof(joint):
    shells=importlib.import_module('shells')
    low=dict(id='F1',z=4,height=4,part='main')
    high=dict(id='F2',z=8,height=4,part='main')
    roof=dict(z=8,area_m2=100,tower_z=[9,30])
    short=dict(z=[8,9])
    assert shells.exposed_transition(high,[low,high],short,[roof],400) is roof
    assert shells.exposed_transition(low,[low,high],short,[roof],400) is None
    assert shells.exposed_transition(high,[low,high],dict(z=[9,30]),[roof],400) is None


def test_intermediate_support_slice_does_not_replace_full_tower(joint):
    from types import SimpleNamespace
    shells=importlib.import_module('shells')
    def square(z,width):return row(z,[[0,0],[width,0],[width,width],[0,width]])
    rows=[square([0,8],20),square([8,10],18),square([10,11.5],10),square([11.5,12.5],1),square([12.5,30],14)]
    level=dict(id='F2',z=8,height=8,part='main',template='p')
    geom=dict(roofs=[],decks=[],exposed_roofs=[dict(z=8,area_m2=100,tower_z=[10,11.5])])
    b=SimpleNamespace(data=dict(plans=dict(p={})),levels=[level],facts=[],review=[],pack=dict(outlines=rows,drawings=[],storey_geometry=geom))
    shells.assign(b)
    assert b.data['plans'][level['template']]['outline']=='mesh@21.250000000+*'


@pytest.mark.parametrize('target,annotated,expected',[('F2',True,300),('G',True,400),('F2',False,400)])
def test_flat_roof_survives_ledger_and_canopy_does_not_shrink_ground(joint,tmp_path,monkeypatch,target,annotated,expected):
    """Real go.run: facts leave data before shells, and vertical runs afterwards."""
    prepared(tmp_path)
    J=lambda p:json.loads(p.read_text('utf-8-sig'))
    save=lambda p,x:p.write_text(json.dumps(x),encoding='utf8')
    pk=J(tmp_path/'pack/pack.json')
    pk['bounds']=[[0,0,0],[20,20,20]]
    pk['outlines']=[row([0,8],[[0,0],[20,0],[20,20],[0,20]]),
                    row([8,9.5],[[0,0],[1,0],[1,20],[0,20]]),
                    row([9.5,20],[[0,0],[15,0],[15,20],[0,20]])]
    pk['storey_geometry']=dict(roofs=[dict(z=8,area_m2=100)],decks=[])
    pk['captions']={'page1':'synthetic terrace plan'}
    save(tmp_path/'pack/pack.json',pk)
    levels=[dict(id='G',h=4,plan='base'),dict(id='F1',h=4,plan='base'),dict(id='F2',h=4.8,plan='base'),dict(id='F3',h=3.2,plan='base')]
    next(r for r in levels if r['id']==target)['plan']='terrace'
    body=dict(levels=levels,plans=dict(base=dict(outline=[0,0,20,20],rooms='office.general'),
              terrace=dict(outline=[0,0,20,20],image='page1',rooms='office.general')),
              facts=[dict(say='FLAT ROOF',**{'from':'synthetic terrace plan'})] if annotated else [])
    path=tmp_path/'building.json';save(path,body)
    monkeypatch.chdir(tmp_path)
    go=importlib.import_module('go')
    assert go.run(path)==0
    ledger=[json.loads(s) for s in (tmp_path/'audit/reading.jsonl').read_text('utf8').splitlines()]
    assert bool(ledger[-1]['declaration']['facts'])==annotated
    from shapely.geometry import Polygon
    floor=next(f for f in J(tmp_path/'out/building.json')['floors'] if f['label']==target)
    outline=floor['outline'];polygons=outline if isinstance(outline,list) else [outline]
    assert sum(Polygon(p['outer'],p.get('holes')).area for p in polygons)==expected
