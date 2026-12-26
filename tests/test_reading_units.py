"""Synthetic printed labels and visual edits; no archived building data."""
from copy import deepcopy
import importlib
import json

import pytest
from PIL import Image

from tests.test_reading_next import reader_engine, prepared


@pytest.fixture
def units(reader_engine):return importlib.import_module('reading_units')


@pytest.mark.parametrize('text,wanted',[
    ('1–24',[str(v) for v in range(1,25)]),
    ('1、2、3、6-7、8',['1','2','3','6-7','8']),
    ('A、B、C',['A','B','C']),
    ('1、2、5、8',['1','2','5','8']),
    ('801–824',[str(v) for v in range(801,825)]),
    ('UNIT 1,2,3；车位 P1 P2；電話 12345678；面积 250平方米；街号 12 ROAD',['1','2','3']),
    ('1、2、3；P1、P2；L1、L2',['1','2','3']),
    ('3956 sq.ft；3m NBA；每方呎負重150磅',[]),
    ('GODOWN NO.1；GODOWN NO.2；GODOWN NO.3',['1','2','3']),
    ('WORKSHOP 1 TO 6',['1-6']),
    ('B1、B2、B18；BL1、BL2、BL49',[]),
    ('合并单元 6–7',['6-7']),
    ('单元 1、2、3、5、6、7、8、9、10、11、12、15、16、17、18、19、20',
     ['1','2','3','5','6','7','8','9','10','11','12','15','16','17','18','19','20']),
])
def test_labels(units,text,wanted):assert units.labels(text)==wanted


def source():
    return dict(levels=[dict(id='F8',h=3,z=24,plan='p')],plans={'p':dict(image='page1',up='N',rooms={'余':['office.general','rest']})})


def published(boxes,roles=None):
    return dict(levels=[dict(id='L8',z=30)],floors=[dict(id='floor8',label='F8',level='L8',height=3)],
                spaces=[dict(id='s'+str(n),name='room'+str(n),function=(roles or ['office.general']*len(boxes))[n],
                             sections=[dict(z=30,height=3,outline=dict(outer=[[x,y],[X,y],[X,Y],[x,Y]]))])
                        for n,(x,y,X,Y) in enumerate(boxes)])


def pack():
    return dict(drawings=[dict(id='page1',image='img',file='page1.webp',bbox_px=[0,0,100,80],
                               candidates=[dict(rotation=0,affine=[[.1,0,0],[0,-.1,8]])])])


def facts(text='1、2、3',floor='F8'):
    return dict(facts={'img':dict(scope_ids=floor,facts=[dict(kind='unit',text=text)])})


def test_by_floor_labels_after_height_regularisation(units):
    data=source();out=published([[0,0,3,8],[3,0,6,8],[6,0,10,8]])
    before=deepcopy(data)
    row=units.audit(data,out,pack(),facts())[0]
    assert row['actual']==3 and not row['ask']
    assert data==before
    # The declaration's old midpoint is below all published sections.
    assert data['levels'][0]['z']+1.5<30


@pytest.mark.parametrize('boxes,expected',[
    ([[0,0,6,8],[6,0,10,8]],1),
    ([[0,0,2,8],[2,0,4,8],[4,0,7,8],[7,0,10,8]],-1),
])
def test_merged_two_or_extra_room_selects_question_only(units,boxes,expected):
    data=source();before=deepcopy(data)
    row=units.audit(data,published(boxes),pack(),facts())[0]
    assert row['ask'] and row['delta']==expected and data==before


def test_missing_labels_never_create_implicit_merge(units):
    boxes=[[i,0,i+1,8] for i in range(6)]
    row=units.audit(source(),published(boxes),pack(),facts('1、2、5'))[0]
    assert row['actual']==6 and row['delta']==-3
    assert 'changes' not in row


