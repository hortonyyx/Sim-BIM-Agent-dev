"""局部夹层与通高。网格只提供体量边界，空缺的用途继承下层。"""
from collections import defaultdict
import re,json
import shapely as sh
import overlay,prepare,rescue,shells
from declare import pieces,role_name

def atria(b,ordered):
    """连续中庭由 rescue.atria 合并。孤立一层时提示对剖面定范围。"""
    entries=defaultdict(list)
    for i,l in enumerate(ordered):
        for s,c in l['layout']['cells'].items():
            if not c['core'] and not c.get('over') and role_name(c['role'])=='atrium':
                entries[s].append((i,c))
    for name,items in entries.items():
        if len(items)!=1 or len(ordered)<2:continue
        i,c=items[0]
        l=ordered[i]
        k=l['template'].split('@')[0]
        other=ordered[i+1] if i+1<len(ordered) and not shells.is_roof(ordered[i+1]) else ordered[i-1]
        if other is l or shells.is_roof(other):continue
        levels='-'.join(t['id'] for t in sorted((l,other),key=lambda t:t['z']))
        if i+1<len(ordered) and any(t.get('over')==l['owners'][name]+':'+name
                                    for t in ordered[i+1]['layout']['cells'].values()):continue
        msg=f"{l['id']} 中庭只画一层（{name}），请核剖面。若跨层，plans.{k}.rooms 用 box 和 levels 指定起止层"
        raw=l['layout']['plan']['raw'].get('rooms')
        spec=raw.get(name) if isinstance(raw,dict) else None
        if isinstance(spec,list) and len(spec)>1 and spec[1]!='rest':
            example=dict(role='circulation.atrium',box=spec[1] if len(spec)==2 else spec[1:],levels=levels)
            msg+='，例如 '+json.dumps({name:example},ensure_ascii=False,separators=(',',':'))[1:-1]+'，层号按图改'
        b.review.append(msg)

MEZZ=re.compile(r'^(?:M\d*|MF|MEZZ.*|COCKLOFT.*|夹层.*|閣樓.*|阁楼.*)$',re.I)

def tuck(b):
    """夹层写在通高层里面时，下层按夹层楼面收高，没夹层的地方随后补通高。"""
    for m in b.levels:
        if not MEZZ.match(m['id']):continue
        for g in b.levels:
            top=g['z']+g['height']
            if g is m or not g['z']+1.5<m['z']<top-1.5 or m['z']+m['height']>top+.6:continue
            if any(l is not m and l is not g and l['part'] in (g['part'],m['part']) and g['z']<l['z']<top-.01 for l in b.levels):continue
            g['height']=round(m['z']-g['z'],6)
            if m['z']+m['height']<top:m['height']=round(top-m['z'],6)
            m['part']=g['part']
            b.review.append(f"{m['id']} 在 {g['id']} 通高里，{g['id']} 按夹层楼面收到 {g['height']:g} 米，没夹层处按通高")
            break

def extend(b,ordered):
    rows=b.pack.get('outlines',[])
    for i,(low,high) in enumerate(zip(ordered,ordered[1:])):
        if abs(low['z']+low['height']-high['z'])>.001 or shells.is_roof(high):continue
        if low['template']==high['template']:continue
        prior=low['layout']
        current=high['layout']
        a,c=[l['plan']['out'] for l in (prior,current)]
        if a.area<1 or c.covers(a) or not a.intersects(c):continue
        mezz=bool(MEZZ.match(high['id']))
        z=high['z']+high['height']/2
        mesh=next((r for r in rows if r['z'][0]<=z<r['z'][1]),None)
        if not mesh and not mezz:
            # 没有网格，只在紧邻上下两层的外框均包住夹层时推断。
            if i+2>=len(ordered) or not a.covers(c):continue
            top=ordered[i+2]
            if abs(high['z']+high['height']-top['z'])>.001 or not top['layout']['plan']['out'].covers(a):continue
        try:
            supported=overlay.intersection(a,shells.clean(prepare.polygon(mesh))) if mesh else a
            # 退台与夹层都可能是小平面。下层外形在上方仍基本完整才推断通高。
            if not mezz and supported.area<.96*a.area:continue
            missing=overlay.difference(supported,c,grid_size=.001)
            if missing.area<.01 or missing.buffer(-.45).is_empty:continue
            # 同一标高的相邻分部可能已占据候选范围。
            for other in b.levels:
                if other is high or other['part']==high['part']:continue
                if min(other['z']+other['height'],high['z']+high['height'])-max(other['z'],high['z'])>.001:
                    missing=overlay.difference(missing,other['layout']['plan']['out'],grid_size=.001)
            gaps=[g for g in pieces(missing) if not g.buffer(-.45).is_empty and g.distance(c)<.01]
            if not gaps or not mezz and sum(g.area for g in gaps)<.03*a.area:continue
            install(b,low,high,overlay.union_all(gaps))
        except sh.errors.GEOSException:
            b.review.append(high['id']+' 夹层边界复杂，通高未补，请在下层房间指定 levels')

