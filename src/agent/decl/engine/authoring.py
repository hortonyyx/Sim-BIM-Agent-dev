"""主笔的短写法；只展开到 sim-bim/1 已有字段。"""
import re, math
from collections import defaultdict
import shapely as sh
from topology import poly, parts
from declare import selected_levels, num
from syntax import InputError


def user_crs(said):
    codes=set()
    for q in said:
        text=q.get('text','') if isinstance(q,dict) else str(q)
        codes.update('EPSG:'+s for s in re.findall(r'\bEPSG\s*[:：]?\s*(\d+)\b',text,re.I))
        if re.search(r'香港\s*1980\s*(?:方格网|方格網|格网|格網|网格|網格)|\bHK\s*1980\b|Hong Kong\s*1980\s*Grid',text,re.I):codes.add('EPSG:2326')
    return next(iter(codes)) if len(codes)==1 else None


def part_hint(b):
    if len({l['part'] for l in b.levels})!=1:return
    rows=sorted(b.levels,key=lambda l:l['z'])
    areas=[l['layout']['plan']['out'].area for l in rows]
    for i in range(2,len(rows)-1):
        a,c=areas[i-1:i+1]
        if abs(a-c)<=.25*max(a,c):continue
        if not (all(abs(v-a)<=.1*a for v in areas[i-2:i]) and all(abs(v-c)<=.1*c for v in areas[i:i+2])):continue
        if any(re.search(r'RF|屋顶|屋頂|机房|機房|roof|plant|equipment',r['id']+' '+r['template'],re.I) for r in rows[i:i+2]):continue
        roles=[cell['role'].split('.')[0] for r in rows[i:i+2] for cell in r['layout'].get('cells',{}).values()]
        if roles and all(role in ('plant','stair','shaft') for role in roles):continue
        b.review.append(f"分部待核：{rows[i-1]['id']} 外轮廓 {a:.1f}㎡，{rows[i]['id']} {c:.1f}㎡，上下各连续至少两层；请核是否裙楼、塔楼，并逐层写 part")


def north_override(actual,user,verified):
    """核实过的坐标系优先；抄数不构成新的北向证据。"""
    if actual is not None and verified:
        return None,user is not None and abs((user-actual+180)%360-180)>.5
    return user,False


def input_what(explicit,filename,kind,said,plan=False):
    if explicit:return explicit
    for q in said:
        for sentence in re.split(r'[。！？\n]',q['text']):
            if filename.casefold() in sentence.casefold():return sentence.strip()
    return '平面图' if plan else '三维模型' if kind in ('glb','obj') else '图片' if kind in ('png','jpg','jpeg','webp','tiff','bmp') else '文字资料'


def material(raw):
    raw={'say':raw} if isinstance(raw,str) else raw
    if not isinstance(raw,dict) or not isinstance(raw.get('say'),str):raise InputError('材料写一句话或 say 规则')
    say=raw['say']; text=say.lower()
    category=raw.get('as')
    if category is None:
        category='unknown'
        for cat,pattern in [
            ('glass_opaque',r'不透明|不透光|背漆|层间带|層間帶|opaque|spandrel'),
            ('translucent',r'磨砂|玻璃砖|玻璃磚|阳光板|陽光板|translucent|frosted'),
            ('glass_reflective',r'反光|反射|镀膜|鍍膜|镜面|鏡面|reflective'),
            ('glass_tinted',r'有色|染色|(?:蓝|藍|绿|綠|茶|棕|灰|褐|金|银|銀|红|紅|黑|深色).*玻璃|tinted'),
            ('glass_clear',r'透明|玻璃|clear glass'),
            ('sandwich',r'夹芯|夾芯|sandwich'),('light_partition',r'石膏|轻钢|輕鋼|gypsum'),
            ('masonry',r'砌块|砌塊|砖墙|磚牆|masonry'),('concrete',r'混凝土|concrete'),
            ('metal',r'铝|鋁|钢|鋼|金属|金屬|卷闸|卷閘|metal|alumin'),
            ('timber',r'木|timber|wood'),('planting',r'种植|種植|绿化|綠化|planting'),
            ('finish',r'石材|瓷砖|瓷磚|涂料|塗料|抹灰|铺装|鋪裝|防水|stone|paint|tile'),
            ('other',r'其他|其它|other')]:
            if re.search(pattern,text):category=cat;break
    import ledger
    if category not in ledger.CATEGORIES:raise InputError('材料 as 请用格式里的材料类别')
    out=dict(category=category,description=say)
    tone=raw.get('tone')
    if tone is None:
        tone='light' if re.search('浅|淺|白|light|white',text) else 'dark' if re.search('深|黑|棕红|棕紅|dark|black',text) else 'medium'
    if tone not in ('light','medium','dark'):raise InputError('tone 请写 light、medium 或 dark')
    if category!='unknown':out['tone']=tone
    return out


