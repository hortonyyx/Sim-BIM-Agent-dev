"""Synthetic repetition, numbering and visible podium gaps only."""
import importlib
from pathlib import Path
from types import SimpleNamespace
import numpy as np
import pytest

@pytest.fixture
def physics(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'src/agent/decl/engine'))
    return importlib.import_module('storey_physics')

def test_unknown_skips_preserve_top_contiguous_ranges_and_heights(physics):
    rows=[dict(id='G',h=5),*[dict(id='F'+str(i),h=3.4) for i in range(1,19)]]
    ev=dict(sequence=[],scopes={'low':['F9','F10','F11','F12'],'high':['F18','F19','F20','F21','F22']},skipped=[])
    notes=physics.rename(rows,ev)
    assert len(rows)==19 and [r['id'] for r in rows[-5:]]==['F18','F19','F20','F21','F22']
    assert all(r['h']==3.4 for r in rows[1:]) and notes

def test_equal_repeated_span_does_not_scale_irregular_lines(physics):
    raw=[dict(id='G',z=0,h=5),dict(id='F1',h=10),*[dict(id='F'+str(i+2),h=3) for i in range(5)]]
    pk=dict(level_hints=dict(z=[0,30],why=['街面','主屋面']),storeys=[dict(z=[15,30],rise=3,bands=5)],storey_geometry=dict(roofs=[],decks=[]))
    ev=dict(sequence=['G','F1','F2','F3','F5','F6','F7','F8'],scopes={'p':['F5','F6','F7','F8']},skipped=['F4'],heights={})
    choices=[dict(levels=raw,hypothesis='raw')]
    c=physics.constrain(choices,pk,raw,ev)[0]
    assert c['hypothesis'].startswith('按稳定窗排')
    assert all(r['h']==3 for r in c['levels'][-5:])

@pytest.mark.parametrize('walls,expected',[(False,True),(True,False),('partial',False)])
def test_gap_requires_small_section_and_background_in_two_axes(physics,tmp_path,monkeypatch,walls,expected):
    C=importlib.import_module('reading_common')
    points=[];faces=[]
    def quad(a,b,c,d):
        i=len(points);points.extend([a,b,c,d]);faces.extend([[i,i+1,i+2],[i,i+2,i+3]])
    quad([0,0,3],[40,0,3],[40,25,3],[0,25,3])
    if walls:
        quad([0,0,3],[20,0,3],[20,0,6],[0,0,6])
        if walls is True:quad([0,0,3],[0,20,3],[0,20,6],[0,0,6])
    m=SimpleNamespace(_operation_parts=lambda *a:([ (SimpleNamespace(faces=np.array(faces)),np.array(points,dtype=float),None)],None))
    monkeypatch.setattr(physics,'observation',lambda p:m)
    path=tmp_path/'synthetic.mesh';path.touch()
    pk=dict(mesh_path=str(path),mesh_frame=dict(yaw_degrees=0,translation_m=[0,0,0]),bounds=[[0,0,0],[40,25,20]],
            outlines=[dict(z=[0,3],area=1000,bbox=[0,0,40,25]),dict(z=[3,6],area=10,bbox=[0,0,2,5]),dict(z=[6,20],area=400,bbox=[0,0,20,20])])
    geom=physics.mesh_evidence(pk)
    assert any(d['confirmed'] for d in geom['decks']) is expected

def test_no_podium_no_roof_no_deck(physics):
    assert physics.mesh_evidence(dict(outlines=[],mesh_frame=None))==dict(roofs=[],decks=[])

def test_stable_and_conflicting_spacings(physics):
    assert physics.spacing(dict(storeys=[dict(rise=3,bands=10),dict(rise=3.01,bands=10)]))['stable']
    assert not physics.spacing(dict(storeys=[dict(rise=3,bands=10),dict(rise=4,bands=10)]))['stable']


def test_elevation_fitted_candidate_cannot_override_stable_spacing(physics):
    raw=[dict(id='G',h=3,z=0),dict(id='F1',h=3),dict(id='F2',h=3),dict(id='F3',h=3)]
    wrong=[dict(r) for r in raw];wrong[1]['h']=2.7
    pk=dict(storeys=[dict(z=[3,12],rise=3,bands=3)],storey_geometry=dict(roofs=[],decks=[]))
    ev=dict(scopes={},sequence=[],skipped=[],heights={})
    c=physics.constrain([dict(levels=wrong,automatic=True),dict(levels=raw)],pk,raw,ev)
    assert c[0]['levels']==raw and not c[-1].get('automatic')


def test_unmarked_double_height_gets_equal_split_comparison(physics):
    raw=[dict(id='G',h=3),dict(id='F1',h=8),dict(id='F2',h=3),dict(id='RF',h=1)]
    pk=dict(storeys=[dict(z=[11,20],rise=3,bands=3)],storey_geometry=dict(roofs=[],decks=[]))
    ev=dict(scopes={},sequence=[],skipped=[],heights={})
    cs=physics.constrain([dict(levels=raw)],pk,raw,ev)
    assert any([r['h'] for r in c['levels']]==[3,4,4,3,1] for c in cs)


def test_two_podium_roofs_kept_as_separate_evidence(physics):
    raw=[dict(id='G',h=3),dict(id='F1',h=3)]
    pk=dict(storeys=[],storey_geometry=dict(roofs=[dict(z=3,area_m2=100),dict(z=6,area_m2=80)],decks=[]))
    c=physics.constrain([dict(levels=raw)],pk,raw,dict(heights={}))
    assert len(c[0]['evidence']['podium']['roofs'])==2


@pytest.mark.parametrize('sealed',[False,True])
def test_transition_uses_tower_even_when_section_started_below_probe(physics,sealed):
    import shapely as sh
    shells=importlib.import_module('shells')
    def row(z,w):
        return dict(z=z,area=w*w,polygons=[dict(outer=[[0,0],[w,0],[w,w],[0,w]],holes=[])])
    rows=[row([0,3],30),row([3,30],15)]
    level=dict(id='F2',z=2.9,height=3,template='p',part='main')
    b=SimpleNamespace(data=dict(plans=dict(p=dict(outline=[0,0,30,30]))),levels=[level],review=[],
                      pack=dict(outlines=rows,drawings=[],storey_geometry=dict(roofs=[dict(z=3,area_m2=600)],decks=[])),
                      outline=lambda ref:sh.box(0,0,30,30))
    if sealed:b.pack['storey_geometry']['decks']=[dict(z=[3,6],section_ratio=.01,background_fraction=[0,0],confirmed=False)]
    shells.assign(b)
    result=b.data['plans'][level['template']]['outline']
    assert result==[0,0,30,30] if sealed else result.startswith('mesh@')
    assert not b.errors if hasattr(b,'errors') else True