def install(b,low,high,mask):
    old=high['layout']
    cells={s:dict(v) for s,v in old['cells'].items()}
    area=0
    for s,r in low['layout']['cells'].items():
        if not mask.intersects(r['p']):continue
        source=r.get('over',low['owners'][s]+':'+s)
        for q in pieces(overlay.intersection(r['p'],mask,grid_size=.001)):
            if q.area<.01:continue
            name='通高_'+s
            while name in cells:name+='_'
            cells[name]=dict(role=r['role'],p=q,rest=False,base=name,core=False,over=source)
            area+=q.area
    if not area:return
    out=rescue.grid(overlay.union_all([old['plan']['out'],mask],grid_size=.001))
    out=rescue.partition(b,high['template'],cells,out)
    if not out.is_valid or not cells.keys()>=old['cells'].keys():return
    # 同一间通高被细缝分成几块，吸附后共边的要并回一块，否则自己和自己隔一道墙。
    for s in [s for s in cells if cells[s].get('over')]:
        for t in [t for t in cells if t!=s and s in cells and cells[t].get('over')==cells[s]['over']]:
            if cells[s]['p'].boundary.intersection(cells[t]['p'].boundary).length<.01:continue
            joined=overlay.union(cells[s]['p'],cells[t]['p'],grid_size=.001)
            if joined.geom_type=='Polygon':
                cells[s]['p']=joined
                del cells[t]
    fresh=b.layout_cells(high['template'],dict(old['plan'],out=out),cells,old['removed'])
    high['layout']=fresh
    high['owners']={s['id']:bid for bid,block in b.blocks(high) for s in block['spaces']}
    b.stats.setdefault('voids',[]).append([low['id'],high['id'],round(area,2)])
    b.review.append(f"{high['id']} 未铺满外框，已按 {low['id']} 房间补通高 {area:.1f}㎡，请核夹层范围")

def inspect(b,m):
    """在网格变化面和所有房间层界之间逐段检查，包括楼上、楼下和层内。"""
    b.stats.pop('mesh_gaps',None)
    levels=defaultdict(list)
    for s in m['spaces']:
        z=s['z_floor']
        levels[z,z+s['height']].append(sh.Polygon(s['polygon'],s.get('holes',[])))
    cuts=sorted({v for pair in levels for v in pair})
    cache={}
    for row in b.pack.get('outlines',[]):
        a,h=row['z']
        raw=prepare.polygon(row)
        mesh=shells.clean(raw)
        if raw.is_empty:continue
        lines=[a,*[z for z in cuts if a<z<h],h]
        for x,y in zip(lines,lines[1:]):
            if y-x<.001:continue
            z=(x+y)/2
            key=tuple(interval for interval in levels if interval[0]<=z<interval[1])
            if key not in cache:cache[key]=overlay.union_all([q for t in key for q in levels[t]])
            gap=raw if not key else overlay.difference(mesh,cache[key])
            if gap.is_empty or key and gap.area<.01:continue
            thick=gap.buffer(-.3)
            if key and thick.is_empty:continue
            pt=(gap if thick.is_empty else thick).representative_point()
            b.stats.setdefault('mesh_gaps',[]).append(dict(z=[round(x,3),round(y,3)],area=round(gap.area,2),xy=[round(pt.x,2),round(pt.y,2)]))
    gaps=b.stats.get('mesh_gaps',[])
    # 女儿墙、檐口那种薄层和小凸块不值得模型去查。
    gaps=[g for g in gaps if g['z'][1]-g['z'][0]>=1.5 and g['area']>=40]
    if gaps:
        worst=max(gaps,key=lambda g:g['area']*(g['z'][1]-g['z'][0]))
        b.review.append(f"标高 {worst['z'][0]}–{worst['z'][1]}m 网格有实体，模型没有，约 {worst['area']:.0f}㎡，在楼轴 {worst['xy']} 一带，请核夹层、外框或屋顶房")