def clear_glass(b,l,r,z):
    """每层楼板处留不透明带；已量到的上沿优先，未量到才用常规值。"""
    height=l['height']
    if 'glass_z' in r and not r.get('auto'):return list(z)
    measured=r.get('_transoms',{}).get(l['id'],{})
    if measured.get('ok') and l['id'] in measured['levels']:return list(measured['glass_z'])
    if 'spandrel' in r:
        band=num(r['spandrel'])
        if band==0:band=min(.6,height/4)  # 兼容旧声明把整片玻璃写成 spandrel:0。
        if not 0<band<height:raise InputError('spandrel 应大于零、小于层高')
    else:band=.6
    z=list(z)
    # glass_z 是量得的玻璃上下沿；已留板带的不用再扣一次。
    if height-z[1]<.15:z[1]=min(z[1],height-band)
    return z


def repeat_rows(b):
    """同模板同层高的同一窗排只量一次；显式例外和真实变化另分组。"""
    from statistics import median
    levels={l['id']:l for l in b.levels}
    groups=defaultdict(list)
    fields=('from','to','width','pitch','window','glass_z','door','height')
    for rows in b.rows.values():
        for row in rows:
            if not row.get('auto') or row.get('exact') or row.get('edited'):continue
            if len(row['selected'])!=1:continue
            l=levels[next(iter(row['selected']))]
            # 同名底稿、同形状才会聚在一起；两厘米贴图抖动归同排。
            key=(id(l['layout']),round(l['height'],3),row['side'],row['key'],row['kind'],row.get('aperture'),row.get('purpose'))
            values=[]
            for field in fields:
                v=row.get(field)
                values.extend(v if isinstance(v,list) else [v] if isinstance(v,(int,float)) else [])
            choices=groups[key]
            found=next((g for g in choices if g[0][0].keys()=={k for k in fields if k in row}
                and len(g[0][1])==len(values) and max((abs(a-c) for a,c in zip(g[0][1],values)),default=0)<=.05),None)
            item=({k:row[k] for k in fields if k in row},values,row)
            if found is None:choices.append([item])
            else:found.append(item)
    changed=0
    for choices in groups.values():
        for group in choices:
            if len(group)<2:continue
            common={}
            for field,v in group[0][0].items():
                common[field]=[round(median(g[0][field][i] for g in group),3) for i in range(len(v))] if isinstance(v,list) else round(median(g[0][field] for g in group),3)
            for _,_,row in group:
                if any(row[k]!=v for k,v in common.items()):changed+=1
                row.update(common)
    if changed:b.stats['repeated_rows']=changed


def clean_fragments(b,l):
    """只清已知由大幕墙裁出的横条，不按高度猜真实窗的用途。"""
    import rescue
    for o in list(l['opens']):
        oid=l['owners'][o['space']]+':door:'+o['id']
        width=sh.LineString([o['p1'],o['p2']]).length
        intended_width=getattr(b,'opening_widths',{}).get(oid,width)
        if o['kind']=='door' and width<.6-1e-7:
            b.stats['small_doors']=b.stats.get('small_doors',0)+1
            l['opens'].remove(o)
            b.origins.pop(oid,None);b.aperture_details.pop(oid,None)
            continue
        if o['kind']=='window' and width<.3-1e-7 and width<intended_width/4:
            b.stats['small_windows']=b.stats.get('small_windows',0)+1
            l['opens'].remove(o)
            b.origins.pop(oid,None);b.aperture_details.pop(oid,None)
            continue
        origin=b.origins.get(oid)
        if not origin or origin[-1]!='curtain':continue
        intended=getattr(b,'glass_intents',{}).get((l['id'],origin[1],origin[2]),0)
        height=o['z'][1]-o['z'][0]
        if height<.6 and height<.35*intended:
            handled_strip(b,l,o,*o['z'])
            rescue.remove_opening(b,l,o,'大块幕墙裁切留下的薄条，按层间带收回')


