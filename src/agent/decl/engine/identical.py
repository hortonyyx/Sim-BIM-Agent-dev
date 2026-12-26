"""相同楼层用相对标高比较，连同区域、材料和遮挡。"""
from collections import defaultdict
import json

def identical(B,M,signatures=None):
    z={l['id']:l['z'] for l in B['levels']}
    spaces=defaultdict(list)
    faces=defaultdict(list)
    openings=defaultdict(list)
    patches=defaultdict(list)
    for s in B['spaces']:
        for fid in s['floors']:spaces[fid].append(s)
    for f in B['faces']:faces[f['space']].append(f)
    for o in B['openings']:
        for i in o['regions']:openings[i].append(o)
    for p in M['patches']:patches[p['region']].append(p)
    groups=defaultdict(list)
    def dump(v):return json.dumps(v,sort_keys=True,separators=(',',':'))
    def fields(row,keys):return {k:v for k,v in row.items() if k not in keys}
    for f in B['floors']:
        fid=f['id']
        base=z[f['level']]
        top=base+f['height']
        def local(poly):return [[[x,y,round(h-base,3)] for x,y,h in ring] for ring in [poly['outer'],*poly.get('holes',[])]]
        entries=[f['height'],f['outline']]
        content=[]
        for s in spaces[fid]:
            row=[fields(s,['name','id','floors','sections']),s['sections'][0]['outline']]
            across=len(s['floors'])>1
            sides=[]
            for face in faces[s['id']]:
                if across and face['kind']!='wall':continue
                for r in face['regions']:
                    i=r['id']
                    p=r.get('polygon',face['polygon'])
                    lo,hi=min(v[2] for v in p['outer']),max(v[2] for v in p['outer'])
                    if across and (hi<=base+.0005 or lo>=top-.0005):continue
                    geometry=local(p)
                    if across:
                        for ring in geometry:
                            for v in ring:v[2]=min(f['height'],max(0,v[2]))
                    side=[face['kind'],geometry,r['boundary'],r.get('open'),M['regions'].get(i)]
                    side.append(sorted(dump([local(o['polygon']),fields(o,['id','origin','regions','polygon']),M['openings'].get(o['id'])]) for o in openings[i] if base<=min(v[2] for v in o['polygon']['outer'])<top or not across))
                    side.append([(p['entry'],p['slot'],local(p['polygon'])) for p in patches[i]])
                    sides.append(dump(side))
            content.append(dump([row,sorted(sides)]))
        entries.append(sorted(content))
        for h in B['shades']:
            vs=h['polygon']['outer']
            if h['on']==fid or min(v[2] for v in vs)<top and max(v[2] for v in vs)>=base:
                entries.append([local(h['polygon']),fields(h,['id','polygon','on']),M['shades'][h['id']]])
        signature=dump(entries)
        if signatures is not None:signatures[fid]=signature
        groups[signature].append(f)
    return [v for v in groups.values() if len(v)>1]
