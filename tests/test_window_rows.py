"""窗排规整和补排的几何、贴图及接入回归，不调用模型。"""


def test_dense_horizontal_texture_is_hint_and_preserves_kind(rows):
    bounds=[[0,0,0],[12,8,6]];ls=[dict(id='G',z=0,height=6)]
    im=Image.new('RGB',(688,388),(175,145,125));draw=ImageDraw.Draw(im)
    _,pixel=rows.camera(bounds,'S',im.size)
    for x,horizontal in ((2,True),(7,False)):
        a,b=pixel(x,4);c,d=pixel(x+2,2)
        draw.rectangle((a,b,c,d),fill=(45,60,75))
        for t in np.arange(.15,1.9,.22):
            if horizontal:
                _,y=pixel(x,2+t);draw.line((a,y,c,y),fill=(145,155,165),width=2)
            else:
                u,_=pixel(x+t,2);draw.line((u,b,u,d),fill=(145,155,165),width=2)
    data=[dict(id='S1',side='S',kind='window',boxes=[dict(side='S',kind='window',x=[x,x+2],z=[2,4],confidence=.9) for x in (2,7)])]
    before=copy.deepcopy(data)
    result=rows.window_rows(Path('.'),dict(bounds=bounds),data,ls,{'S':im})
    hints=result.get('texture_hints',[])
    assert len(hints)==1 and hints[0]['x']==[2,4] and '疑似百叶' in hints[0]['reason']
    assert [[(b['kind'],b['x'],b['z']) for b in r['boxes']] for r in data]==[[(b['kind'],b['x'],b['z']) for b in r['boxes']] for r in before]
    assert data[0]['kind']=='window'



def test_measured_frames_fill_two_windows_and_move_inferred_jamb_off_wall(rows):
    bounds=[[0,0,0],[32,10,9]];ls=[dict(id='G',z=0,height=9)]
    im=Image.new('RGB',(1688,538),(180,150,125));draw=ImageDraw.Draw(im)
    _,pixel=rows.camera(bounds,'S',im.size)
    for x in (2,7,12,17,22,27):
        a,b=pixel(x,6.2);c,d=pixel(x+2,4.1)
        draw.rectangle((a,b,c,d),fill=(40,90,120),outline=(10,10,10),width=2)
    boxes=[dict(side='S',kind='window',x=[x,x+2],z=[4,6],confidence=.9) for x in (2,22,27)]
    bad=dict(side='S',kind='window',x=[6.2,8.2],z=[4,6],confidence=.55,row_added=True)
    data=[dict(id='S1',side='S',kind='window',boxes=boxes+[bad])]
    result=rows.window_rows(Path('.'),dict(bounds=bounds),data,ls,{'S':im})
    added=result['added']
    assert len(added)==2
    assert sorted(b['x'][0] for b in added)==pytest.approx([12,17],abs=.1)
    assert bad['x']==pytest.approx([7,9],abs=.1)
    assert result['frame_repairs']
    assert len([b for r in data for b in r['boxes']])==6

import copy
import importlib
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
import pytest


@pytest.fixture
def rows(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'src/agent/decl/engine'))
    return importlib.import_module('transom')


def levels(n=4):
    return [dict(id=f'F{i}',z=i*3.,height=3.) for i in range(n)]


def records(ls,shifts=None):
    shifts=shifts or [0]*len(ls)
    boxes=[]
    for l,d in zip(ls,shifts):
        boxes.extend(dict(side='S',kind='window',x=[x+d,x+1.5+d],
                          z=[l['z']+.6+d,l['z']+2.4+d],confidence=.9)
                     for x in (1,4,7))
    return [dict(id='S1',side='S',kind='window',boxes=boxes)]


def local_signature(data,ls):
    return [[(tuple(b['x']),tuple(round(v-l['z'],6) for v in b['z']))
             for r in data for b in r['boxes'] if l['z']<=b['z'][0]<l['z']+3] for l in ls]


def test_same_height_columns_and_sill_head_become_identical(rows):
    ls=levels();data=records(ls,[-.06,.02,.04,.07])
    report=rows.normalize_windows(data,ls)
    signatures=local_signature(data,ls)
    assert report['rows']==4 and all(s==signatures[0] for s in signatures)
    assert all(b['measured_box'] for b in data[0]['boxes'])


@pytest.mark.parametrize('change',['x','z','count','kind','height'])
def test_real_changes_stay_distinct(rows,change):
    ls=levels(2);data=records(ls)
    second=data[0]['boxes'][3:]
    if change in ('x','z'):
        for b in second:b[change]=[v+.35 for v in b[change]]
    elif change=='count':data[0]['boxes'].pop()
    elif change=='kind':
        for b in second:b['kind']='curtain'
    else:ls[1]['height']=3.2
    before=copy.deepcopy(data)
    report=rows.normalize_windows(data,ls)
    assert data==before and not report['groups']


def test_group_median_absorbs_two_pixel_quantization(rows):
    ls=levels(3);data=records(ls,[0,.1,.2])
    rows.normalize_windows(data,ls)
    signatures=local_signature(data,ls)
    assert signatures[0]==signatures[1]==signatures[2]