def handled_strip(b,l,o,lo,hi):
    if hi-lo<.001:return
    side=o['source_refs'][0].split()[1][0]
    axis=int(side in 'EW')
    b.stats.setdefault('opaque_bands',[]).append(dict(side=side,
        x=sorted([o['p1'][axis],o['p2'][axis]]),z=[l['z']+lo,l['z']+hi],a=o['p1'],c=o['p2']))


def interior_windows(b,l,add,note):
    from facade import parts as lines,locked_geometry
    import paper
    layout=l['layout']; cells=layout['cells']
    for n,row in enumerate(layout['plan']['raw'].get('windows',[])):
        path=f"plans.{l['template']}.windows[{n}]"
        try:
            left,right,xy,width,z=row
            pt=sh.Point(xy)
            if layout['plan'].get('transform') is not None:pt=paper.geometry(layout['plan']['transform'],pt)
            pt=locked_geometry(layout['plan'],pt,(left,right))
            candidates=[(wall.distance(pt),a,c,wall) for a,u in cells.items() if left in (u['base'],u.get('local'))
                for c,v in cells.items() if right in (v['base'],v.get('local')) and a!=c
                for wall in lines(u['p'].intersection(v['p']))]
            if not candidates:raise InputError('两房没有共墙')
            _,a,c,wall=min(candidates,key=lambda v:v[0])
            if any(seg.distance(pt)<.01 for seg in layout.get('dashed',{}).get((a,c),[])+layout.get('dashed',{}).get((c,a),[])):
                raise InputError('室内窗需要实体墙，虚边界上只标示意门')
            width=num(width);lo,hi=map(num,z)
            if not 0<=lo<hi<=l['height'] or not 0<width<=wall.length:raise InputError('请核窗宽和层内上下沿')
            at=max(width/2,min(wall.length-width/2,wall.project(pt)))
            line=sh.LineString([wall.interpolate(at-width/2),wall.interpolate(at+width/2)])
            # 旧内核的窗限定外墙；室内窗通过已有附加洞口接口挂到两侧宿主。
            l.setdefault('_interior_windows',[]).append((a,line,lo,hi))
        except (ValueError,TypeError,KeyError) as exc:raise InputError(path+' '+str(exc)) from exc


def context(b,B,regions):
    floors={f['id']:l for f,l in zip(B['floors'],b.levels)}
    spaces={s['id']:s for s in B['spaces']}
    def levels(sid):return [floors[f] for f in spaces[sid]['floors']]
    def match(rule,rid):
        r,f,pl,q=regions[rid]
        ls=levels(f['space'])
        if 'part' in rule:ls=[l for l in ls if l['part']==rule['part']]
        if 'levels' in rule:
            selected=selected_levels(rule['levels'],b.levels+getattr(b,'roof_markers',[]),part=rule.get('part'))
            ls=[l for l in ls if l['id'] in selected or l.get('label') in selected]
        if not ls:return False
        if 'facade' in rule:
            if not pl.wall or 'facade' not in r:return False
            from check import wall_side
            actual=wall_side(pl.a[:2],pl.b[:2],b.plans[ls[0]['template']]['out'])
            if actual[0]!=rule['facade'].upper():return False
        return True
    return floors,spaces,levels,match