def test_services_and_clipping_remnants_excluded(units):
    boxes=[[0,0,3,4],[3,0,6,4],[6,0,9,4],[0,4,2,6],[2,4,4,6],[4,4,6,6],[6,4,8,6],[0,6,.1,6.2]]
    roles=['office.general']*3+['stair.general','circulation.general','service.toilet','plant.electrical','office.general']
    row=units.audit(source(),published(boxes,roles),pack(),facts())[0]
    assert row['actual']==3 and not row['ask']


def test_caption_missing_range_binding_is_code_only(units):
    data=source();data['levels']=[dict(id='F8',h=3,plan='unpictured'),dict(id='F9',h=3,plan='p')]
    data['plans']['unpictured']=dict(core='p',rooms={'余':['office.general','rest']})
    old=deepcopy(data['plans'])
    assert units.bind_captions(data,pack(),facts(floor='F8-F9'))
    assert [r['plan'] for r in data['levels']]==['p','p'] and data['plans']==old
    assert not units.bind_captions(data,pack(),facts(floor='F8-F9'))


def room(index,box,role='office.general'):
    from shapely.geometry import box as rectangle, mapping
    return dict(index=index,name=index,role=role,outline=mapping(rectangle(*box)))


def job():
    return dict(kind='unit_count',target='F8',id='unit8',drawing='page1',plan_key='p',
                unit_rooms=[room('U1',[0,0,6,8]),room('U2',[6,0,10,8])],unit_labels=['1','2','3'])


def split_answer():
    return dict(status='清楚',observed=[dict(label='1',point=[1,2],kind='unit'),dict(label='2',point=[4,2],kind='unit'),dict(label='3',point=[8,2],kind='unit')],
                changes=[dict(sources=['U1'],non_units=[],units=[dict(label='1',polygon=[[0,0],[3,0],[3,8],[0,8]]),
                                                  dict(label='2',polygon=[[3,0],[6,0],[6,8],[3,8]])])],reason='原图两个号之间有竖墙')


def test_split_and_names_apply_to_only_one_floor(units,tmp_path):
    data=source();data['levels'].append(dict(id='F9',h=3,plan='p'));old=deepcopy(data['plans']['p'])
    row=dict(job=job(),value=split_answer(),answer='answers/hand.json')
    units.validate(row,pack());units.apply(tmp_path,data,[row])
    assert data['plans']['p']==old and data['levels'][1]['plan']=='p'
    rooms=data['plans']['unit_F8']['rooms']
    assert set(rooms)=={'单元 1','单元 2','单元 3'}
    assert json.loads((tmp_path/'read/unit-evidence.json').read_text('utf8'))[0]['applied']


def test_same_number_merges_only_located_sources(units,tmp_path):
    j=job();j['unit_rooms']=[room('U1',[0,0,3,8]),room('U2',[3,0,6,8])]
    value=dict(status='清楚',observed=[dict(label='1',point=[1,2],kind='unit')],changes=[dict(sources=['U1','U2'],non_units=[],units=[dict(label='1',polygon=[[0,0],[6,0],[6,8],[0,8]])])],reason='图上同一个号内是内部隔间')
    row=dict(job=j,value=value,answer='hand.json');units.validate(row,pack())
    data=source();units.apply(tmp_path,data,[row]);assert len(data['plans'][data['levels'][0]['plan']]['rooms'])==1


def test_unclear_is_exact_noop(units,tmp_path):
    data=source();before=deepcopy(data)
    row=dict(job=job(),answer='hand.json',value=dict(status='看不清',observed=[],changes=[],reason='看不清2号的分界'))
    units.validate(row,pack());units.apply(tmp_path,data,[row]);assert data==before


