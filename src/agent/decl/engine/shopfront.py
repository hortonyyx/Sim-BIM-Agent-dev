"""落地前收拾首层沿街面：招牌横披不当窗，整片玻璃大门拆成玻璃和门。"""
import re


def settle(b,audit):
    gone=[]
    levels=sorted((l for l in b.levels if not re.match(r'^(?:B\d|LG|基|地下)',str(l['id']),re.I)),key=lambda l:l['z'])
    if not levels:return audit
    low=levels[0];above=levels[1] if len(levels)>1 else None
    for side,rows in b.rows.items():
        for r in rows:
            wide_door(b,side,r)
        if above is not None:signage(b,side,rows,low,above,gone)
        strips(b,side,rows,gone)
    # 去掉的候选也不再当漏玻璃报
    def dropped(q):
        return any(q['side']==side and min(X,q['x'][1])-max(x,q['x'][0])>.9*(q['x'][1]-q['x'][0])
                   and min(Z,q['z'][1])-max(z,q['z'][0])>.9*(q['z'][1]-q['z'][0]) for side,x,X,z,Z in gone)
    return [q for q in audit if not dropped(q)]


def forget(b,side,r,gone):
    lo,hi=r.get('window') or r['glass_z']
    gone.extend((side,r['from'],r['to'],l['z']+lo,l['z']+hi) for l in b.levels if l['id'] in r['selected'])


def strips(b,side,rows,gone):
    """只盖到某层一小截的自动幕墙没有玻璃，只剩层间带：同层有窗洞墙时，跟着同层幕墙的宽度走，不压在窗洞墙上。"""
    for l in b.levels:
        here=[r for r in rows if l['id'] in r['selected'] and 'from' in r and 'to' in r]
        thin=[r for r in here if r['kind']=='curtain' and r.get('auto') and not r.get('edited') and 'glass_z' in r
              and r['glass_z'][1]-r['glass_z'][0]<.35*l['height']]
        for r in thin:
            if not any(t['kind']=='window' and min(r['to'],t['to'])-max(r['from'],t['from'])>.5 for t in here):continue
            others=[t for t in here if t['kind']=='curtain' and not any(t is q for q in thin)]
            if not others:continue  # 这层没有别的幕墙，是上面那片的下口，照留
            spans=sorted((max(r['from'],t['from']),min(r['to'],t['to'])) for t in others)
            joined=[]
            for x,X in spans:
                if X-x<.3:continue
                if joined and x<=joined[-1][1]+.05:joined[-1][1]=max(X,joined[-1][1])
                else:joined.append([x,X])
            at=next(i for i,t in enumerate(rows) if t is r)
            rows[at:at+1]=[dict(r,**{'from':x,'to':X}) for x,X in joined]
            if not joined:forget(b,side,r,gone)


def reach(r):
    if r['kind']=='door':return (*r['door'],r.get('height',2.4))
    if r['kind']=='curtain' and 'from' in r and 'to' in r:return r['from'],r['to'],r.get('glass_z',[0,0])[1]


def wide_door(b,side,r):
    """门扇没有十来米宽：整片大门是玻璃，门开在中间。车道口、装卸口不在此列。"""
    if r['kind']!='door' or r.get('aperture')!='door' or 'door' not in r:return
    x,X=r['door']
    if X-x<=4.5 or re.search('车|車|装卸|裝卸|卸货|卸貨',r.get('purpose') or ''):return
    r.update(kind='curtain',aperture='curtain',glass_z=[0,r.get('height',3)],purpose=r.get('purpose') or '大堂')
    r.update({'from':x,'to':X})
    for key in ('door','height'):r.pop(key,None)
    b.review.append(f"{side} {r['key']} 宽 {X-x:.1f} 米，按整片玻璃加一樘门落")


def signage(b,side,rows,low,above,cut):
    """紧贴店面上沿、又跨过二楼楼板的自动候选是招牌和横披。"""
    fronts=[reach(r) for r in rows if low['id'] in r['selected'] and (r.get('edited') or not r.get('auto')) and reach(r)]
    gone=set()
    for i,r in enumerate(rows):
        if r['kind']!='window' or not r.get('auto') or r.get('edited') or low['id'] not in r['selected']:continue
        lo,hi=r['window'];x,X=r['from'],r['to']
        if hi<low['height']-.03 or lo<1.8:continue
        upper=[j for j,t in enumerate(rows) if t is not r and t.get('auto') and not t.get('edited') and t['key']==r['key'] and t['kind']=='window'
               and above['id'] in t['selected'] and t['window'][0]<.03 and min(X,t['to'])-max(x,t['from'])>.6*(X-x)]
        if upper and any(min(X,v)-max(x,u)>.6*(X-x) and abs(top-lo)<.6 for u,v,top in fronts):gone.update((i,*upper))
    if gone:
        n=len(gone)//2 or 1
        for i in gone:forget(b,side,rows[i],cut)
        rows[:]=[r for i,r in enumerate(rows) if i not in gone]
        b.review.append(f"{side} 店面上方 {n} 块候选跨过楼板，按招牌横披，不开窗")
