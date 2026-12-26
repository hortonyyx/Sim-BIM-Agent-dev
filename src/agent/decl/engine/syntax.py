"""Expand the few recurring declaration patterns before geometry is built."""
import re
import numpy as np

class InputError(ValueError):
    pass

class Problems(list):
    """去重并保留每条错误，软修复后再决定展示项。"""
    def __init__(self,audit):
        super().__init__()
        self.audit=audit

    def append(self,msg):
        msg=' '.join(str(msg).splitlines()).strip()
        if '。改法：' not in msg:
            path,sep,detail=msg.partition('：')
            if not sep or ' ' in path: path,_,detail=msg.partition(' ')
            if re.match(r'^[SNEW]\[',path): path='facades.'+path
            if not detail or path.startswith('请'):
                path,detail='building.json',msg
            problem,sep,action=detail.partition('。')
            if not action:
                problem,sep,action=detail.partition('，请')
            if not sep:
                problem,sep,action=detail.partition('请')
            if not sep:
                action='核对该字段的名称、范围和取值'
            if not problem: problem='字段缺失或取值无效'
            msg=f"{path}：{problem.strip('，。')}。改法：{action}"
        if msg in self.audit: return
        self.audit.append(msg)
        super().append(msg)

    def extend(self,rows):
        for row in rows: self.append(row)


def readable(e,fallback):
    return str(e) if isinstance(e,InputError) else fallback

def damaged(v,path=''):
    if isinstance(v,(dict,list)):
        for k,x in (v.items() if isinstance(v,dict) else enumerate(v)):
            p=(path+'.'+k).strip('.') if isinstance(k,str) else f'{path}[{k}]'
            if re.search(r'\?{3,}',str(k)): yield p
            yield from damaged(x,p)
    elif isinstance(v,str) and re.search(r'\?{3,}',v): yield path

def total(v):
    if isinstance(v,dict):
        for key in ('total','count','合计','总数'):
            if key in v: return total(v[key])
        v=list(v.values())
    if isinstance(v,list):
        vals=[n for x in v if (n:=total(x)) is not None]
        return sum(vals) if vals else None
    if v is None or isinstance(v,bool): return None
    try:
        n=float(str(v).replace(',',''))
        if n.is_integer() and n>=0: return int(n)
    except (ValueError,OverflowError): pass
    return None

def normalize_counts(v,errors,review):
    if v is None: return {}
    if not isinstance(v,dict): v={'parking':v}
    groups={}
    for key,value in v.items():
        if re.fullmatch(r'units [GF0-9,\-]+',key):
            groups[key]=value
        elif key in ('office','retail','storage','commercial','restroom','plant','toilet','unknown'):
            if not isinstance(groups.get('rooms',{}),dict):
                errors.append(f'counts.{key} 请放在 counts.rooms 分类表内')
            else: groups.setdefault('rooms',{})[key]=value
        elif key in ('car','lorry','motorcycle','truck','bus','van') or re.fullmatch(r'G|[FB]\d+',key):
            if not isinstance(groups.get('parking',{}),dict):
                errors.append(f'counts.{key} 请放在 counts.parking 分类表内')
            else: groups.setdefault('parking',{})[key]=value
        elif key in ('floors','rooms','parking'):
            if key in groups: errors.append(f'请把分类放入同一个 counts.{key} 表')
            groups[key]=value
        else:
            errors.append(f'counts.{key} 未识别，请写 counts.floors、rooms 或 parking，分类放在对应键下')
        if value is not None and total(value) is None and not errors:
            review.append(f'counts.{key} 数量未知，有数时填整数或分类表')
    return groups

def split_row(name,v):
    if not isinstance(v,dict):
        yield name,v
        return
    if set(v)!={'role','box','axis','split'}: raise InputError(name+' 排列请填 role、box、axis、split')
    d=['x','y'].index(v['axis'].lower())
    bounds=list(map(float,v['box']))
    lo,hi=bounds[d],bounds[d+2]
    n=v['split']
    if type(n)==int and n>=1: cuts=np.linspace(lo,hi,n+1)
    elif isinstance(n,list): cuts=[lo,*map(float,n),hi]
    else: raise InputError(name+' split 填正整数或内部轴线数组')
    for i,(a,b) in enumerate(zip(cuts,cuts[1:]),1):
        if b<=a: raise InputError(name+' 轴线应在框内递增')
        bounds[d],bounds[d+2]=a,b
        yield name+str(i),[v['role'],*bounds]

def expand(plans,k,field,trail=()):
    if k in trail:raise InputError(field+' 循环引用模板 '+str(k))
    if k not in plans:raise InputError(field+' 找不到模板 '+str(k))
    v=plans[k].get(field,{})
    if isinstance(v,str):
        if field=='core': return expand(plans,v,field,trail+(k,))
        return {'open':[v,'rest']}
    if not isinstance(v,dict): raise InputError(field+' 请用房名作键')
    out=expand(plans,v['$ref'],field,trail+(k,)) if '$ref' in v else {}
    for name,item in v.items():
        if name=='$ref': continue
        if item is None: out.pop(name,None)
        elif isinstance(item,dict) and 'blocks' in item: out[name]=item
        elif field=='rooms' and isinstance(item,dict) and set(item)=={'role','box','levels'}:
            out[name]=item
        elif field=='core' and isinstance(item,dict) and 'split' not in item:
            if not {'role','box'}<=item.keys() or item.keys()-{'role','box','levels','cars','part','stops'}:
                raise InputError(name+' 请写 role、box，可加 levels、part、cars、stops')
            out[name]=item
        elif field=='core' and isinstance(item,dict):
            extra={i:t for i,t in item.items() if i in ('levels','part','cars','stops')}
            for key,row in split_row(name,{i:t for i,t in item.items() if i not in extra}):
                out[key]=dict(role=row[0],box=row[1:],**extra)
        else: out.update(split_row(name,item))
    return out