@pytest.mark.parametrize('bad',['wrong_type','missing_field','outside','overlap','core','no_location'])
def test_unusable_answer_counts_as_unclear(units,bad):
    value=split_answer();j=job()
    if bad=='wrong_type':value=[]
    elif bad=='missing_field':value.pop('reason')
    elif bad=='outside':value['observed'][0]['point']=[800,900]
    elif bad=='overlap':value['changes'][0]['units'][0]['polygon']=[[0,0],[6,0],[6,8],[0,8]]
    elif bad=='core':value['changes'][0]['sources']=['C1'];j['unit_rooms'].append(room('C1',[0,0,6,8],'stair.general'))
    elif bad=='no_location':value['observed']=[]
    row=dict(job=j,value=value)
    units.validate(row,pack())
    assert row['value']['status']=='看不清' and not row['value']['changes']


def test_small_mismatch_and_podium_do_not_block(units,tmp_path,monkeypatch):
    row=units.audit(source(),published([[0,0,6,8]]),pack(),facts())[0]
    monkeypatch.setattr(units,'current',lambda ws:[row])
    reply=units.finish_review(tmp_path,dict(passed=True,errors=[],review=[]))
    assert reply['passed'] and '1、2、3' in reply['review'][0]
    row['delta']=3;row['labels'].append('4')
    reply=units.finish_review(tmp_path,dict(passed=True,errors=[],review=[]))
    assert not reply['passed']
    row['podium']=True
    assert units.finish_review(tmp_path,dict(passed=True,errors=[],review=[]))['passed']


def test_one_question_two_immutable_images_and_once(units,tmp_path):
    prepared(tmp_path)
    R=importlib.import_module('readers');T=importlib.import_module('twobeat')
    data=source();R.write(tmp_path/'building.json',data);R.write(tmp_path/'out/building.json',published([[0,0,6,8],[6,0,10,8]]))
    pk=pack();pk['drawings'][0]['image']='img';R.write(tmp_path/'pack/pack.json',pk)
    R.write(tmp_path/'read/resolved.json',facts());state=dict(profile=T.configuration(tmp_path));R.write(tmp_path/'read/state.json',state)
    jobs=units.questions(tmp_path,state,1)
    assert len(jobs)==1 and len(jobs[0]['images'])==2
    with Image.open(tmp_path/jobs[0]['images'][0]) as a, Image.open(tmp_path/jobs[0]['images'][1]) as b:
        assert a.size==b.size and a.tobytes()!=b.tobytes()
    R.write(tmp_path/'read/repair1.json',dict(jobs=jobs))
    assert not units.pending(tmp_path) and units.questions(tmp_path,state,2)==[]


def test_plan_label_with_location_preserved_only_when_given(units):
    M=importlib.import_module('merge')
    value=dict(plan=dict(rooms={'房':['office.general',0,0,3,8],'另一房':dict(role='office.general',box=[3,0,6,8],unit_label='801')}))
    result=M.plan_answer(value,pack()['drawings'][0])
    assert '房' in result['plan']['rooms'] and '单元 801' in result['plan']['rooms']


def test_explicit_non_unit_reread_keeps_omitted_numbers(units,tmp_path):
    R=importlib.import_module('readers')
    R.write(tmp_path/'building.json',source());R.write(tmp_path/'out/building.json',published([[0,0,6,8]]))
    R.write(tmp_path/'pack/pack.json',pack());R.write(tmp_path/'read/resolved.json',facts())
    value=dict(status='清楚',observed=[dict(label='1',point=[1,2],kind='platform')],changes=[],reason='1号明确在露天屋面产权分区内')
    R.write(tmp_path/'read/unit-evidence.json',[dict(level='F8',value=value)])
    row=units.current(tmp_path)[0]
    assert row['labels']==['2','3']  # Omission did not erase 2 or 3.


def test_caption_chinese_range_and_user_binding_priority(units):
    assert units.scope(units.caption_scope('三至十八楼共用本平面'))==['F'+str(n) for n in range(3,19)]
    data=source();pk=pack();data['plans']['other']=dict(image='other',rooms={});data['levels'][0]['plan']='other'
    resolved=facts();resolved['user_bindings']={'page1':'F8'}
    assert units.bind_captions(data,pk,resolved) and data['levels'][0]['plan']=='p'


