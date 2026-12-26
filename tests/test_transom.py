"""用合成贴图核量测与接入；不依赖楼名、联网或本机项目。"""
import importlib
from pathlib import Path
from types import SimpleNamespace
import numpy as np
from PIL import Image
import pytest


@pytest.fixture
def transom(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'src/agent/decl/engine'))
    return importlib.import_module('transom')


def facade(module,lines=(.35,2.25),reflection=False,shift=0,period=3.45,noise=False):
    bounds=[[0,0,0],[12,8,40]]
    size=(448,1288)
    sc,px=module.camera(bounds,'S',size)
    yy,xx=np.mgrid[:size[1],:size[0]]
    rng=np.random.default_rng(3)
    data=np.full(size[::-1],90.)
    levels=[dict(id=f'F{i}',z=3+i*period+shift,height=period) for i in range(9)]
    for i in range(11):
        for line in lines:
            y=px(0,3+i*period+line)[1]
            data+=65*np.exp(-((yy-y)/(sc*.035))**2)
    if reflection:
        data[:,40:150]+=60*np.sin(yy[:,40:150]/13+xx[:,40:150]/8)
        data+=15*np.sin(yy/100+xx/13)
    if noise:data+=rng.normal(0,3,data.shape)
    return Image.fromarray(np.uint8(np.clip(data,0,255))),bounds,levels


def test_two_transoms(transom):
    im,bounds,levels=facade(transom)
    r=transom.measure(im,bounds,'S',[0,12],levels)
    assert r['ok'],r
    assert r['glass_z']==pytest.approx([.35,2.25],abs=.06)
    assert r['count']==9
    assert r['period']==pytest.approx(3.45,abs=.03)


@pytest.mark.parametrize('lines',[(),(.35,)])
def test_no_or_one_transom_is_not_a_measurement(transom,lines):
    im,bounds,levels=facade(transom,lines=lines)
    assert not transom.measure(im,bounds,'S',[0,12],levels)['ok']


def test_reflection_does_not_change_pair(transom):
    im,bounds,levels=facade(transom,reflection=True,noise=True)
    r=transom.measure(im,bounds,'S',[0,12],levels)
    assert r['ok'],r
    assert r['glass_z']==pytest.approx([.35,2.25],abs=.08)


def test_wrong_storey_height_reports_texture_period(transom):
    im,bounds,levels=facade(transom)
    for i,l in enumerate(levels):l.update(z=3+i*3.7,height=3.7)
    r=transom.measure(im,bounds,'S',[0,12],levels)
    assert not r['ok'] and '周期' in r['reason']
    assert r['period']==pytest.approx(3.45,abs=.03)


def test_floor_offset_does_not_snap_texture_lines(transom):
    im,bounds,levels=facade(transom,shift=.25)
    r=transom.measure(im,bounds,'S',[0,12],levels)
    assert r['ok'],r
    assert r['glass_z']==pytest.approx([.1,2.0],abs=.06)


def test_isolated_reflection_is_not_repeated_transom(transom):
    im,bounds,levels=facade(transom,lines=())
    pixels=np.asarray(im).copy();sc,px=transom.camera(bounds,'S',im.size)
    for z in (6.8,8.7):
        y=round(px(0,z)[1]);pixels[y-1:y+2,:]=220
    assert not transom.measure(Image.fromarray(pixels),bounds,'S',[0,12],levels)['ok']


def test_glass_z_wins_over_spandrel_and_measurement(transom):
    authoring=importlib.import_module('authoring')
    l=dict(id='F1',height=3.45)
    result=dict(ok=True,levels=['F1'],glass_z=[.35,2.25])
    r=dict(glass_z=[.2,3.45],spandrel=1,_transoms={'F1':result})
    assert authoring.clear_glass(None,l,r,r['glass_z'])==[.2,3.45]
    del r['glass_z']
    assert authoring.clear_glass(None,l,r,[0,3.45])==[.35,2.25]
    result['ok']=False
    assert authoring.clear_glass(None,l,r,[0,3.45])==[0,2.45]


def test_only_manual_majority_cut_removes_narrow_remnant(transom):
    cladding=importlib.import_module('cladding')
    assert cladding.trim_manual_fragments((0,8,0,3),[(0,.42,0,3)],[(.42,8,0,3)])==[]
    assert cladding.trim_manual_fragments((0,.42,0,3),[(0,.42,0,3)],[])==[(0,.42,0,3)]
    assert cladding.trim_manual_fragments((0,8,0,3),[(0,.42,0,3),(1,8,0,3)],[(.42,1,0,3)])==[(0,.42,0,3),(1,8,0,3)]
    assert cladding.trim_manual_fragments((0,8,0,3),[(0,.42,0,3)],[(.42,8,0,.3)])==[(0,.42,0,3)]


def test_apply_measures_auto_and_manual_and_warns_once(transom,tmp_path):
    import json
    authoring=importlib.import_module('authoring')
    im,bounds,levels=facade(transom)
    im.save(tmp_path/'South.webp')
    (tmp_path/'rows.json').write_text('[]')
    manual=dict(kind='curtain',side='S',key='S[0]',selected={l['id'] for l in levels},spandrel=.7,**{'from':0,'to':12})
    auto=dict(manual,key='S1',auto=True,glass_z=[0,3.45]);auto.pop('spandrel')
    b=SimpleNamespace(pack=dict(bounds=bounds),levels=levels,rows={'S':[manual,auto]},review=[],stats={})
    transom.apply(b,tmp_path)
    assert len(b.review)==1 and 'spandrel' in b.review[0]
    assert '9 层' in b.review[0]
    for row in (manual,auto):
        assert authoring.clear_glass(b,levels[0],row,[0,3.45])==pytest.approx([.35,2.25],abs=.06)
    assert len(b.stats['transoms'])==1


def test_tall_window_draft_splits_and_measures_each_floor(transom,tmp_path):
    import json
    from collections import defaultdict
    cladding=importlib.import_module('cladding')
    im,bounds,levels=facade(transom)
    im.save(tmp_path/'South.webp')
    box=dict(kind='window',side='S',x=[0,12],z=[3,34.05],confidence=.9)
    (tmp_path/'rows.json').write_text(json.dumps([dict(id='S1',side='S',kind='window',boxes=[box])]))
    b=SimpleNamespace(pack=dict(version=7,bounds=bounds),levels=levels,rows=defaultdict(list),
                      copy_faces={},directives={},review=[],stats={},errors=[])
    cladding.expand(b,tmp_path)
    assert len(b.rows['S'])==9
    assert all(row['kind']=='curtain' for row in b.rows['S'])
    transom.apply(b,tmp_path)
    assert all(next(iter(row['_transoms'].values()))['ok'] for row in b.rows['S'])
