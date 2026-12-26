"""Synthetic pixels and observations; no case assets or provider calls."""
import importlib
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
import pytest

from tests.test_reading_next import reader_engine, prepared, drive, answer


@pytest.fixture
def photos(reader_engine):
    return importlib.import_module('reading_photos')


def pack():
    return dict(bounds=[[0,0,0],[30,20,60]], ground_top=5)


def observation(**changes):
    value=dict(view='outside',match='located',side='S',span=[3,14],evidence='共同的柱、雨篷和转角',
               openings=[dict(kind='door',**{'from':7,'to':9},height=2.6,evidence='门扇及把手')],
               upper='unclear',uncertain=[])
    value.update(changes)
    return value


def row(value, kind='photo', name='用户图.jpg'):
    return dict(job=dict(kind=kind,target='input-1.webp',images=['read/assets/frozen.jpg'],photo_label=name),
                value=value,answer='read/answers/synthetic.json')


def test_pixel_routing_ignores_names_flags_and_coloured_plans(tmp_path, photos):
    rng=np.random.default_rng(14)
    yy,xx=np.indices((400,500))
    rgb=np.stack([70+xx*.2,60+yy*.3,90+xx*.1+yy*.1],axis=2)+rng.normal(0,24,(400,500,3))
    image=Image.fromarray(np.clip(rgb,0,255).astype('uint8'))
    image.save(tmp_path/'ground-plan.png')
    pk=dict(reading={'a':{}},image_sources={'a':str(tmp_path/'ground-plan.png')},captions={'a':'首层平面'},inputs=[])
    assert photos.is_photo(image)
    assert [p['id']for p in photos.sources(tmp_path,pk)]==['a']
    canvas=Image.new('RGB',(500,400),'#aaa999');draw=ImageDraw.Draw(canvas)
    for i in range(12):draw.rectangle((i*40,20,i*40+28,370),fill=['#eeeedd','#bbccff','#ccddee'][i%3],outline='black')
    assert not photos.is_photo(canvas)
    canvas.save(tmp_path/'entrance-photo.png')
    pk['image_sources']['a']=str(tmp_path/'entrance-photo.png')
    pk['inputs']=[dict(photo=True)]
    assert not photos.sources(tmp_path,pk)


def test_photo_with_white_border_and_mixed_sheet_fallback(photos):
    yy,xx=np.indices((240,180))
    a=np.stack([30+xx*.9,35+yy*.6,50+xx*.5+yy*.2],axis=2)+np.random.default_rng(8).normal(0,18,(240,180,3))
    a=np.clip(a,0,255).astype('uint8')
    photo=Image.fromarray(a)
    page=Image.new('RGB',(500,600),'white');page.paste(photo,(160,180))
    assert photos.is_photo(page)
    draw=ImageDraw.Draw(page)
    for y in range(15,570,15):draw.line((5,y,495,y),fill='black')
    assert not photos.is_photo(page)


@pytest.mark.parametrize('changes,expected', [({},True),({'view':'inside'},False),
    ({'view':'unclear'},False),({'match':'unmatched','side':'','span':None},False),
    ({'match':'side_only','span':None},False)])
def test_only_exterior_located_openings_land(tmp_path,photos,changes,expected):
    data=dict(facades={'S':[dict(window=[0,4],levels='G',**{'from':3,'to':14,'width':11,'pitch':12})]})
    doubts=[]
    photos.apply(tmp_path,data,[row(photos.normalize(observation(**changes),pack()))],doubts)
    doors=[op for op in data['facades']['S'] if 'door'in op]
    assert bool(doors)==expected
    if expected:
        assert '用户图.jpg'in doors[0]['purpose']
        assert [(op['from'],op['to'])for op in data['facades']['S'] if 'window'in op]==[(3,7),(9,14)]
        record=json.loads((tmp_path/'read/photo-evidence.json').read_bytes())
        assert record[0]['source']=='用户图.jpg' and record[0]['placed']
    else:assert doubts and data['guesses']


@pytest.mark.parametrize('label,evidence,conflict',[('solid','实墙',True),('none','明确实墙',True),
    ('none','没有确认到门',False),('window','连续玻璃',False),('unclear','看不清',False)])