def test_same_row_widths_within_ten_cm(rows):
    ls=levels(1);data=records(ls)
    data[0]['boxes'][0]['x'][1]-=.08
    rows.normalize_windows(data,ls)
    assert np.ptp([np.ptp(b['x']) for b in data[0]['boxes']])<1e-6


def test_true_narrow_window_keeps_its_size(rows):
    ls=levels(1);data=records(ls)
    data[0]['boxes'][0]['x'][1]-=.2
    before=copy.deepcopy(data)
    rows.normalize_windows(data,ls)
    assert data==before


def test_exact_box_and_exact_row_untouched(rows):
    ls=levels(2);data=records(ls,[0,.08])
    data[0]['exact']=True
    before=copy.deepcopy(data)
    rows.normalize_windows(data,ls)
    assert data==before
    data[0].pop('exact')
    for b in data[0]['boxes']:b['exact']=True
    before=copy.deepcopy(data)
    rows.normalize_windows(data,ls)
    assert data==before


def test_texture_guard_rejects_median_regression(rows,monkeypatch):
    ls=levels(2);data=records(ls,[0,.08]);before=copy.deepcopy(data)
    def error(gray,bounds,side,box):
        return [0.01]*4 if box['x'] in [b['x'] for r in before for b in r['boxes']] else [.061]*4
    monkeypatch.setattr(rows,'edge_offsets',error)
    report=rows.normalize_windows(data,ls,{'S':Image.new('L',(300,300))},[[0,0,0],[12,8,12]])
    assert report['rejected']==2 and data==before


def test_individual_outlier_does_not_veto_a_row(rows,monkeypatch):
    ls=levels(2);data=records(ls,[0,.08]);before=copy.deepcopy(data)
    def error(gray,bounds,side,box):
        unchanged=box['x'] in [b['x'] for r in before for b in r['boxes']]
        return [.1]*4 if unchanged else [0,0,0,.16]
    monkeypatch.setattr(rows,'edge_offsets',error)
    report=rows.normalize_windows(data,ls,{'S':Image.new('L',(300,300))},[[0,0,0],[12,8,12]])
    assert report['rejected']==0 and data!=before


def test_isolated_wrong_sill_needs_both_neighbours(rows):
    ls=levels(3);data=records(ls)
    for l in ls:
        data[0]['boxes'].append(dict(side='S',kind='window',x=[10,11.5],z=[l['z']+.6,l['z']+2.4],confidence=.9))
    bad=data[0]['boxes'][4];bad['z']=[bad['z'][0]+.5,bad['z'][1]]
    report=rows.normalize_windows(data,ls)
    assert report['repairs'] and bad['z']==pytest.approx([3.6,5.4])


def test_fractional_storey_rounds_each_step_and_keeps_absolute_anchor(rows):
    declare=importlib.import_module('declare')
    b=declare.Building(dict(levels=[dict(id='G-F3',h=3.43925,plan='p'),dict(id='RF',z=13.757,h=2,plan='p')],plans=dict(p=dict(outline=[0,0,12,8],rooms='office.general'))),dict(drawings=[],outlines=[],facts={}))
    assert [l['height'] for l in b.levels[:3]]==[3.439]*3
    assert b.levels[3]['height']==3.44 and b.levels[4]['z']==13.757


def drawing(rows,ls,missing=(4,),occlusion=False,solid=False):
    bounds=[[0,0,0],[12,8,12]]
    im=Image.new('RGB',(688,688),(180,160,145));draw=ImageDraw.Draw(im)
    _,px=rows.camera(bounds,'S',im.size)
    for l in ls:
        for x in (1,4,7,10):
            if solid and x in missing:continue
            a,b=px(x,l['z']+2.4);c,d=px(x+1.5,l['z']+.6)
            # 缺识别的窗故意使用浅色帘，框仍然存在。
            draw.rectangle((a,b,c,d),fill=(220,220,210) if x in missing else (45,65,85),outline=(15,15,15),width=3)
    if occlusion:
        _,top=px(0,2.0)
        draw.rectangle((0,top,im.width,im.height),fill=(150,145,140))
    data=records(ls)
    data[0]['boxes']=[b for b in data[0]['boxes'] if b['x'][0] not in missing]
    # 三个识别窗才触发本排找框。
    for l in ls:
        data[0]['boxes'].append(dict(side='S',kind='window',x=[10,11.5],
                                    z=[l['z']+.6,l['z']+2.4],confidence=.9))
    return data,im,bounds


def test_light_curtain_missing_window_uses_frame_evidence(rows):
    ls=levels(1);data,im,bounds=drawing(rows,ls)
    report=rows.complete_windows(data,ls,{'S':im},bounds)
    assert any(abs(b['x'][0]-4)<.15 for b in report['added'])
    assert all(b['row_added'] and b['inferred'] and '补排' in b['reason'] for b in report['added'])


def test_pitch_alone_never_fills_solid_wall(rows):
    ls=levels(1);data,im,bounds=drawing(rows,ls,solid=True)
    assert not rows.complete_windows(data,ls,{'S':im},bounds)['added']