def test_combined_reread_replaces_covered_misread_groups(units):
    assert units.combined_labels(['1-5','6','7','1-6','8','9-11'])==['7','1-6','8','9-11']


def test_names_reach_published_package_only_with_explicit_labels(units):
    assert units.published_name('F8:单元 801','F8 办公室 1')=='F8 办公室 1（单元 801）'
    assert units.published_name('F8:房801','F8 办公室 1')=='F8 办公室 1'
    assert units.published_name('F8:单元 801_2','F8 办公室 2')=='F8 办公室 2（单元 801）'


def test_finite_polygon_and_unknown_remainder_preserve_count(units,tmp_path):
    row=dict(job=job(),value=split_answer(),answer='hand.json')
    row['value']['changes'][0]['units'][0]['polygon'][0][0]=float('nan')
    units.validate(row,pack());assert row['value']['status']=='看不清'


def test_next_does_not_add_a_round_for_unit_counts(units,reader_engine,tmp_path,monkeypatch):
    prepared(tmp_path)
    R=importlib.import_module('readers');Q=importlib.import_module('reading_repairs')
    R.write(tmp_path/'building.json',source());R.write(tmp_path/'out/building.json',published([[0,0,6,8],[6,0,10,8]]))
    R.write(tmp_path/'pack/pack.json',pack());R.write(tmp_path/'read/resolved.json',facts())
    R.write(tmp_path/'audit/result.json',dict(ok=True,published=True,errors=[],review=[]))
    for name in ('beat1','beat2'):R.write(tmp_path/f'read/{name}.json',dict(jobs=[]))
    state=dict(stage='repair',repair_round=0,profile=reader_engine.configuration(tmp_path))
    state['profile']['repair']['rounds']=0
    monkeypatch.setattr(Q,'repair_requests',lambda *a:pytest.fail('No extra repair round permitted'))
    reply=reader_engine.advance(tmp_path,state,importlib.import_module('reading_landing').Timing(tmp_path))
    assert reply['done'] and any('单元号待核对' in v for v in reply['review'])


def test_conflict_exception_needs_two_real_sources(units):
    j=job();row=dict(job=j,value=dict(status='资料冲突',observed=[],changes=[],reason='图甲与图乙矛盾，图乙依据更足'))
    with pytest.raises(ValueError):units.normalize(row,pack())
    j['unit_sources']=[dict(source='图甲',labels=['1','2','3']),dict(source='图乙',labels=['1','2'])]
    units.validate(row,pack())
    row['value']['reason']='只说另一份更好'
    with pytest.raises(ValueError):units.normalize(row,pack())


def test_shared_template_same_edits_stays_shared(units,tmp_path):
    data=source();data['levels'].append(dict(id='F9',h=3,plan='p'));rows=[]
    for level in ('F8','F9'):
        j=dict(job(),target=level,id='unit'+level)
        rows.append(dict(job=j,value=split_answer(),answer=level+'.json'))
    units.apply(tmp_path,data,rows)
    assert {l['plan'] for l in data['levels']}=={'p'}
    assert '单元 1' in data['plans']['p']['rooms']


def test_materialised_seams_do_not_move_cores_or_unrelated_rooms(units):
    import shapely as sh
    many=sh.MultiPolygon([sh.box(0,0,2,2),sh.box(3,0,4,2)])
    core={'lift':('shaft.lift',sh.box(0,3,1,4))}
    plans={'unit_F8':dict(why='单元核数：已落地',rooms={'单元 1':('office.general',many)},core=deepcopy(core)),
           'other':dict(rooms={'old':('office.general',many)},core=deepcopy(core))}
    units.prepare_rooms(plans)
    assert len(plans['unit_F8']['rooms'])==2 and plans['other']['rooms']['old'][1].equals(many)
    assert plans['unit_F8']['core']==core
    assert units.fixed_rooms('other',plans['other'])==set()
    assert set(units.coupling_plans(plans))=={'other'}