def test_wall_veto_and_glass_precedence(tmp_path,photos,label,evidence,conflict):
    ground=[dict(job=dict(kind='ground',target='S:0',variant=i),value=dict(openings=[
        dict(kind=label,**{'from':3,'to':14},height=4,evidence=evidence)]))for i in range(2)]
    data={};doubts=[]
    photos.apply(tmp_path,data,[*ground,row(observation())],doubts)
    assert bool(data.get('facades',{}).get('S')) != conflict
    assert any('实墙冲突'in d['reason']for d in doubts)==conflict


def test_shop_is_glass_not_door_and_upper_is_review_only(tmp_path,photos):
    value=observation(upper='curtain')
    value['openings'][0]['kind']='shop'
    data=dict(facades={'N':[dict(curtain=True,levels='F1-F10')]});doubts=[]
    photos.apply(tmp_path,data,[row(value)],doubts)
    assert data['facades']['N']==[dict(curtain=True,levels='F1-F10')]
    assert 'window'in data['facades']['S'][0] and 'door'not in data['facades']['S'][0]
    assert any('上部照片一票'in d['reason']for d in doubts)


def test_duplicate_door_records_both_photos(tmp_path,photos):
    data={};doubts=[]
    photos.apply(tmp_path,data,[row(observation(),name='图甲.jpg'),row(observation(),name='图乙.jpg')],doubts)
    assert len(data['facades']['S'])==1
    records=json.loads((tmp_path/'read/photo-evidence.json').read_bytes())
    assert [r['source']for r in records]==['图甲.jpg','图乙.jpg']
    assert all(r['placed']for r in records)
    assert '图甲.jpg'in data['facades']['S'][0]['purpose'] and '图乙.jpg'in data['facades']['S'][0]['purpose']


@pytest.mark.parametrize('field,bad', [('span',[0,3000]),('span',[9,3]),('side','SW'),('view','随便'),
    ('openings','不知道'),('openings',[dict(kind='door',**{'from':7,'to':3000},height=2,evidence='门')]),
    ('openings',[dict(kind='door',**{'from':7,'to':9},height=float('nan'),evidence='门')]),
    ('openings',[dict(kind='door',**{'from':7,'to':9},height=20,evidence='门')])])
def test_bad_format_and_out_of_bounds_reask_then_review(photos,field,bad):
    with pytest.raises(ValueError):photos.normalize(observation(**{field:bad}),pack())
    v=photos.normalize(observation(**{field:bad}),pack(),last=True)
    assert v['uncertain']
    assert v['match']!='located' or not v['openings']


def test_null_measurements_are_review_evidence_not_bad_answers(tmp_path,photos):
    """The question lets a reader write null, so null must neither re-ask nor lose the opening."""
    seen=dict(kind='door',**{'from':None,'to':None},height=None,evidence='金色门框和拉手')
    lane=dict(kind='driveway',**{'from':4,'to':9},height=None,evidence='开敞通道和车辆')
    value=photos.normalize(observation(openings=[seen,lane]),pack())
    assert [(o['kind'],o['from'],o['to'],o['height'])for o in value['openings']]==[('driveway',4,9,4)]
    assert any('人行门'in t and '3–14 米'in t for t in value['uncertain'])
    assert any('车道的高度'in t for t in value['uncertain'])
    data={};doubts=[]
    photos.apply(tmp_path,data,[row(value)],doubts)
    assert [op['open']for op in data['facades']['S']]==[[4,9]]
    assert any('未放置'in d['reason']for d in doubts)


def test_normalized_numbers_and_error_answer(photos):
    value=observation(view='室外',side='南',span=['3m','14米'])
    value['openings']=dict(kind='door',**{'from':'7m','to':'9 米'},height='2.6m',evidence='门扇')
    assert photos.normalize(value,pack())['openings'][0]['from']==7
    assert photos.normalize(None,pack(),last=True,error='SyntheticFailure')['match']=='unmatched'


def published(kind='door',boundary='outdoor'):
    return dict(floors=[dict(label='G',level='L1',height=5)],levels=[dict(id='L1',z=0)],
                faces=[dict(regions=[dict(id='r1',boundary=boundary)])],
                openings=[dict(kind=kind,regions=['r1'],polygon=dict(outer=[[3,0,0],[5,0,0],[5,0,2.5],[3,0,2.5]]))])