def facade_row(rows,index,trail=()):
    if index in trail or not isinstance(index,int) or not 0<=index<len(rows):
        raise InputError('引用循环或编号超出本面范围')
    r=rows[index]
    if not isinstance(r,dict): return r
    if '$ref' in r:
        base=facade_row(rows,r['$ref'],trail+(index,))
        r={k:v for k,v in {**base,**r}.items() if k!='$ref' and v is not None}
    return plain_row(r)

def plain_row(r):
    """意思清楚的另一种写法照样认，{"as":"door","from":18,"to":28} 就是 {"door":[18,28]}。"""
    if not isinstance(r,dict) or {'use','drop','row'} & r.keys(): return r
    r=dict(r)
    kinds=('door','open','loading','louver')
    if not {*kinds,'window','curtain','blank'} & r.keys():
        name=next((k for k in ('as','kind','type') if r.get(k) in (*kinds,'curtain','blank')),None)
        if name is None: return r
        r[r.pop(name)]=True
    for k in kinds:
        if r.get(k) is True and 'from' in r and 'to' in r: r[k]=[r.pop('from'),r.pop('to')]
    return r

def calibrate(c,pairs):
    if 'shell_px' in c and 'shell_m' in c:
        # D4 packs carry edge evidence for the rotated fit.
        try:
            if __package__: from .align import calibrate as solve
            else: from align import calibrate as solve
        except ModuleNotFoundError:
            raise InputError('新版备料含校准边，请将备料侧 align.py 放入 engine')
        return solve(c,pairs)
    pts=np.asarray(pairs,float)
    if pts.ndim!=2 or pts.shape[1]!=4 or len(pts)<2 or not np.isfinite(pts).all():
        raise InputError('anchors 至少两组 [像素u,v,米x,y]')
    old=np.array(c['affine'],dtype=float)
    m=old.copy()
    # Solve independent scales in the selected orientation. This also
    # works for collinear opposite corners and keeps axial strokes axial.
    for d in (0,1):
        j=abs(old[d,:2]).argmax()
        if np.ptp(pts[:,j])<1: raise InputError('anchors 请取横纵都分开的点')
        m[d,j],m[d,2]=np.polyfit(pts[:,j],pts[:,d+2],1)
        if abs(m[d,j])<1e-7: raise InputError('anchors 米坐标退化，请核对朝向和点对')
    if np.linalg.det(m[:,:2])>=0:raise InputError('anchors 方向相反，请核对点序')
    err=np.linalg.norm(pts[:,:2]@m[:,:2].T+m[:,2]-pts[:,2:],axis=1)
    t=m@np.linalg.inv(np.vstack([old,[0,0,1]]))
    def remap(d,x): return float(t[d,d]*x+t[d,2])
    for key in ('walls','strokes','rails'):
        if key in c: c[key]=[[d,remap(d,x),*sorted([remap(1-d,a),remap(1-d,b)])]
                                     for d,x,a,b in c[key]]
    c.update(affine=m.tolist(),anchor_max_m=round(float(err.max()),3))
    for key in ('x_anchors','y_anchors','residual_m','box','fit','score'): c.pop(key,None)

def restore_text(ws,data):
    """在命令行里经管道改文件，中文会变成问号。上一稿有的照原样补回，补不回的点名。"""
    import json
    from pathlib import Path
    last=Path(ws)/'audit/last.json'
    def texts(v):
        if isinstance(v,str):yield v
        elif isinstance(v,dict):
            for k,x in v.items():
                yield k
                yield from texts(x)
        elif isinstance(v,list):
            for x in v:yield from texts(x)
    def mask(s):return ''.join('?' if ord(c)>127 else c for c in s)
    def bad(s):return s.isascii() and ('??' in s or s=='?')
    if not any(bad(s) for s in texts(data)):
        last.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
        return []
    known={}
    if last.is_file():
        for s in texts(json.loads(last.read_text(encoding='utf-8'))):
            if not s.isascii():known.setdefault(mask(s),set()).add(s)
    lost=[]
    def fix(s):
        if not bad(s):return s
        hits=known.get(s,())
        if len(hits)==1:return next(iter(hits))
        lost.append(s)
        return s
    def visit(v):
        if isinstance(v,dict):
            rows=[(fix(k),visit(x)) for k,x in v.items()]
            v.clear()
            v.update(rows)
        elif isinstance(v,list):v[:]=[visit(x) for x in v]
        elif isinstance(v,str):return fix(v)
        return v
    visit(data)
    return lost
