"""离线查看器直接由三份 sim-bim/1 和可选贴图构建。沿用产品模板。"""
import overlay
from pathlib import Path
from collections import defaultdict
import json,re,sys,hashlib
import shapely as sh
import prepare,declare
from topology import Plane,parts
from scripts.tool_scripts import render_geometry_viewer as ui
from src.agent.roles import ROOM_TYPES

ROOM_EN={
    'office.general':'Office','office.service_hall':'Service hall','office.duty':'Duty or control room',
    'meeting.general':'Meeting room','meeting.hall':'Multipurpose or lecture hall',
    'education.general':'Classroom','education.computer':'Computer classroom','education.preschool':'Preschool activity room',
    'retail.general':'Shop','retail.supermarket':'Supermarket or fresh market','retail.mall':'Mall concourse',
    'dining.general':'Dining room','kitchen.general':'Kitchen','hotel.general':'Guest room',
    'residential.general':'Dwelling or other room','residential.living':'Living or dining room',
    'residential.bedroom':'Bedroom','residential.kitchen':'Residential kitchen','residential.bathroom':'Residential bathroom',
    'dormitory.general':'Dormitory room','healthcare.general':'Consultation or treatment room','healthcare.ward':'Ward',
    'healthcare.operating':'Operating theatre','healthcare.imaging':'Imaging room','healthcare.elder':'Elder care room',
    'culture.general':'Recreation room','culture.audience':'Audience seating','culture.stage':'Stage',
    'culture.exhibition':'Exhibition hall','culture.library':'Reading room or stacks',
    'sports.general':'Gym or court','sports.pool':'Pool or spa','sports.rink':'Ice rink',
    'worship.general':'Worship space','transport.general':'Station or waiting hall','transport.platform':'Platform',
    'industrial.general':'Workshop','industrial.clean':'Cleanroom','industrial.laundry':'Laundry',
    'laboratory.general':'Laboratory','storage.general':'Storage room','storage.cold':'Cold storage',
    'parking.general':'Car park','parking.loading':'Loading bay','circulation.general':'Corridor',
    'circulation.lobby':'Entrance lobby','circulation.lift_lobby':'Lift lobby','circulation.vestibule':'Vestibule',
    'circulation.refuge':'Refuge area','circulation.atrium':'Atrium','circulation.open_deck':'Open deck or sky garden',
    'stair.general':'Stairwell','shaft.general':'Service or ventilation shaft','shaft.lift':'Lift shaft',
    'plant.general':'Plant room','plant.electrical':'Electrical or telecom room','it.general':'Data centre',
    'service.general':'Break room or pantry','service.toilet':'Toilet or shower room','service.changing':'Changing room',
    'service.utility':'Janitor or refuse room','void.general':'Inaccessible void','unknown.general':'Unknown'
}

def labels(t):return dict(zh=t,en=t)
def geometry(p,label):
    vs=p['outer']
    return dict(verts=vs,holes=p.get('holes',[]),public_name=label,draft_public_name=label,parent_name=label,
                edge_ranks=ui._edge_ranks(ui._ring_edges([vs,*p.get('holes',[])])))

