"""首层合成图及声明接入，不依赖地块或模型。"""
import copy
import importlib
import json
from pathlib import Path
from collections import defaultdict
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image,ImageFilter


@pytest.fixture
def bays(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'src/agent/decl/engine'))
    return importlib.import_module('bays')


def facade(kind='shops',blocked=False,scale=25):
    a=np.full((round(5*scale),round(24*scale),3),[138,119,101],dtype=np.uint8)
    spans=[(3+3*i,4.8+3*i) for i in range(6)] if kind=='shops' else [(4,10)] if kind=='drive' else [(4,6.2)]
    for l,r in spans:
        x,X=round(l*scale),round(r*scale)
        a[:round(2.8*scale),x:X]=[180,205,220] if kind=='shops' else [28,35,34] if kind=='drive' else [78,81,83]
        if kind=='shops':
            for col in range(x+4,X,7):a[:round(2.8*scale),col:col+1]=[130,145,170]
        if kind=='drive':
            a[round(.5*scale):round(.7*scale),x+round(.5*scale):X-round(.8*scale)]=[50,58,50]
            a[round(.9*scale):round(1.7*scale),x+round(.8*scale):X-round(.6*scale)]=[62,67,61]
        if kind=='shutter':
            for y in range(2,round(2.8*scale),4):a[y:y+1,x:X]=[110,115,117]
    if blocked:
        x,X=[round(v*scale) for v in spans[2]]
        a[:round(2.15*scale),x-2:X+2]=[138,119,101]
    return a,spans


def test_equal_shops_are_individual_and_group_only_same_rhythm(bays):
    a,expected=facade()
    d=bays.scan(a,25,height=4)
    assert len(d['boxes'])==len(expected)
    assert np.max(abs(np.array([b['x'] for b in d['boxes']])-expected))<.15
    groups=bays.groups('W',d['boxes'])
    assert len(groups)==1 and groups[0]['count']==6
    assert groups[0]['pitch']==pytest.approx(3,abs=.05)


def test_middle_occlusion_retains_rhythm_and_marks_inference(bays):
    a,expected=facade(blocked=True)
    d=bays.scan(a,25,height=4)
    assert len(d['boxes'])==6
    assert np.max(abs(np.array([b['x'] for b in d['boxes']])-expected))<.2
    assert any(b.get('inferred') for b in d['boxes'])


@pytest.mark.parametrize('kind,token',[('drive','open'),('shutter','loading')])
def test_drive_and_dense_horizontal_shutter(bays,kind,token):
    a,spans=facade(kind)
    d=bays.scan(a,25,height=4)
    assert len(d['boxes'])==1
    assert d['boxes'][0]['default']==token
    assert np.max(abs(np.array(d['boxes'][0]['x'])-spans[0]))<.15


@pytest.mark.parametrize('blur',[False,True])
def test_stone_wall_and_blurred_facade_do_not_invent_openings(bays,blur):
    if blur:
        a,_=facade();a=np.asarray(Image.fromarray(a[::-1]).filter(ImageFilter.GaussianBlur(18)))[::-1]
    else:
        a=np.full((125,600,3),[140,130,120],dtype=np.uint8)
        a[::10]=[135,125,115]
    assert bays.scan(a,25,height=4)['boxes']==[]


def box(x=(3,4.8),token='curtain'):
    return dict(side='W',kind='opening',x=list(x),z=[0,2.8],confidence=.58,
                default=token,measured=True,appearance='亮底竖条纹',reason='连续竖边')


def builder(records,directives=(),manual=()):
    return SimpleNamespace(pack=dict(version=7,mesh_frame=None),directives={'W':list(directives)},
        copy_faces={},levels=[dict(id='G',z=0,height=4)],rows=defaultdict(list,{'W':list(manual)}),
        stats={},review=[],errors=[])