def short_links(b,B,ids,c):
    """用层号、房名定位；声明无需知道成品 ID。"""
    by_floor={}
    for l,f in zip(b.levels,B['floors']):by_floor[l['id']]=f
    def endpoint(raw):
        if not isinstance(raw,list) or len(raw) not in (2,3):raise InputError('扶梯端点写 [层号,房名]，重号加分部名')
        label,name,*part=raw
        ls=[l for l in b.levels if (l['id']==label or l.get('label')==label) and (not part or l['part']==part[0])]
        found=[]
        for l in ls:
            for key,cell in l['layout']['cells'].items():
                if name not in (key,cell['base'],cell.get('local')):continue
                old=l['owners'][key]+':'+key
                if old in ids:found.append(dict(floor=by_floor[l['id']]['id'],space=ids[old]))
        if len(found)!=1:raise InputError('层号、房名不能唯一定位 '+str(raw))
        return found[0]
    for raw in b.data.get('escalators',[]):
        ends=[endpoint(v) for v in raw]
        if len(ends)!=2 or ends[0]['floor']==ends[1]['floor']:raise InputError('扶梯应连接两层')
        B['escalators'].append(dict(id='K'+str(len(B['escalators'])+1),ends=ends))
    for raw in b.data.get('groups',[]):
        group=dict(raw);members=[endpoint(v)['space'] for v in group.pop('spaces')]
        B['groups'].append(dict(group,id='G'+str(len(B['groups'])+1),spaces=list(dict.fromkeys(members))))
    for l in b.levels:
        for o in l['opens']:
            if not o.get('_deferred'):continue
            old=l['owners'][o['space']]+':'+o['space']
            if old not in ids:raise InputError('虚边界找不到空间 '+l['id']+' '+old)
            a,v=o['p1'],o['p2'];lo,hi=o['z']
            c.setdefault('apertures',[]).append(dict(kind=o['kind'],space=ids[old],polygon={'outer':[
                [*a,l['z']+lo],[*v,l['z']+lo],[*v,l['z']+hi],[*a,l['z']+hi]]}))
        for name,line,lo,hi in l.get('_interior_windows',[]):
            old=l['owners'][name]+':'+name
            if old not in ids:raise InputError('室内窗找不到空间 '+name)
            a,v=list(line.coords)
            c.setdefault('apertures',[]).append(dict(kind='window',space=ids[old],polygon={'outer':[
                [*a,l['z']+lo],[*v,l['z']+lo],[*v,l['z']+hi],[*a,l['z']+hi]]}))
        for raw in b.plans[l['template']]['raw'].get('skylights',[]):
            name,box=raw
            end=endpoint([l['id'],name,l['part']])
            from facade import locked_geometry
            import paper
            from declare import poly as polygon
            q=polygon(box)
            plan=b.plans[l['template']]
            if plan.get('transform') is not None:q=paper.geometry(plan['transform'],q)
            q=locked_geometry(plan,q,(name,))
            if any(abs(other['z']-l['z']-l['height'])<.002 and any(
                    q.intersection(cell['p']).area>1e-6 for cell in other['layout']['cells'].values()) for other in b.levels):
                raise InputError('skylights 上方有楼层，请只写露天屋面上的窗')
            c.setdefault('apertures',[]).append(dict(kind='window',space=end['space'],polygon=poly(q,lambda x,y:[x,y,l['z']+l['height']])))


def roof_and_shades(b,B,regions):
    floors,spaces,levels,match=context(b,B,regions)
    for raw in b.data.get('roof_areas',[]):
        if raw.get('use') not in ('equipment','terrace','green','pool','parking','other'):
            raise InputError('roof_areas.use 请用格式中的屋面用途')
        used=False
        # 空屋面层标记的是露天屋面标高，而不是再造一层房间的顶板。
        markers=[]
        if 'levels' in raw:
            candidates=getattr(b,'roof_markers',[])
            selected=selected_levels(raw['levels'],b.levels+candidates,part=raw.get('part'))
            markers=[l for l in candidates if l['id'] in selected]
        for rid,(r,f,pl,q) in regions.items():
            if f['kind']!='ceiling' or r['boundary']!='outdoor':continue
            # 贯通空间的分部列表不能代表这块顶板的归属。
            z=max(pt[2] for pt in f['polygon']['outer'])
            cap=[l for l in levels(f['space']) if l['z']<z-.002 and l['z']+l['height']>=z-.002]
            if cap:cap=[max(cap,key=lambda l:l['z'])]
            marked=any(abs(l['z']-z)<.002 and l['part'] in {v['part'] for v in cap} for l in markers)
            scoped=[l for l in cap if 'part' not in raw or l['part']==raw['part']]
            if 'levels' in raw:
                selected=selected_levels(raw['levels'],b.levels+getattr(b,'roof_markers',[]),part=raw.get('part'))
                scoped=[l for l in scoped if l['id'] in selected or l.get('label') in selected]
            if not scoped and not marked:continue
            cut=q
            if 'box' in raw:
                from declare import poly as polygon
                cut=q.intersection(polygon(raw['box']))
            for p in parts(cut):
                row=dict(id='R'+str(len(B['roof_areas'])+1),regions=[rid],use=raw['use'])
                if not p.equals(q):row['polygon']=pl.lift(p)
                B['roof_areas'].append(row);used=True
        if not used:raise InputError('roof_areas 没有命中露天屋面 '+str(raw))
    import edges
    edges.land(b,B,regions)