def test_indirect_reference_is_an_unasked_floor_too(units,tmp_path):
    data=source();data['levels'].append(dict(id='F9',h=3,plan='neighbor'));data['plans']['neighbor']={'$ref':'p'}
    old=deepcopy(data['plans']['p']);row=dict(job=job(),value=split_answer(),answer='hand.json')
    units.apply(tmp_path,data,[row])
    assert data['plans']['p']==old and data['plans']['neighbor']=={'$ref':'p'}
    assert data['levels'][0]['plan']=='unit_F8' and data['plans']['unit_F8']['core']=='p'


def test_unscoped_number_list_does_not_spread_via_borrowed_plans(units):
    claim=facts();claim['facts']['img'].pop('scope_ids')
    assert units.audit(source(),published([[0,0,6,8]]),pack(),claim)==[]
    claim['user_bindings']={'page1':'F8'}
    assert units.audit(source(),published([[0,0,6,8]]),pack(),claim)[0]['delta']==2
    claim.pop('user_bindings');claim['facts']['img']['scope']='八至九楼共用本平面'
    assert units.audit(source(),published([[0,0,6,8]]),pack(),claim)[0]['delta']==2


def test_unit_only_unclear_does_not_normalise_other_templates(units,tmp_path):
    R=importlib.import_module('readers');P=importlib.import_module('reading_repairs')
    data=source();data['plans']['unused']={'rooms':{}}
    raw=json.dumps(data,ensure_ascii=False,separators=(',',':'))
    (tmp_path/'building.json').write_text(raw,encoding='utf8');R.write(tmp_path/'pack/pack.json',pack());R.write(tmp_path/'read/repair1.json',dict(jobs=[]))
    row=dict(job=job(),value=dict(status='看不清',observed=[],changes=[],reason='墙线被水印挡住'),answer='hand.json')
    P.apply_repairs(tmp_path,1,rows=[row])
    assert (tmp_path/'building.json').read_text('utf8')==raw


def test_scoped_copies_keep_original_alignment_support(units):
    from types import SimpleNamespace
    levels=[dict(template='base'),dict(template='unit_F9'),dict(template='unit_F10')]
    plans={'base':{},'unit_F9':dict(raw=dict(why='单元核数：修复',core='base')),
           'unit_F10':dict(raw=dict(why='单元核数：修复',core='base'))}
    building=SimpleNamespace(plans=plans,levels=levels,stats={},review=[])
    view=units.alignment_view(building)
    assert [l['template'] for l in view.levels]==['base','base','base']
    assert levels[1]['template']=='unit_F9' and view.plans is plans
    assert units.support_counts(building)=={'base':3}


def test_closing_changes_are_counted_again_without_blocking(units,tmp_path,monkeypatch):
    (tmp_path/'read').mkdir()
    R=importlib.import_module('readers');row=units.audit(source(),published([[0,0,6,8]]),pack(),facts())[0]
    row['delta']=3;row['labels'].append('4');found=[row]
    monkeypatch.setattr(units,'current',lambda ws:found)
    audit=dict(published=True,errors=[],review=['其他'])
    units.recount(tmp_path,audit);assert 'unit_mismatch' not in audit
    R.write(tmp_path/'read/closeout.json',{})
    units.recount(tmp_path,audit)
    assert len(audit['unit_mismatch'])==1 and not audit['errors'] and len(audit['review'])==2
    assert R.read(tmp_path/'uncertainties.json')
    found[0]=dict(row,delta=0)
    audit=dict(published=True,errors=[],review=[]);units.recount(tmp_path,audit)
    assert audit['unit_mismatch']==[] and not R.read(tmp_path/'uncertainties.json')