def render(out,texture=None,models=None):
    B,M,E=models or [json.loads((out/(k+'.json')).read_bytes()) for k in ('building','materials','evidence')]
    if len({x['package'] for x in (B,M,E)})!=1:raise ValueError('查看器包号不符')
    records={(i,r['field']):r for r in E['records'] for i in r['targets']}
    entries={e['id']:e for e in M['entries']}
    fields=dict(boundaries={},openings={})
    spatial=dict(spaces={},boundaries={},openings={})
    def grade(i):
        r=records[i,'geometry']
        text={'inferred':'推断','observed':'观察','user':'用户设定','derived':'推导'}[r['basis']]
        for x in r.get('refs',[]):text+=' · '+x['input']+' '+str(x.get('page',''))+' '+x.get('where','')
        return dict(grade=r['confidence'],reason=labels(text+' '+r.get('note','')))
    def properties(mapping,i):
        values=[entries[v] for v in mapping.values()]
        notes=[' · '.join([x.get('description',x['category']),*x.get('stated',[])]) for x in values]
        evidence=[records[i,k] for k in mapping if (i,k) in records]
        tag=' / '.join(str(x['confidence'])+' '+x['basis'] for x in evidence)
        return dict(material=dict(labels(' / '.join(notes)),source=tag),applicable=bool(values),
                    thicknesses=[dict(value_mm=x['thickness']*1000,source=records[x['id'],'thickness']['basis']) for x in values if 'thickness' in x])
    zones={s['id']:s for s in B['spaces']}
    heights={l['id']:l['z'] for l in B['levels']}
    floors=[dict(id=f['id'],name=f['label'],height=f['height'],z_floor=heights[f['level']]) for f in B['floors']]
    index={f['id']:i for i,f in enumerate(floors)}
    memberships={i:[index[f] for f in s['floors']] for i,s in zones.items()}
    metrics=dict(spaces={},floors={})
    for i,s in zones.items():
        spatial['spaces'][i]=grade(i)
        v=sum(sh.Polygon(a['outline']['outer'],a['outline'].get('holes',[])).area*a['height'] for a in s['sections'])
        metrics['spaces'][i]=dict(volume_m3=v)
    for f in B['floors']:
        v=sum(sh.Polygon(a['outer'],a.get('holes',[])).area for a in f['outline'])*f['height']
        metrics['floors'][f['id']]=dict(volume_m3=v,space_count=sum(f['id'] in s['floors'] for s in zones.values()))
    names=dict(spaces={i:s['name'] for i,s in zones.items()},floors=floors)
    source=dict(floors=floors,spaces=[dict(id=i,floor_id=s['floors'][0]) for i,s in zones.items()],
                boundaries=[],openings=[dict(id=o['id']) for o in B['openings']],connections=[],derived={})
    old=ui.room_type_labels(ROOM_TYPES)
    types={'unknown':old['unknown']}
    for k,v in declare.TYPES.items():
        color=old.get(declare.role_name(k.split('.')[0]+'.general'),old['unknown'])['color']
        types[k]=dict(label_zh=v['zh'],label_en=ROOM_EN[k],color=color)
    names['spaces_en']={i:s['name'].replace(declare.TYPES[s['function']]['zh'],ROOM_EN[s['function']]) for i,s in zones.items()}
    azimuth=records['site','y_axis_azimuth']
    unknown=azimuth.get('note')=='按模型轴向暂定'
    geo=dict(locale='en',north_axis_deg=None if unknown else B['site']['y_axis_azimuth'],locked='georef' in B['site'],
             messages=ui.viewer_messages(ui._HTML,ui._PANEL_HTML,ui._APP_JS),zones=list(zones),
             surfaces=[],windows=[],openings=[],enclosure_regions=[],visible_wall_parts={},
             roles={i:s['function'] for i,s in zones.items()},room_types=types,source_model=source,
             inspection=dict(spatial=spatial,properties=fields),floor_memberships=memberships,
             public_names=names,metrics=metrics,draft_model_id=hashlib.sha256((B['model']+'/'+B['revision']).encode()).hexdigest(),
             package=B['package'])
    if texture:geo['textured_mesh']=texture
    hosts={r['id']:(f,r) for f in B['faces'] for r in f['regions']}
    cuts=defaultdict(list)
    material_patches=defaultdict(list)
    for patch in M['patches']:material_patches[patch['region']].append(patch)
    for o in B['openings']:
        i=o['id']
        for rid in o['regions']:cuts[rid].append(o['polygon'])
        rid=o['regions'][0]
        f,r=hosts[rid]
        group='windows' if o['kind']=='window' else 'openings'
        geo[group].append(dict(geometry(o['polygon'],i),name=i,parent=rid,kind=o['kind'],source_opening_id=i,
                               schematic=bool(r.get('open')),state='closed' if o['kind'] in ('door','louver') else 'open'))
        if o['kind'] in ('door','void') and not r.get('open'):source['connections'].append(i)
        spatial['openings'][i]=grade(i)
        fields['openings'][i]=properties({'material':M['openings'][i]} if i in M['openings'] else {},i)
    def surface(i,sid,kind,p,boundary,attrs,peer=None,opened=False):
        label=i
        typ='Roof' if kind=='ceiling' and boundary=='outdoor' else kind.title()
        base_geometry=geometry(p,label)
        data=dict(base_geometry,name=i,zone=sid,type=typ,obc={'space':'Surface','outdoor':'Outdoors'}.get(boundary,'Ground'),obc_obj=peer)
        geo['surfaces'].append(data)
        source['boundaries'].append(dict(id=i,space_id=sid,kind='virtual' if opened else 'physical'))
        spatial['boundaries'][i]=grade(i if (i,'geometry') in records else sid)
        fields['boundaries'][i]=properties(attrs,i)
        pieces=geo['visible_wall_parts'][i]=[]
        if opened:
            geo['enclosure_regions'].append(dict(data,boundary_id=i,space_id=sid,condition='open'))
            if not peer or i<peer:source['connections'].append(i)
            return
        polygons=[p]
        if cuts[i]:
            pl=Plane(kind,p['outer'],p.get('holes',[]))
            polygons=[pl.lift(q) for q in parts(overlay.difference(pl.base,overlay.union_all([pl.project(x) for x in cuts[i]])))]
        for item in polygons:
            visible=[(item,None)]
            if material_patches[i]:
                pl=Plane(kind,p['outer'],p.get('holes',[]))
                areas=[(pl.project(item),None)]
                for patch in sorted(material_patches[i],key=lambda x:x['slot']=='exterior'):
                    mask=pl.project(patch['polygon']);next_areas=[]
                    for q,prior in areas:
                        next_areas.extend((r,prior) for r in parts(overlay.difference(q,mask)))
                        next_areas.extend((r,patch) for r in parts(overlay.intersection(q,mask)))
                    areas=next_areas
                visible=[(pl.lift(q),patch) for q,patch in areas]
            for item,patch in visible:
                part=dict(base_geometry if item is p else geometry(item,label),duplicate_at_rest=bool(peer and i>peer),occluded_by=[hosts[peer][0]['space']] if peer else [])
                if patch:
                    part['material_patch']=patch['id']
                    entry=entries[patch['entry']]
                    if entry['category']=='glass_opaque':
                        part['material_color']={'dark':0x303A46,'medium':0x687683,'light':0xBBC4CD}[entry.get('tone','dark')]
                pieces.append(part)
    for i,(f,r) in hosts.items():
        surface(i,f['space'],f['kind'],r.get('polygon',f['polygon']),r['boundary'],M['regions'].get(i,{}),r.get('adjacent'),r.get('open'))
    for h in B['shades']:
        sid=next((i for i,s in zones.items() if h['on'] in s['floors']),next(iter(zones)))
        surface(h['id'],sid,'wall',h['polygon'],'outdoor',{'material':M['shades'][h['id']]})
    app=ui.app_js()
    app=app.replace("GEO.public_names.spaces[sourceIdOfZone(zone)]",
                    "(locale==='en'?GEO.public_names.spaces_en:GEO.public_names.spaces)[sourceIdOfZone(zone)]")
    app=app.replace("new URLSearchParams(location.search).get('parcel')==='1'","GEO.locked")
    app=app.replace("const WIN_POP = 0.03","const WIN_POP = 0")
    app=app.replace("kind:'surface', dup,", "kind:'surface', dup, materialColor:part.material_color,")
    app=app.replace("m.userData.baseColor=c; });", "if((mode==='zone'||mode==='surface') && m.userData.materialColor!==undefined)c=m.userData.materialColor; m.userData.baseColor=c; });")
    app=app.replace("o.kind==='door'?0xa5672a:0x16877b","o.kind==='door'?0xa5672a:o.kind==='louver'?0x785e96:0x16877b")
    app=app.replace("return openingByName.get(key)?.kind==='door'","return openingByName.get(key)?.kind==='louver' ? '百叶' : openingByName.get(key)?.kind==='door'")
    app=app.replace("new THREE.LineBasicMaterial({color}));\n    em.userData","o.schematic?new THREE.LineDashedMaterial({color,dashSize:.2,gapSize:.12}):new THREE.LineBasicMaterial({color})); if(o.schematic)em.computeLineDistances();\n    em.userData")
    app=re.sub(r'const verticalCore = z => .*?;', 'const verticalCore = z => (zoneFloors[z]||[]).length>1;',app)
    app=app.replace('!verticalCore(u.zone) &&',"""(!verticalCore(u.zone)||!['Floor','Ceiling','Roof'].includes(u.type)) &&""")
    app=app.replace('fs.onchange=()=>{',"""let fullOpacity=null;
  fs.onchange=()=>{const o=$('opacity');if(+fs.value>=0){if(fullOpacity===null)fullOpacity=o.value;o.value='.6';}
  else if(fullOpacity!==null){o.value=fullOpacity;fullOpacity=null;} applyOpacity();showRangeValue(o);""")
    values=dict(LOCALE='en',STYLE=ui._STYLE,THREE_JS=(ui._VENDOR/'three.min.js').read_text(encoding='utf8'),
                ORBIT_JS=(ui._VENDOR/'OrbitControls.js').read_text(encoding='utf8'),GEO_JSON=ui._js_embed(geo),APP_JS=app)
    template=ui.viewer_markup(ui._HTML.replace('__PANEL__',ui._PANEL_HTML),geo['messages'])
    html=re.sub(r'__([A-Z_]+)__',lambda m:values[m[1]],template)
    (out/'Sim-BIM.html').write_text(html,encoding='utf8')

if __name__=='__main__':render(Path(sys.argv[1]))