def uses(b,B,ev):
    """主用途按房间面积排序；显式覆写优先。不输出格式之外的占比。"""
    totals=defaultdict(lambda:defaultdict(float))
    floors={f['id']:f for f in B['floors']}
    for space in B['spaces']:
        for section in space['sections']:
            p=section['outline'];area=sh.Polygon(p['outer'],p.get('holes',[])).area
            for fid in space['floors']:
                floor=floors[fid]
                z=next(l['z'] for l in B['levels'] if l['id']==floor['level'])
                if section['z']-.002<=z<section['z']+section['height']-.002:
                    totals[floor['part']][space['function'].split('.')[0]]+=area
    for part in B['parts']:
        override=b.data.get('parts',{}).get(part['name'],{}).get('uses')
        if override is not None:part['uses']=override
        if 'uses' not in part:
            areas=totals[part['id']]
            main={k:v for k,v in areas.items() if k not in ('circulation','stair','shaft','service','plant','unknown')}
            if not main:main={k:v for k,v in areas.items() if k!='unknown'}
            if main:part['uses']=sorted(main,key=lambda k:-main[k])
        if 'uses' in part:ev.record(part['id'],'uses',basis='inferred' if override is not None or 'uses' in b.data.get('delivery',{}).get('parts',{}).get(part['name'],{}) else 'derived',note='按声明用途覆写' if override is not None else '按本分部房间面积排序')