def test_entry_counts_landed_exterior_doors_only(photos):
    assert photos.has_entry(published())
    assert not photos.has_entry(published(boundary='space'))
    assert not photos.has_entry(published(kind='open'))


def test_missing_entry_is_added_to_existing_repair_round_and_nonblocking(tmp_path,photos,reader_engine,monkeypatch):
    run=tmp_path/'run';prepared(run)
    # This synthetic compiler normally inserts a fallback door. Exercise the
    # scheduling branch with its independent published-entry check suppressed.
    monkeypatch.setattr(photos,'has_entry',lambda _:False)
    result,_=drive(reader_engine,run)
    R=importlib.import_module('readers')
    manifests=[R.read(p)for p in (run/'read').glob('repair[0-9].json')]
    assert sum(j['kind']=='main_entry'for m in manifests for j in m['jobs'])==1
    assert result['done'] and result['passed'],result
    assert any('主入口位置待核对'in str(r)for r in result['review'])
    assert not result['errors']


def test_no_photos_with_entry_is_byte_preserving(tmp_path,photos):
    R=importlib.import_module('readers')
    (tmp_path/'read').mkdir();R.write(tmp_path/'out/building.json',published())
    data=dict(facades={'S':[dict(door=[3,5],levels='G',height=2.5)]})
    before=json.dumps(data,ensure_ascii=False)
    photos.apply(tmp_path,data,[],[])
    assert before==json.dumps(data,ensure_ascii=False)
    assert not photos.entry_pending(tmp_path)
    reply=dict(done=True,passed=True,errors=[],review=['原记录'])
    assert photos.finish_review(tmp_path,reply)==reply
    assert photos.questions(tmp_path,dict(reading={},inputs=[]))==[]


def photo_input(run):
    R=importlib.import_module('readers')
    yy,xx=np.indices((300,400))
    a=np.stack([30+xx*.5,35+yy*.6,45+xx*.3+yy*.2],axis=2)+np.random.default_rng(12).normal(0,24,(300,400,3))
    path=run/'用户图.png';Image.fromarray(np.clip(a,0,255).astype('uint8')).save(path)
    pk=R.read(run/'pack/pack.json')
    pk['reading']['photo.webp']=dict(title='photo-title.jpg')
    pk['image_sources']['photo.webp']=str(path)
    pk['captions']['photo.webp']='用户图.png'
    Image.open(path).save(run/'pack/photo-title.jpg')
    R.write(run/'pack/pack.json',pk)
    return path


def test_photo_skips_facts_and_joins_second_beat_with_frozen_images(tmp_path,photos,reader_engine):
    R=importlib.import_module('readers');run=tmp_path/'run';prepared(run);path=photo_input(run)
    first=reader_engine.next_step(run)
    assert not any(j['kind']=='facts'and j['target']=='photo.webp'for j in R.read(run/'read/beat1.json')['jobs'])
    answer(run,first)
    second=reader_engine.next_step(run)
    jobs=[j for j in R.read(run/'read/beat2.json')['jobs']if j['kind']=='photo']
    assert len(jobs)==1 and len(jobs[0]['images'])==2 and second['beat']==2
    snapshot=run/jobs[0]['images'][0];before=snapshot.read_bytes()
    Image.new('RGB',(400,300),'white').save(path)
    assert snapshot.read_bytes()==before


def test_failed_photo_answer_is_review_without_blocking_delivery(tmp_path,photos,reader_engine):
    run=tmp_path/'run';prepared(run);photo_input(run)
    result,_=drive(reader_engine,run)
    assert result['passed'] and not result['errors'],result
    assert any('用户图.png'in str(s)for s in result['review'])
    assert (run/'read/beat2-schema.json').is_file()


def test_entry_followup_preserves_photo_provenance(tmp_path,photos):
    data={};doubts=[]
    photos.apply(tmp_path,data,[row(observation(match='side_only',span=None))],doubts)
    R=importlib.import_module('readers');R.write(tmp_path/'uncertainties.json',doubts)
    entry=row(observation(evidence='图一雨篷、图二首层门符号互相对应'),kind='main_entry')
    entry['job'].pop('photo_label')
    photos.apply_entry(tmp_path,data,[entry])
    records=R.read(tmp_path/'read/photo-evidence.json')
    assert [r['kind']for r in records]==['photo','main_entry']
    assert 'door'in data['facades']['S'][0]