def test_use_lists_only_scopes_wall_and_unspecified_guesses(bays,tmp_path):
    import cladding
    records=bays.groups('W',[box(),box((6,7.8)),box((9,10.8)),box((15,17),'待认')])
    (tmp_path/'rows.json').write_text(json.dumps(records),encoding='utf8')
    b=builder(records,[('W[0]',dict(use=['Wg1'],only=[2],**{'as':'door'})),
                       ('W[1]',dict(use='Wg2',**{'as':'wall'}))])
    cladding.expand(b,tmp_path)
    assert not b.errors
    rows=b.rows['W']
    assert [(r['kind'],r.get('door')) for r in rows]==[('curtain',None),('door',[6,7.8]),('curtain',None)]
    assert all(r['confidence']<=.45 for r in rows if not r.get('edited'))
    b=builder(records,[('W[0]',dict(use='Wg1',**{'as':'open','from':5,'to':8}))])
    cladding.expand(b,tmp_path)
    assert sum(r['aperture']=='open' for r in b.rows['W'])==1
    assert any('材质待认' in t for t in b.review)
    assert any(r['kind']=='curtain' and r['from']==15 for r in b.rows['W'])
    b=builder(records,[('W[0]',dict(use='Wg1',**{'as':'curtain'}))])
    cladding.expand(b,tmp_path)
    assert all(r['glass_z']==[0,2.8] for r in b.rows['W'] if r.get('edited'))


def test_manual_snap_exact_and_glass_covering_drive_review(bays):
    records=bays.groups('W',[box(),box((12,19),'open')])
    rows=[dict(key='W[0]',kind='curtain',selected={'G'},**{'from':3.4,'to':5.1}),
          dict(key='W[1]',kind='door',selected={'G'},door=[3.4,5.1],height=2.6,exact=True),
          dict(key='W[2]',kind='curtain',selected={'G'},**{'from':10,'to':21})]
    b=builder(records,manual=copy.deepcopy(rows));bays.snap(b,records)
    assert [b.rows['W'][0][k] for k in ('from','to')]==[3,4.8]
    assert b.rows['W'][1]['door']==[3.4,5.1]
    assert b.stats['bay_snap'][0]['evidence']=='连续竖边'
    assert any('12.00–19.00' in t and '车道口' in t for t in b.review)


def test_unrelated_openings_never_share_a_group_and_bad_only_rejected(bays):
    rows=bays.groups('W',[box(),box((6,7.8)),box((14,20),'open'),box((24,30),'open')])
    assert [len(r['boxes']) for r in rows]==[2,1,1]
    with pytest.raises(ValueError):bays.validate_selection(dict(only=[0]),rows[0])
    with pytest.raises(ValueError):bays.validate_selection(dict(only=[3]),rows[0])


def test_snap_only_moves_ground_when_a_manual_row_also_spans_upper_floors(bays):
    records=bays.groups('W',[box()])
    row=dict(key='W[0]',kind='curtain',selected={'G','F1'},**{'from':3.4,'to':5.1})
    b=builder(records,manual=[row]);bays.snap(b,records)
    upper=next(r for r in b.rows['W'] if r['selected']=={'F1'})
    ground=next(r for r in b.rows['W'] if r['selected']=={'G'})
    assert upper['from']==3.4 and upper['to']==5.1
    assert ground['from']==3 and ground['to']==4.8


def test_partial_survey_preserves_uncovered_legacy_ground(bays,monkeypatch):
    old=[dict(id='Wg1',kind='opening',side='W',boxes=[box((12,18),'open')])]
    new=bays.groups('W',[box()])
    monkeypatch.setattr(bays,'survey',lambda *a,**k:dict(rows=new,boxes=new[0]['boxes'],unclear=[],walls=[]))
    pack=dict(street={'W':{'z_m':0}})
    landed=bays.integrate(pack,{'W':old},{'West':None})['W']
    assert any(r['boxes'][0]['x']==[12,18] for r in landed)
    assert any(r['measured'] for r in landed if r.get('measured'))
