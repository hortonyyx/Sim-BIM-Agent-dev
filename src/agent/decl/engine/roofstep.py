"""屋顶机房顶上高出的一小截不是一层楼。"""
import re


def mentions(value,name):
    """楼层字段里有没有点到这一层。"""
    if isinstance(value,dict):
        return any(k in ('levels','level','stops') and re.search(rf'(?<![\w.]){re.escape(name)}(?![\w.])',str(v)) or mentions(v,name)
                   for k,v in value.items())
    return isinstance(value,list) and any(mentions(v,name) for v in value)


def twins(rows,part,new):
    """写给原分部的条目，高出的那段照抄一份。"""
    out=[]
    for r in rows:
        out.append(r)
        if isinstance(r,dict) and r.get('part')==part:out.append(dict(r,part=new))
    return out


def fold(b):
    """最顶上不足 1.5 米的一层并进下面那层，写成同层的高低两段，各用自己的平面和层高。"""
    from declare import ids,num
    data=b.data;rows=data.get('levels');plans=data.get('plans') or {}
    if not isinstance(rows,list) or len(rows)<3 or not all(isinstance(r,dict) for r in rows[-2:]):return
    low,top=rows[-2:]
    try:
        names=[list(ids(r['id'])) for r in (low,top)]
        h,H=(num(r.get('h',r.get('height'))) for r in (top,low))
        gap=num(top['z'])-num(low['z'])-H if 'z' in top and 'z' in low else 0
    except Exception:return
    part=low.get('part','主体')
    if [len(n) for n in names]!=[1,1] or not 0<h<1.5<=H or abs(gap)>.1 or top.get('part','主体')!=part:return
    if any((plans.get(r.get('plan')) or {}).get('image') for r in (low,top)):return
    base,name=names[0][0],names[1][0]
    rest={k:v for k,v in data.items() if k in ('plans','facades','roof_areas','escalators','groups')}
    if mentions(rest,name):
        b.review.append(f'{name} 只有 {h:g} 米高，是屋顶高差，不是一层。改法：删掉这层，在 {base} 写两个分部，各用自己的层高和平面')
        return
    new=part+'高段'
    raised={k:v for k,v in top.items() if k not in ('z','h','height')}
    raised.update(id=base,part=new,h=round(H+h,3))
    if 'z' in low:raised['z']=low['z']
    data['levels']=[*rows[:-1],raised]
    data['materials']={k:twins(v,part,new) if isinstance(v,list) else v for k,v in (data.get('materials') or {}).items()} if isinstance(data.get('materials'),dict) else data.get('materials')
    if isinstance(data.get('roof_areas'),list):data['roof_areas']=twins(data['roof_areas'],part,new)
    b.review.append(f'{name} 只有 {h:g} 米高，是屋顶高差，不算一层，已并进 {base}，做成高低两段')
