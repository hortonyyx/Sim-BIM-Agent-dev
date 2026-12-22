"""正读纸面以左下为零。只在解析几何和投影复核时跨坐标系。"""
import numpy as np
import shapely as sh
from scipy import ndimage as nd
from PIL import Image, ImageDraw, ImageFont
from syntax import InputError

def up(c):
    return 'NWSE'[round(c.get('rotation',0)/90)%4]

def matrix(c):
    return np.vstack([c['affine'],[0,0,1]])

def frame(d):
    if 'paper' in d:return d['paper']
    x,y,X,Y=d['bbox_px']
    a,b=np.linalg.norm(matrix(d['candidates'][0])[:2,:2],axis=0)
    return dict(box=[0.,0.,(X-x)*a,(Y-y)*b],affine=[[a,0,-a*x],[0,-b,Y*b]])

def project(t,pts):
    return (np.asarray(pts)@t[:2,:2].T+t[:2,2]).round(6).tolist()

def geometry(t,g):
    return sh.transform(g,lambda a:(a@t[:2,:2].T+t[:2,2]).round(6))

def select(d,p,f,review):
    options=d['candidates']
    direction=p.get('up',f.get('up'))
    legacy='pick' in p or 'pick' in f
    if direction is not None:
        direction=str(direction).upper()
        if legacy:review.append(d['id']+' 同时有 up 和 pick，按 up 和图纸米格算，忽略 pick')
        i=next((i for i,c in enumerate(options) if not c.get('mirror') and up(c)==direction),None)
        if i is None:raise InputError('up 请填 N、E、S 或 W')
    else:
        i=int(p.get('pick',f.get('pick',1)))-1
        if not 0<=i<len(options):raise InputError('旧 pick 需要原备料，或改用 up 和图纸米格')
        if not legacy and 'paper' in d:review.append(d['id']+' 未写 up，暂用 '+up(options[i])+'，请核街名、门和缺角')
    if options[i].get('mirror'):
        # 保留旧编号所指的角度，旧稿中的房间、门仍是楼轴坐标。
        same=next((j for j,t in enumerate(options) if not t.get('mirror') and up(t)==up(options[i])),None)
        if same is None:raise InputError('旧备料缺正读图，请重新备料')
        i=same
        review.append(d['id']+' 已沿用旧角度并按正读图核墙线')
    c=dict(options[i],file=d['file'],pick=i+1)
    c['local']=direction is not None or (not legacy and 'paper' in d)
    return c

def bind(d,c):
    if 'bbox_px' not in d:return
    sheet=frame(d)
    c.update(sheet=sheet,to_world=(matrix(c)@np.linalg.inv(matrix(sheet))).round(9).tolist(),
             up=up(c),drawing=d['id'],focus=d.get('focus'))

def inherited(b,k,c):
    seen=set()
    while not c:
        if k in seen:raise InputError('core 引用循环')
        seen.add(k)
        p=b.data['plans'].get(k,{})
        ref=p.get('core')
        if isinstance(ref,dict):ref=ref.get('$ref')
        if not isinstance(ref,str) or ref not in b.data['plans']:break
        k=ref
        c=b.drawing(b.data['plans'][ref])
    return c

def caption(d):
    names=dict(E='东',W='西',N='北',S='南')
    items=[]
    good=[]
    for c in d['candidates']:
        if c.get('mirror'):continue
        direction=up(c)
        if 'residual_m' not in c:msg='无截面'
        else:
            a,b=c['residual_m']
            sx,sy=np.linalg.norm(matrix(c)[:2,:2],axis=0)
            if min(sx,sy)<.78*max(sx,sy):msg='比例不合，放不下'
            else:
                msg=f"#{c['outline']} {a:g}/{b:g}米"
                if c['fit']>=.5 or c.get('ambiguous'):good.append(direction)
                if b>.6:msg+=' 核框'
        items.append(names[direction]+direction+' '+msg)
    return '上边朝'+'，'.join(items)+('。要靠临街面、门、车道、缺角定' if len(good)>1 or not good else '')

