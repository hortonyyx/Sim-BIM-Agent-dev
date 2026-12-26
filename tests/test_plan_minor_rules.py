"""合成米格回归：虚线短端、核心筒营业碎块及保守边界。"""
import importlib
import os
from pathlib import Path
from types import SimpleNamespace
import copy
import numpy as np
import shapely as sh
import pytest

@pytest.fixture
def api(monkeypatch):
    root=Path(os.environ.get('DECL_TEST_ENGINE',Path(__file__).resolve().parents[1]))
    monkeypatch.syspath_prepend(str(root/'src/agent/decl/engine'))
    return SimpleNamespace(root=root,**{n:importlib.import_module(n) for n in ('public','plan_doors','records')})

def cell(name,p,role,rest=False,core=False):
    return dict(base=name,p=p,role=role,rest=rest,core=core)

def test_virtual_short_end_continues_measured_line(api):
    cells={'unit':cell('unit',sh.box(0,0,6,4.04),'office.general'),
           'hall':cell('hall',sh.box(4.15,4.04,6,7),'circulation.general')}
    wall=sh.LineString([(4.15,4.04),(6,4.04)])
    plan=dict(raw={},virtual=[('unit','neighbor',sh.LineString([(0,4),(4,4)]))])
    field=api.public.Field((np.full((200,200),255,dtype=np.uint8),20,0,10),[],np.eye(3))
    layout=dict(plan=plan,cells=cells,field=field,matches=[],hosts=[('unit','hall',wall)])
    virtual={}
    api.plan_doors.boundaries(layout,virtual)
    assert virtual[('unit','hall')][0].equals(wall)
    for mode in ('solid','door','displaced','unmeasured','perpendicular'):
        trial=dict(layout,plan=copy.deepcopy(plan))
        trial['field']=api.public.Field((np.full((200,200),255,dtype=np.uint8),20,0,10),[],np.eye(3))
        if mode=='solid':trial['field'].ink[118:122,82:122]=True
        if mode=='door':trial['field'].doors=[dict(pt=wall.centroid,axis=0,width=.9)]
        if mode=='displaced':trial['plan']['virtual']=[('unit','neighbor',sh.LineString([(0,3),(4,3)]))]
        if mode=='unmeasured':trial['plan']['virtual']=[]
        if mode=='perpendicular':trial['plan']['virtual']=[('unit','neighbor',sh.LineString([(4,0),(4,4)]))]
        found={}
        api.plan_doors.boundaries(trial,found)
        assert not found,mode

def fragments():
    p=sh.box(3,3,5,5);core=sh.box(2,3,3,5)
    cells={'fragment':cell('rest',p,'retail.general',rest=True),
           'main':cell('rest',sh.box(0,0,20,2),'retail.general',rest=True),
           'core':cell('core',core,'shaft.lift',core=True),
           'hall':cell('hall',sh.box(2,2,6,6).difference(sh.union_all([p,core])),'circulation.lobby')}
    b=SimpleNamespace(data={},levels=[],review=[],stats={})
    return b,dict(raw={},direct_image=None),cells,sh.box(0,0,20,20)

def test_core_retail_fragment_merges_or_becomes_service(api):
    b,plan,cells,out=fragments()
    original=sh.union_all([v['p'] for v in cells.values()])
    api.records.merge_cells(b,'layout',plan,cells,out)
    assert 'fragment' not in cells
    assert sh.union_all([v['p'] for v in cells.values()]).equals(original)
    assert cells['hall']['p'].contains(sh.Point(4,4))
    b,plan,cells,out=fragments()
    cells.pop('hall')
    cells['core']['p']=sh.box(2,2,6,6).difference(cells['fragment']['p'])
    area=sum(v['p'].area for v in cells.values())
    api.records.merge_cells(b,'layout',plan,cells,out)
    assert cells['fragment']['role']=='service.utility'
    assert sum(v['p'].area for v in cells.values())==area
    for mode in ('explicit','measured','front','door','large','no_core'):
        b,plan,cells,out=fragments()
        if mode=='explicit':cells['fragment']['rest']=False
        if mode=='measured':plan['direct_image']='sheet'
        if mode=='front':out=sh.box(3,3,20,20)
        if mode=='door':plan['raw']['doors']=[['rest','hall',[5,4],1]]
        if mode=='large':cells['main']['p']=sh.box(0,0,5,2)
        if mode=='no_core':cells['core']['core']=False
        before=copy.deepcopy(cells)
        api.records.merge_cells(b,'layout',plan,cells,out)
        assert cells==before,mode



def test_small_service_rooms_reach_plan_review(api):
    import ast,json,re
    path=api.root/'src/agent/decl/review/inspection.py'
    tree=ast.parse(path.read_text('utf-8-sig'))
    wanted={'CHECKS','RULE'}
    nodes=[n for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in wanted for t in n.targets)
           or isinstance(n,ast.FunctionDef) and n.name in ('requirements','fingerprint')]
    generate=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='generate')
    nodes.append(next(n for n in generate.body if isinstance(n,ast.FunctionDef) and n.name=='add'))
    import hashlib
    namespace=dict(Path=Path,json=json,re=re,hashlib=hashlib,__file__=str(path),qs=[],entries={},out=Path('sheets'),run=Path('.'))
    exec(compile(ast.Module(body=nodes,type_ignores=[]),str(path),'exec'),namespace)
    for ident in ('plan-1-core','plan-1-units','unpictured'):
        for body in ('room list','room list '*600):
            namespace['add'](ident,'review','compare source',[body],[],{}, {})
            prompt=namespace['qs'][-1]['text']
            assert '画着坐便器的是厕所' in prompt and '画着轿厢框的是电梯' in prompt and '没写字' in prompt
    namespace['add']('N-upper','review','compare source',[],[],{}, {})
    assert '画着坐便器的是厕所' not in namespace['qs'][-1]['text']