def apply_materials(b,B,M,ev,regions,source):
    _,_,levels,match=context(b,B,regions)
    palette={json_key(e):e['id'] for e in M['entries']}
    def entry(raw):
        data=material(raw);key=json_key(data)
        if key not in palette:
            mid=palette[key]='M'+str(len(M['entries'])+1)
            M['entries'].append(dict(data,id=mid))
            if 'tone' in data:ev.record(mid,'tone',note='按材料字面和常见深浅')
        return palette[key]
    import edges
    edges.finish(b,B,M,ev,regions)
    rules=b.data.get('materials',{})
    for slot,raw in rules.items():
        rows=[{'say':raw}] if isinstance(raw,str) else raw if isinstance(raw,list) else [raw]
        for rule in rows:
            if material(rule)['category']=='unknown':
                # 未提供材料时保留已有的常规构造推断，unknown 只作最终兜底。
                continue
            mid=entry(rule)
            hit=False
            if slot in ('wall','roof','floor'):
                for rid,(r,f,pl,q) in regions.items():
                    wanted={'wall':'wall','roof':'ceiling','floor':'floor'}[slot]
                    if f['kind']!=wanted or 'exterior' not in M['regions'].get(rid,{}) or not match(rule,rid):continue
                    cut=q
                    if any(k in rule for k in ('from','to','z')):
                        # 在立面沿全局 X/Y 量；高度为绝对标高，和贴图标尺相同。
                        vs=[pl.xyz(x,z) for x,z in q.exterior.coords] if pl.wall else []
                        if not vs:raise InputError('局部换料 from/to/z 只用于墙面')
                        axis=int(abs(pl.dy)>abs(pl.dx)); delta=(pl.dx,pl.dy)[axis]
                        origin=pl.a[axis]
                        low=(rule.get('from',-1e8)-origin)/delta
                        high=(rule.get('to',1e8)-origin)/delta
                        lo,hi=sorted((low,high));z,Z=rule.get('z',[-1e8,1e8])
                        cut=q.intersection(sh.box(lo,z,hi,Z))
                    if cut.is_empty:continue
                    hit=True
                    if cut.equals(q):
                        M['regions'][rid]['exterior']=mid
                        ev.record(rid,'exterior',note=rule['say'])
                    else:
                        # 后写的规则盖先写的局部，保证同一栏无重叠。
                        revised=[]
                        for prior in M['patches']:
                            if prior['region']!=rid or prior['slot']!='exterior':revised.append(prior);continue
                            remain=pl.project(prior['polygon']).difference(cut).buffer(-.003,join_style=2).buffer(.003,join_style=2)
                            for piece in parts(remain):revised.append(dict(prior,polygon=pl.lift(piece)))
                        M['patches'][:]=revised
                        for piece in parts(cut):M['patches'].append(dict(region=rid,slot='exterior',polygon=pl.lift(piece),entry=mid))
            elif slot in ('window','door','louver'):
                for o in B['openings']:
                    if o['kind']!=slot or o['id'] not in M['openings'] or not match(rule,o['regions'][0]):continue
                    vs=o['polygon']['outer']
                    axis=int(rule.get('facade','S').upper() in 'EW')
                    along=sum(v[axis] for v in vs)/len(vs)
                    height=sum(v[2] for v in vs)/len(vs)
                    if not rule.get('from',-1e8)<=along<=rule.get('to',1e8):continue
                    z,Z=rule.get('z',[-1e8,1e8])
                    if not z<=height<=Z:continue
                    M['openings'][o['id']]=mid;hit=True
                    ev.record(o['id'],'material',note=rule['say'])
            elif slot=='shade':
                for h in B['shades']:
                    related=[rid for rid,(r,_,_,_) in regions.items() if r.get('facade')==h['on']]
                    if any(k in rule for k in ('part','levels','facade')):
                        if h['on'] in {f['id'] for f in B['floors']}:
                            own=next(l for l,f in zip(b.levels,B['floors']) if f['id']==h['on'])
                            if rule.get('part',own['part'])!=own['part']:continue
                            if 'levels' in rule and own['id'] not in selected_levels(rule['levels'],b.levels,part=rule.get('part')):continue
                            if 'facade' in rule and getattr(b,'shade_facades',{}).get(h['id'])!=rule['facade'].upper():continue
                        elif not any(match(rule,rid) for rid in related):continue
                    M['shades'][h['id']]=mid;hit=True;ev.record(h['id'],'material',note=rule['say'])
            if not hit and isinstance(raw,list):b.review.append('材料规则未命中 '+str(rule))
    # 幕墙的板带是墙面饰面，不是玻璃开口，也不改变空间边界。
    bands=defaultdict(list)
    walls=[(rid,pl,q) for rid,(_,f,pl,q) in regions.items() if f['kind']=='wall' and 'exterior' in M['regions'].get(rid,{})]
    if walls and b.stats.get('opaque_bands'):
        tree=sh.STRtree([sh.LineString([pl.a[:2],pl.b[:2]]) for _,pl,_ in walls])
        for band in b.stats['opaque_bands']:
            a,c=band['a'],band['c'];lo,hi=band['z']
            for index in tree.query(sh.LineString([a,c]),predicate='dwithin',distance=.002):
                rid,pl,q=walls[index]
                if q.bounds[3]<=lo or q.bounds[1]>=hi:continue
                if max(pl.distance([*p,lo]) for p in (a,c))>.002:continue
                x,X=sorted(pl.uv([*p,lo])[0] for p in (a,c))
                cut=q.intersection(sh.box(x,lo,X,hi))
                if not cut.is_empty and cut.bounds[3]-cut.bounds[1]>=.01 and cut.bounds[2]-cut.bounds[0]>=.01:
                    bands[rid].append(cut)
    if bands:
        mid=entry(dict(say='深色幕墙不透明层间带',**{'as':'glass_opaque','tone':'dark'}))
        by_id={e['id']:e for e in M['entries']}
        for rid,qs in bands.items():
            pl=regions[rid][2];cut=sh.union_all(qs)
            base=by_id[M['regions'][rid]['exterior']]
            if base['category']=='glass_opaque' or re.search('层间带|層間帶|spandrel',base['description'],re.I):continue
            # 人工局部换料优先；自动板带只补没有明确指定的部分。
            occupied=[pl.project(p['polygon']) for p in M['patches'] if p['region']==rid and p['slot']=='exterior']
            if occupied:cut=cut.difference(sh.union_all(occupied))
            for p in parts(cut):
                # 发布取整后再消掉退化顶点，不能让板带反过来触发删房救援。
                published=pl.project(pl.lift(p)).simplify(0)
                if not published.is_valid or published.area<1e-8:continue
                M['patches'].append(dict(region=rid,slot='exterior',polygon=pl.lift(published),entry=mid))
    def sound(p):
        if p['region'] not in regions:return True
        q=regions[p['region']][2].project(p['polygon'])
        return not q.is_empty and q.is_valid and q.area>1e-6
    M['patches'][:]=[p for p in M['patches'] if sound(p)]
    for n,p in enumerate(M['patches'],1):
        p['id']='N'+str(n);ev.record(p['id'],'material',note='按声明局部换料范围')
    # 被声明覆写后没人用的默认材料不出表。
    used={v for r in M['regions'].values() for v in r.values()}|{p['entry'] for p in M['patches']}
    used|=set(M['openings'].values())|set(M['shades'].values())
    gone={e['id'] for e in M['entries']}-used
    M['entries'][:]=[e for e in M['entries'] if e['id'] in used]
    for key in [k for k in ev.rows if k[0] in gone]:del ev.rows[key]


def json_key(row):
    import json
    return json.dumps({k:v for k,v in row.items() if k!='id'},ensure_ascii=False,sort_keys=True)