def test_occluded_bottom_needs_two_upper_rows_and_visible_head(rows):
    ls=levels(3);data,im,bounds=drawing(rows,ls,missing=(),occlusion=True)
    data[0]['boxes']=[b for b in data[0]['boxes'] if b['z'][0]>3]
    report=rows.complete_windows(data,ls,{'S':im},bounds)
    lower=[b for b in report['added'] if b['z'][0]<3]
    assert len(lower)==4 and all(b['evidence']['partial'] for b in lower)


def test_no_visible_head_means_no_inferred_full_window(rows):
    ls=levels(3);data,im,bounds=drawing(rows,ls,missing=(),occlusion=True)
    _,px=rows.camera(bounds,'S',im.size);_,top=px(0,2.8)
    ImageDraw.Draw(im).rectangle((0,top,im.width,im.height),fill=(150,145,140))
    data[0]['boxes']=[b for b in data[0]['boxes'] if b['z'][0]>3]
    report=rows.complete_windows(data,ls,{'S':im},bounds)
    assert not any(b['z'][0]<3 for b in report['added'])


def test_absent_texture_does_not_normalize_old_pack(rows,tmp_path):
    ls=levels(2);data=records(ls,[0,.1]);before=copy.deepcopy(data)
    report=rows.window_rows(tmp_path,{'bounds':[[0,0,0],[12,8,12]]},data,ls)
    assert data==before and report['rows']==0


def test_closed_gap_light_window_needs_color_but_not_dark_glass(rows):
    ls=levels(1);data,im,bounds=drawing(rows,ls)
    result=rows.complete_windows(data,ls,{'S':im},bounds)
    assert any(abs(sum(b['x'])/2-4.75)<.1 and b['evidence']['gap'] for b in result['added'])


def test_mesh_thin_ring_removed_and_tower_retained(rows):
    pack=dict(outlines=[dict(z=[0,3],polygons=[dict(outer=[[0,0],[10,0],[10,10],[0,10]],holes=[[[.2,.2],[9.8,.2],[9.8,9.8],[.2,9.8]]])]),
                        dict(z=[3,6],polygons=[dict(outer=[[0,0],[10,0],[10,10],[0,10]],holes=[])])])
    data=[dict(id='E1',side='E',boxes=[dict(kind='window',x=[2,4],z=[.5,2.5]),dict(kind='window',x=[2,4],z=[3.5,5.5])])]
    removed=rows.mesh_window_filter(pack,data)
    assert len(removed)==1 and data[0]['boxes'][0]['z']==[3.5,5.5]


def test_mesh_exact_and_unknown_section_are_retained(rows):
    data=[dict(id='E1',side='E',boxes=[dict(kind='window',x=[2,4],z=[.5,2.5],exact=True)])]
    assert not rows.mesh_window_filter(dict(outlines=[]),data)


def test_cached_gradients_match_uncached_edge_offsets(rows):
    ls=levels(1);data,im,bounds=drawing(rows,ls,missing=())
    g=np.asarray(im.convert('L'),dtype='f');cache=(g,(abs(np.diff(g,axis=1)),abs(np.diff(g,axis=0))))
    for b in data[0]['boxes']:
        assert rows.edge_offsets(cache,bounds,'S',b)==pytest.approx(rows.edge_offsets(g,bounds,'S',b))


def test_normalized_windows_rooms_and_doors_are_strictly_identical(rows,tmp_path):
    import json
    ls=[dict(id='F1',z=3.,height=3.),dict(id='F2',z=6.,height=3.)]
    source=records(ls,[0,.08]);rows.normalize_windows(source,ls)
    pack=tmp_path/'pack';pack.mkdir()
    (pack/'pack.json').write_text(json.dumps(dict(version=7,bounds=[[0,0,0],[12,8,9]],
        drawings=[],outlines=[],facts={},mesh_frame=None)),encoding='utf8')
    (pack/'rows.json').write_text(json.dumps(source),encoding='utf8')
    data=dict(levels=[dict(id='G-F3',h=3,plan='p')],plans=dict(p=dict(outline=[0,0,12,8],
        rooms={'a':['office.general',0,0,6,8],'b':['circulation.general',6,0,12,8]},
        doors=[['a','b',[6,4],1]])))
    path=tmp_path/'building.json';path.write_text(json.dumps(data),encoding='utf8')
    assert importlib.import_module('go').run(path)==0
    model=json.loads((tmp_path/'out/building.json').read_text(encoding='utf-8-sig'))
    floors=model['floors']
    assert len(floors)==4 and floors[1]['identical_group']==floors[2]['identical_group']


def test_short_sign_is_not_extended_to_a_full_window(rows):
    ls=levels(1);data,im,bounds=drawing(rows,ls,solid=True)
    _,px=rows.camera(bounds,'S',im.size)
    a,b=px(4,2.);c,d=px(5.5,1.3)
    ImageDraw.Draw(im).rectangle((a,b,c,d),fill=(240,240,225),outline='black',width=3)
    assert not rows.complete_windows(data,ls,{'S':im},bounds)['added']