def focus(pic,d):
    """按每米四格统计笔画变化和小闭合块，避开图外标题。"""
    c=frame(d)
    _,_,w,h=c['box']
    size=np.maximum(1,np.ceil([w*4,h*4]).astype(int))
    a=np.asarray(pic.convert('L').crop(d['bbox_px']).resize(tuple(size),Image.Resampling.BOX),float)
    ink=np.minimum(1,(255-a)/80)
    weight=np.abs(np.diff(ink,axis=0,prepend=ink[:1]))+np.abs(np.diff(ink,axis=1,prepend=ink[:,:1]))
    for x,y in d.pop('_fragments',[]):
        u,v=project(matrix(c),[x,y])
        i,j=int(u*4),int((h-v)*4)
        if 0<=i<size[0] and 0<=j<size[1]:weight[j,i]+=5
    # 只在外壳内计分，免得退台旁的面积表抢走放大框。
    best=d['candidates'][0]
    if best.get('shell_m'):
        ring=project(matrix(c)@np.linalg.inv(matrix(best)),best['shell_m'])
        mask=Image.new('L',tuple(size))
        ImageDraw.Draw(mask).polygon([(4*u,4*(h-v)) for u,v in ring],fill=1)
        weight*=np.asarray(mask)
    # 滑动整幅放大框，让同一组井的两端都尽量入图。
    smooth=nd.gaussian_filter(weight,sigma=3,mode='constant')
    score=nd.uniform_filter(smooth,size=96,mode='constant')
    score+=.08*nd.gaussian_filter(weight,sigma=18,mode='constant')
    j,i=np.unravel_index(score.argmax(),score.shape)
    center=np.array([i/4,h-j/4])
    span=np.minimum([w,h],[25,25])
    low=np.clip(center-span/2,0,np.array([w,h])-span)
    return np.round(tight(smooth,low,low+span,w,h),4).tolist()

def tight(dens,low,high,w,h):
    """把放大框从正方形收成贴着密集区的长方形，四边留 1.5 米。收不拢就用原框。"""
    i,I=[int(np.clip(round(v*4),0,dens.shape[1])) for v in (low[0],high[0])]
    j,J=[int(np.clip(round((h-v)*4),0,dens.shape[0])) for v in (high[1],low[1])]
    seed=dens[j:J,i:I]
    if not seed.size or not seed.max():return [*low,*high]
    # 门槛逐级收紧，直到框住的是一处核心筒，而不是连成一片的整层。
    for level in (.45,.6,.75,.9):
        mask=nd.binary_closing(np.pad(dens>=level*np.percentile(seed,92),12),iterations=6)[12:-12,12:-12]
        label,n=nd.label(mask)
        if not n:break
        inside=nd.sum(dens[j:J,i:I],label[j:J,i:I],range(1,n+1))
        ys,xs=np.where(label==1+int(np.argmax(inside)))
        box=np.clip([xs.min()/4-1.5,h-ys.max()/4-1.5,xs.max()/4+1.5,h-ys.min()/4+1.5],0,[w,h,w,h])
        size=box[2:]-box[:2]
        if min(size)<6:break
        # 比原框小很多说明只框到一角，退回原框。
        if size.prod()<.6*np.prod(np.subtract(high,low)):break
        if max(size)<=48 and size.prod()<=.5*w*h:return box.tolist()
    return [*low,*high]

