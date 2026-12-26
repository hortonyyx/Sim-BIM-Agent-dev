"""地址写的街、图上的街名、大门那面，三样对上就能说出图朝哪边。"""
import difflib
import re

SIDES='NESW'
PAPER=dict(上=0,右=-1,下=2,左=1)
STREET=r'[\u3400-\u9fff]{1,8}?(?:道|路|街|径|里|坊|巷|围)'
ROAD=r'(?:[A-Za-z]+\.?\s+){1,4}?(?:Road|Street|Avenue|Lane|Drive|Path|Terrace|Rd|St|Ave)\b'


def plain(text):
    """繁体转简体；系统不带转换的原样返回。"""
    try:
        import ctypes
        out=ctypes.create_unicode_buffer(len(text)+1)
        n=ctypes.windll.kernel32.LCMapStringEx('zh-CN',0x02000000,text,len(text),out,len(text)+1,None,None,0)
        return out.value if n else text
    except (AttributeError,OSError):return text


def addresses(texts):
    """带门牌号的街名。"""
    names=[]
    for t in map(plain,texts):
        names+=re.findall(rf'({STREET})\s*(?:门牌)?\s*\d',t)
        names+=[m for m in re.findall(rf'\d[A-Z]?,?\s+({ROAD})',t,re.I)]
    return names


def same(name,label):
    """图上字样是不是地址那条街。带门牌号的是标题里的地址，不算街名。"""
    if re.search(rf'[号號]|\d[A-Z]?,?\s+{ROAD}',label,re.I):return False
    if re.search(r'[\u3400-\u9fff]',name):
        return any(name.endswith(n) for n in re.findall(STREET,plain(label)))
    letters=lambda t:re.sub(r'[^A-Z ]','',re.sub(r'\s+',' ',t.upper())).strip()
    return any(difflib.SequenceMatcher(None,letters(name),letters(n)).ratio()>=.88 for n in re.findall(ROAD,label,re.I))


def facing(pack):
    """{图号: 街名、图上哪边、大门那面、上边该朝哪}。缺一样、说法不一或图放不进去时不说。"""
    import paper
    face=(pack.get('level_ground') or {}).get('side')
    names=addresses([*(q['text'] for q in pack.get('said',[])),*map(str,(pack.get('captions') or {}).values()),*map(str,pack.get('notes') or [])])
    if face not in tuple(SIDES) or not names:return {}
    found={}
    for image,rows in (pack.get('labels') or {}).items():
        size=((pack.get('reading') or {}).get(image) or {}).get('size')
        sheets=[d for d in pack.get('drawings',[]) if d['image']==image and 'bbox_px' in d and not d.get('quarter')]
        if not size or not sheets or (pack.get('turns') or {}).get(image):continue
        for text,u,v in rows:
            if u is None or not any(same(n,text) for n in names):continue
            def away(d):
                x,y,X,Y=d['bbox_px'];a,b=u*size[0],v*size[1]
                return max((x-a,'左'),(a-X,'右'),(y-b,'上'),(b-Y,'下'))
            d=min(sheets,key=lambda d:away(d)[0])
            gap,where=away(d)
            if gap>0:found.setdefault(d['id'],{})[where]=(d,text)
    result={}
    for key,sides in found.items():
        if len(sides)!=1:continue
        (where,(d,text)),=sides.items()
        up=SIDES[(SIDES.index(face)+PAPER[where])%4]
        if not any(paper.up(c)==up and c.get('fit',0)>=.5 for c in d['candidates'] if not c.get('mirror')):continue
        street=next(n for n in names if same(n,text))
        result[key]=dict(up=up,face=face,text=f'地址在{street}，图上它在{where}边，网格的大门候选在 {face} 面，所以图上边朝 {up}')
    return result


def describe(pack):
    return [f"{k} 朝向：{v['text']}，up 写 {v['up']}。要写别的，先有更硬的依据" for k,v in facing(pack).items()]


def turned(b):
    """落地用的朝向和街名推出来的不一样。"""
    for key,v in facing(b.pack).items():
        for k,p in b.plans.items():
            c=p.get('c') or {}
            if c.get('drawing')==key and c.get('up') not in (None,v['up']):
                yield f"{key} 现在上边朝 {c['up']}；{v['text']}"
                break