def primary(pack):
    import re
    def rank(d):
        title=str(pack['captions'].get(d['image'],''))
        # 优先采用带楼层标记的范围，避免把文件序号识成起始楼层。
        ranges=re.findall(r'(?i)F(\d+)\s*(?:[-~至–—]|to)\s*F?(\d+)',title)
        if not ranges:
            ranges=re.findall(r'(\d+)\s*[fF楼层]?\s*(?:[-~至–—]|to)\s*[fF]?(\d+)',title,re.I)
        counts=[abs(int(b)-int(a))+1 for a,b in ranges]
        typical=bool(re.search('标准|標準|典型|typical',title,re.I))
        a,b,A,B=d['bbox_px']
        return (max(counts or [2 if typical else 1]),d['candidates'][0].get('fit',0),(A-a)*(B-b))
    return sorted(pack['drawings'],key=rank,reverse=True)[:4]

def protect(im,original):
    # 只在浅底上加标记。线与字、原墙线相遇时保留原像素。
    mask=original.convert('L').point(lambda x:255 if x<196 else 0)
    im.paste(original,mask=mask)

def paint(pic,c,d):
    x,y,X,Y=c['box']
    scale=(max(pic.size)-90)/max(X-x,Y-y)
    def xy(points):
        return (np.array(project(matrix(c),points))-[x,Y])*[scale,-scale]+45
    original=pic.copy()
    pen=ImageDraw.Draw(pic,'RGBA')
    for b in d.get('blocks',[]):
        for ring in [b['outer'],*b['holes']]:
            pen.line(list(map(tuple,xy(ring+[ring[0]]))),fill=(206,25,66,175),width=3)
    for e in d.get('virtual',[]):
        a,b=xy(e['xy'])
        n=np.linalg.norm(b-a)
        for i in range(0,round(n),12):
            pen.line([tuple(a+(b-a)*j/n) for j in (i,min(i+7,n))],fill='#009f92',width=4)
    protect(pic,original)
    blocked=np.asarray(pic.convert('L'))<196
    for b in d.get('blocks',[]):
        center=xy(b['center'])
        poly=sh.Polygon(xy(b['outer']),[xy(h) for h in b['holes']])
        a,v,A,V=np.rint(poly.bounds).astype(int)
        a,v=max(0,a),max(0,v)
        A,V=min(pic.width,A+1),min(pic.height,V+1)
        if A<=a or V<=v:continue
        yy,xx=np.mgrid[v:V,a:A]
        inside=sh.contains_xy(poly,xx,yy)
        dist=nd.distance_transform_edt(np.pad(inside & ~blocked[v:V,a:A],1))[1:-1,1:-1]
        radius=max(1,dist.max())
        size=int(np.clip(1.55*radius/max(1,.7*len(b['id'])),12,29))
        font=ImageFont.load_default(size)
        w=int(pen.textlength(b['id'],font=font)/2)+3
        h=size//2+3
        # 拥挤的井内找不到空位时，向最近的空白处引出编号。
        valid=~nd.maximum_filter(blocked[v:V,a:A],size=(2*h+1,2*w+1))
        if (valid&inside).any():
            j,i=np.unravel_index(np.where(valid&inside,(xx-center[0])**2+(yy-center[1])**2,np.inf).argmin(),inside.shape)
            point=(a+i,v+j)
        else:
            low=np.maximum(0,np.floor(center-95).astype(int))
            u,t=low
            ok=~nd.maximum_filter(blocked[t:t+190,u:u+190],size=(2*h+1,2*w+1),mode='constant',cval=True)
            ys,xs=np.nonzero(ok)
            if not len(xs):
                u=t=0
                ok=~nd.maximum_filter(blocked,size=(2*h+1,2*w+1),mode='constant',cval=True)
                ys,xs=np.nonzero(ok)
                if not len(xs):continue
            i=((xs+u-center[0])**2+(ys+t-center[1])**2).argmin()
            point=(u+xs[i],t+ys[i])
            pen.line([tuple(center),point],fill='#933469',width=2)
        i,j=point
        blocked[max(0,j-h):j+h+1,max(0,i-w):i+w+1]=True
        pen.text(point,b['id'],anchor='mm',font=font,fill='white',stroke_width=3,
                 stroke_fill='#733061' if b['hint'] else '#003566')
    protect(pic,original)
