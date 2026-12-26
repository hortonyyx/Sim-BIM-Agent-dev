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

def turned(d,c,anchors):
    """控制点和所选方向不合时，返回它原来的方向；不是代码摆的返回空串，合得上返回 None。"""
    pts=np.asarray(anchors,float)
    if pts.ndim!=2 or pts.shape[1]!=4 or len(pts)<2:return None
    far=np.linalg.norm(pts[:,2:]-pts[0,2:],axis=1).argmax()
    old,new=matrix(c)[:2,:2]@(pts[far]-pts[0])[:2],(pts[far]-pts[0])[2:]
    if old@new>=.5*np.linalg.norm(old)*np.linalg.norm(new):return None
    return next((up(o) for o in d['candidates'] if not o.get('mirror') and
                 np.abs(np.array(project(matrix(o),pts[:,:2]))-pts[:,2:]).max()<.05),'')

def bind(d,c):
    if 'bbox_px' not in d:return
    sheet=frame(d)
    turn=matrix(c)@np.linalg.inv(matrix(sheet))
    c.update(sheet=sheet,to_world=turn.round(9).tolist(),
             up=up(c),drawing=d['id'],focus=d.get('focus'))
    if 'rails' in d:c['rails']=[carry(turn,*r) for r in d['rails']]

def carry(turn,axis,v,a,b):
    """一条墙线换到另一套坐标。"""
    ends=[(turn@([v,t,1] if axis==0 else [t,v,1]))[:2] for t in (a,b)]
    d=0 if abs(ends[0][0]-ends[1][0])<abs(ends[0][1]-ends[1][1]) else 1
    return [d,float(ends[0][d]+ends[1][d])/2,*sorted(float(e[1-d]) for e in ends)]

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
    area=tight(smooth,low,low+span,w,h)
    # 认出的楼梯、井和厕所都框进来，免得只看到半个核心筒。
    core=[project(matrix(c),b['outer']) for b in d.get('blocks',[]) if b.get('hint') or b.get('suggestion')=='service.toilet']
    if len(core)>=3:
        pts=np.vstack([*[np.asarray(p) for p in core],np.reshape(area,(2,2))])
        whole=np.clip([*pts.min(0)-1.5,*pts.max(0)+1.5],0,[w,h,w,h])
        if max(whole[2:]-whole[:2])<=50:area=whole
    return np.round(area,4).tolist()

def zooms(pic,d,side=38,share=.35,k=4):
    """小房间密的地方各框一片，图纸米。挨着的并在一起，一片不超过 side 米，免得放不清。按墨线多少排。"""
    c=frame(d)
    _,_,w,h=c['box']
    size=np.maximum(1,np.ceil([w*k,h*k]).astype(int))
    a=np.asarray(pic.convert('L').crop(d['bbox_px']).resize(tuple(size),Image.Resampling.BOX),float)
    ink=np.clip((235-a)/150,0,1)
    # 数笔画的变化，不数墨的多少，免得一条粗外墙抢走一张图。
    ink=np.abs(np.diff(ink,axis=0,prepend=ink[:1]))+np.abs(np.diff(ink,axis=1,prepend=ink[:,:1]))
    best=d['candidates'][0]
    if best.get('shell_m'):
        ring=project(matrix(c)@np.linalg.inv(matrix(best)),best['shell_m'])
        mask=Image.new('L',tuple(size))
        ImageDraw.Draw(mask).polygon([(k*u,k*(h-v)) for u,v in ring],fill=1)
        ink=ink*nd.binary_dilation(np.asarray(mask),iterations=2)
    dens=nd.gaussian_filter(ink,1.2*k)
    if not dens.max():return []
    found=[]
    def split(area,level):
        # 连成一大片的，门槛逐级抬高，直到分成一处处放得清的核心筒。
        label,_=nd.label((dens>level)&area)
        for n,(j,i) in enumerate(nd.find_objects(label),1):
            part=label[j,i]==n
            if part.sum()<4*k*k:continue
            if max(part.shape)>1.1*side*k and level<.9*dens.max():
                split(label==n,level*1.15)
                continue
            found.append([i.start/k,h-j.stop/k,i.stop/k,h-j.start/k,float(dens[j,i][part].sum())])
    split(np.ones_like(dens,bool),share*np.percentile(dens[dens>0],99.5))
    for b in d.get('blocks',[]):            # 认出的楼梯、井和厕所也要框到
        if b.get('hint') or b.get('suggestion')=='service.toilet':
            q=np.asarray(project(matrix(c),b['outer']))
            (x,y),(X,Y)=q.min(0),q.max(0)
            j,i=slice(max(0,int((h-Y)*k)),max(1,int((h-y)*k))),slice(max(0,int(x*k)),max(1,int(X*k)))
            found.append([x,y,X,Y,.2*float(dens[j,i].sum())])
    while True:
        pairs=[]
        for i,p in enumerate(found):
            for j,q in enumerate(found[:i]):
                box=[min(p[0],q[0]),min(p[1],q[1]),max(p[2],q[2]),max(p[3],q[3])]
                gap=max(max(p[0],q[0])-min(p[2],q[2]),max(p[1],q[1])-min(p[3],q[3]),0)
                nested=box in (p[:4],q[:4])
                if nested or gap<9 and max(box[2]-box[0],box[3]-box[1])<=side:pairs.append((gap,i,j,box))
        if not pairs:break
        _,i,j,box=min(pairs)
        merged=[*box,found[i][4]+found[j][4]]
        found=[v for n,v in enumerate(found) if n not in (i,j)]+[merged]
    found.sort(key=lambda b:-b[4])
    return [dict(box=np.clip([b[0]-1.5,b[1]-1.5,b[2]+1.5,b[3]+1.5],0,[w,h,w,h]).round(3).tolist(),ink=round(b[4],1)) for b in found if b[4]>.1*found[0][4]>0]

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

USES={'unit':('单',(41,148,219)), 'shaft.general':('井',(135,68,189)),
      'shaft.lift':('电',(186,66,156)), 'stair.general':('梯',(241,128,21)),
      'circulation.corridor':('廊',(11,177,128)), 'circulation.lobby':('厅',(197,155,38)),
      'plant.general':('机',(150,103,78)), 'service.toilet':('厕',(13,180,198)),
      '?':('?',(137,143,149))}


def summary(d,compact=False):
    from itertools import groupby
    def use(b):
        return USES.get(b.get('suggestion'),('井' if b.get('hint')=='shaft' else '梯' if b.get('hint') else '?',))[0]
    def single(b):
        name=b.get('label','').replace(' ','')
        return b['id']+('/'+name if name else '')+use(b)+str(round(b['area']))
    cells=d.get('blocks',[])
    if not cells:return '未分块，手画'
    groups=d.get('corridor_groups',[])
    joined='；走廊同组 '+ ' / '.join('+'.join(g) for g in groups) if groups else ''
    pending=[b['id']+'/'+b['door_label'] for b in cells if b.get('door_label')]
    if pending:joined+='；门口号待归属 '+','.join(pending)
    if not compact:return ' '.join(map(single,cells))+joined
    # 同一类连续编号共用用途，面积和识别字仍能逐项对回图上。
    def cell(b):
        label=b.get('label','').replace(' ','')
        return str(round(b['area']))+('/'+label if label else '')
    entries=[]
    for kind in (True,False):
        ordered=[b for b in cells if b['id'].isdigit()==kind]
        for role,group in groupby(ordered,use):
            row=list(group)
            ids=row[0]['id']+('-'+row[-1]['id'] if len(row)>1 else '')
            items=[]
            for value,run in groupby(map(cell,row)):
                n=sum(1 for _ in run)
                if n>2 and '/' not in value:items.append(f'{value}×{n}')
                else:items.extend([value]*n)
            entries.append(ids+role+','.join(items))
    return ' '.join(entries)+joined


def font_for(size):
    for face in ('msyh.ttc','simsun.ttc','meiryo.ttc'):
        try:return ImageFont.truetype(face,size)
        except OSError:pass
    return ImageFont.load_default(size)


def paint(pic,c,d):
    x,y,X,Y=c['box']
    scale=(max(pic.size)-90)/max(X-x,Y-y)
    def xy(points):
        return (np.array(project(matrix(c),points))-[x,Y])*[scale,-scale]+45
    original=pic.copy()
    pen=ImageDraw.Draw(pic,'RGBA')
    cells=[]
    for b in d.get('blocks',[]):
        color=USES.get(b.get('suggestion'),USES['?'])[1]
        rings=[list(map(tuple,xy(ring))) for ring in [b['outer'],*b['holes']]]
        cells.append((b,rings,color))
        if len(rings)==1:pen.polygon(rings[0],fill=(*color,43))
        else:
            tint=Image.new('L',pic.size)
            draw=ImageDraw.Draw(tint)
            for j,r in enumerate(rings):draw.polygon(r,fill=43 if not j else 0)
            pic.paste(color,(0,0,*pic.size),tint)
    for b,rings,color in cells:
        for ring in rings:pen.line(ring+[ring[0]],fill=(*color,190),width=5)
    for e in d.get('virtual',[]):
        a,b=xy(e['xy'])
        n=np.linalg.norm(b-a)
        for i in range(0,round(n),12):
            pen.line([tuple(a+(b-a)*j/n) for j in (i,min(i+7,n))],fill='#e11a58',width=5)
    # 深色的印刷线与文字原样保留。彩色底上的浅色边界也要可读。
    dark=np.asarray(original.convert('L'))
    pic.paste(original,mask=Image.fromarray(((dark<70)|(nd.maximum_filter(dark,5)-dark>85)).astype('uint8')*255))
    blocked=(dark<72)|(nd.maximum_filter(dark,5)-dark>56)
    fonts={}
    for b,rings,color in reversed(cells):
        center=xy(b['center'])
        l,t,r,u=sh.Polygon(rings[0]).bounds
        low=np.maximum(0,np.floor([l,t]).astype(int))
        high=np.minimum(pic.size,np.ceil([r,u]).astype(int))
        a,v=low
        A,V=high
        if A<=a or V<=v:continue
        inside=Image.new('L',(A-a,V-v))
        draw=ImageDraw.Draw(inside)
        for j,ring in enumerate(rings):
            draw.polygon(list(map(tuple,np.array(ring)-low)),fill=0 if j else 1)
        inside=np.asarray(inside).astype(bool)
        label=b.get('label','')
        size=int(np.clip(min(A-a,V-v)*.26,14,24))
        point=None
        for text,sz in [(b['id']+'·'+label,size) if label else (b['id'],size),(b['id'],15)]:
            if sz not in fonts:fonts[sz]=font_for(sz)
            font=fonts[sz]
            w=int(pen.textlength(text,font=font)/2)+4
            h=sz//2+4
            ok=~nd.maximum_filter(blocked[v:V,a:A]|~inside,size=(2*h+1,2*w+1),mode='constant',cval=True)
            yy,xx=np.nonzero(ok)
            if len(xx):
                pos=np.argmin((xx+a-center[0])**2+(yy+v-center[1])**2)
                point=(a+xx[pos],v+yy[pos])
                break
        if point is None:
            # 邻近空处引线标注，不覆盖轿厢、踏步和图中文字。
            margin=max(60,2*w)
            while point is None:
                left,top=np.maximum(0,np.floor(center-margin).astype(int))
                ok=~nd.maximum_filter(blocked[top:top+2*margin,left:left+2*margin],size=(2*h+1,2*w+1),mode='constant',cval=True)
                yy,xx=np.nonzero(ok)
                if len(xx):
                    pos=np.argmin((xx+left-center[0])**2+(yy+top-center[1])**2)
                    point=(left+xx[pos],top+yy[pos])
                    pen.line([tuple(center),point],fill='#813453',width=1)
                elif margin>max(pic.size):break
                margin*=2
        if point is None:continue
        i,j=point
        blocked[max(0,j-h):j+h+1,max(0,i-w):i+w+1]=True
        pen.text(point,text,anchor='mm',font=font,fill='white',stroke_width=2,
                 stroke_fill='#733061' if b.get('hint') else '#003566')
    if 'doors' in d:
        import plan_doors
        plan_doors.mark(pic,c,d)
    if d.get('frame_review'):
        pen.text((45,24),'框待核 · '+d['frame_review'],font=font_for(15),fill='#ad2b25',stroke_width=2,stroke_fill='white')



def panel_bounds(g):
    """深色海报中夹着浅底平面。用贯通墙束定位，排除标题和广告栏。"""
    m=(g>213).mean(1)>.22
    half=max(3,round(.012*len(g)))
    regions=nd.find_objects(nd.label(nd.maximum_filter1d(m,1+2*half))[0])
    if not regions:return
    y=max((r[0] for r in regions),key=lambda s:s.stop-s.start)
    t,b=y.start+2*half,y.stop-2*half
    if b-t<.31*len(g) or t<.08*len(g) or b>.92*len(g):return
    a=g[t:b]
    ink=(a<209)&(nd.maximum_filter(a,11)-a>26)
    def broad(mask,gap):
        thick=nd.maximum_filter1d(mask,3,axis=0)
        return nd.minimum_filter1d(nd.maximum_filter1d(thick,gap),gap)
    h=broad(ink,13)
    v=broad(ink.T,9)
    rows=np.flatnonzero((h.mean(1)>.65)&(ink.mean(1)>.06))
    if not len(rows) or np.ptp(rows)<.41*len(a):return
    top,bottom=rows[0],rows[-1]
    if (a[top:bottom]>225).mean()<.52 or ((a[top:bottom]>220).mean(0)>.3).mean()<.84:return
    col=v[:,top:bottom].mean(1)
    xs=np.flatnonzero((col>.82)&(np.arange(len(col))>.045*len(col))&(np.arange(len(col))<.955*len(col)))
    if len(xs)<2 or np.ptp(xs)<.56*len(col) or abs(xs[0]+xs[-1]-len(col))>.105*len(col):return
    return [int(xs[0]),int(top+t),int(xs[-1]),int(bottom+t)]


def extend_colors(rgb,rect):
    """浅色图上相隔一条车道的着色分区，应同框。排除单个标志和图签。"""
    x,y,X,Y=rect
    h,w=rgb.shape[:2]
    if X-x<.4*w or Y-y>.4*h:return
    mask=(np.ptp(rgb,axis=2)>27)&(rgb.min(2)>108)
    zone=mask[y:Y,x:X].mean()
    if zone<.045:return
    # 同一宽度内要有多条分离色带，且跨幅超过原框一半。
    for axis in (1,3):
        delta=round(.57*(Y-y))
        if axis==1:part=mask[max(0,y-delta):y,x:X][::-1]
        else:part=mask[Y:Y+delta,x:X]
        if not part.size:continue
        indices=np.flatnonzero(part.mean(1)>.065)
        if len(indices)<.12*(Y-y):continue
        profile=part[indices].mean(0)>.3
        loc=np.flatnonzero(profile)
        if nd.label(profile)[1]<4 or not loc.size or np.ptp(loc)<.52*(X-x):continue
        rect[axis]+=int(indices[-1])*(axis-2)
        yl,yr=rect[1::2]
        xs=np.flatnonzero(mask[yl:yr].mean(0)>.085)
        xs=xs[(xs>x-.22*(X-x))&(xs<X+.22*(X-x))]
        if len(xs):
            rect[0]=min(x,int(xs[0]))
            rect[2]=max(X,int(xs[-1]))



def find_plans(im,skew):
    """收集深浅两组墙线连通域及平涂区。按正交长线、交点和空腔复核。"""
    small=im.copy()
    small.thumbnail((1320,1320))
    scale=np.tile(np.divide(im.size,small.size),2)
    rgb=np.asarray(small)
    g=np.asarray(small.convert('L'))
    # 局部对比度可消除图纸底色、大片平涂和大多数水印。
    high=nd.maximum_filter(g,13)
    delta=high-g
    ink=(delta>28)&(g<222)
    dark=(delta>67)&(g<171)
    color=(np.ptp(rgb,axis=2)>40)&(g>85)
    boxes=[]
    tables=[]
    def candidates(src,spread,kind):
        lab,_=nd.label(nd.maximum_filter(src,spread),np.ones((3,3)))
        for j,(yy,xx) in enumerate(nd.find_objects(lab),1):
            w,h=xx.stop-xx.start,yy.stop-yy.start
            if w*h<g.size*.032 or min(w,h)<.118*min(g.shape):continue
            group=(lab[yy,xx]==j)&src[yy,xx]
            if kind=='color' and group.mean()<.21:continue
            if kind=='color' and (w>.96*g.shape[1] or h>.96*g.shape[0]):continue
            if kind!='color':
                # 外图框常只连着底栏。排除中部空、仅一圈线的框。
                if group[h//6:-h//6,w//6:-w//6].mean()<.001 and w*h>.72*g.size:continue
            v,u=np.where(group)
            box=[xx.start+int(u.min()),yy.start+int(v.min()),xx.start+int(u.max()),yy.start+int(v.max())]
            fraction=group.sum()/max(1,src[yy,xx].sum())
            boxes.append((box,kind,fraction))
    candidates(dark,3,'dark')
    candidates((delta>99)&(g<128),5,'strong')
    candidates(ink,3,'line')
    candidates(ink,9,'linked')
    if color.mean()>.02:candidates(color,13,'color')
    # 大块深灰页眉页脚包着的浅底营销图。
    if (g.std(axis=1)<4).mean()>.17 and (g<180).mean()>.36:
        panel=panel_bounds(g)
        if panel:
            outer=np.rint(np.multiply(panel,scale)).astype(int).tolist()
            return [(outer,0.,outer.copy())],[]
        bright=g>185
        for rows,cols in nd.find_objects(nd.label(nd.maximum_filter(bright,11))[0]):
            if (rows.stop-rows.start)*(cols.stop-cols.start)<g.size*.16:continue
            if bright[rows,cols].mean()>.42:
                boxes.insert(0,([cols.start,rows.start,cols.stop-1,rows.stop-1],'panel',1.))
    # 扫描图的整圈细页框与内墙断开时，联合框内彼此相交的深色分区。
    for box,kind,fraction in list(boxes):
        x,y,X,Y=box
        if kind!='dark':continue
        nested=[]
        for (l,t,r,b),k,f in boxes:
            if k=='dark' and max(l,x)<min(r,X) and max(t,y)<min(b,Y) and min(X-x,r-l)>.42*max(X-x,r-l):
                nested.append([l,t,r,b])
        if len(nested)>=3:
            ll,tt=np.min(nested,0)[:2]
            rr,bb=np.max(nested,0)[2:]
            if (rr-ll)*(bb-tt)<.68*g.size:
                boxes.insert(0,([int(ll),int(tt),int(rr),int(bb)],'united',1.))
    if not boxes:return [],[]
    # 只用墙线估转角，标题和纸边不参与计分。
    wall=np.where(ink,g,255).astype('uint8')
    angle=skew(wall)
    if angle:
        def rotate(a):
            return np.asarray(Image.fromarray(a).rotate(angle,resample=Image.Resampling.NEAREST))
        ink,dark=map(rotate,(ink,dark))
    rot=np.deg2rad(angle)
    center=np.asarray(small.size)/2
    mat=np.array([[np.cos(rot),-np.sin(rot)],[np.sin(rot),np.cos(rot)]])
    def transform(box,m):
        x,y,X,Y=box
        xy=(np.array([[x,y],[x,Y],[X,y],[X,Y]])-center)@m+center
        return np.rint(np.clip([*xy.min(0),*xy.max(0)],0,np.tile(small.size,2)-1)).astype(int).tolist()
    def runs(a):
        # 压低正文、图签和照片。至少要能找到两组相交的墙。
        a=nd.maximum_filter1d(a,3,axis=0)
        a=nd.minimum_filter1d(nd.maximum_filter1d(a,5),5)
        return nd.maximum_filter1d(nd.minimum_filter1d(a,19),19)
    hx,vy=runs(ink),runs(ink.T).T
    result=[]
    seen=[]
    for raw,kind,fraction in boxes:
        box=transform(raw,mat)
        if any(max(abs(np.subtract(b,box)))<5 for b in seen):continue
        seen.append(box)
        x,y,X,Y=box
        if X-x<4 or Y-y<4:continue
        weights=(hx[y:Y+1,x:X+1].astype(float)+vy[y:Y+1,x:X+1])*(1+dark[y:Y+1,x:X+1])
        if weights.mean()<.008:continue
        # 找外侧有足够连续墨线的墙束，去掉通过尺寸延线接上的标注。
        refined=box.copy()
        for axis,s in enumerate((weights.T,weights)):
            profile=s.sum(1)/s.shape[1]
            good=np.flatnonzero(profile>max(.12,profile.max()*.12))
            if len(good)<2:continue
            for k,offset in ((axis,good[0]),(axis+2,good[-1]-len(profile)+1)):
                if abs(offset)<.16*len(profile) and kind!='color':refined[k]+=int(offset)
        x,y,X,Y=refined
        w,h=X-x+1,Y-y+1
        patch=ink[y:Y+1,x:X+1]
        horizontal,vertical=hx[y:Y+1,x:X+1],vy[y:Y+1,x:X+1]
        smooth=(delta[y:Y+1,x:X+1]<9).mean()
        if kind!='panel' and (patch.mean()>.38 or min(horizontal.mean(),vertical.mean())<.001 or smooth<.22):continue
        cross=horizontal&vertical
        _,junctions=nd.label(cross)
        if junctions<5 and not (junctions>=3 and patch.mean()<.10):continue
        # 表格横纵线贯穿全幅，平面中的轴网不能把整张图判成表格。
        full=[]
        for a in (horizontal,vertical.T):
            _,n=nd.label(a.mean(1)>.82)
            full.append(n)
        if kind!='panel' and max(full)>=8 and min(full)>=4 and junctions<1.75*np.prod(full) and color[y:Y+1,x:X+1].mean()<.15:
            tables.append(np.rint(np.multiply(raw,scale)).astype(int).tolist())
            continue
        # 孤立矩形包围着大幅内图且四周无墙时，优先内图。
        edge=[]
        for a in (cross,cross.T):
            n=max(2,round(len(a)*.13))
            edge.extend([nd.label(q)[1] for q in (a[:n],a[-n:])])
        score=(w*h)**.55*(min(junctions,80)**.35)*(.55+.45*min(1,min(edge)/3))
        score*=.50+.50*min(1,(horizontal.mean()+vertical.mean())/.09)
        # 图框、广告和大面积摄影纹理。
        if patch.mean()>.18:score*=.18/patch.mean()
        if kind=='color':score*=1.25
        if kind=='united':score*=1.45
        if kind=='panel':score*=2.5
        if kind=='dark':score*=1.12
        score*=.28+.72*fraction**.55
        if (x<.02*g.shape[1] or X>.98*g.shape[1] or y<.02*g.shape[0] or Y>.98*g.shape[0]):score*=.55
        if kind=='linked':score*=.63
        if w*h>.74*g.size:score*=.28
        if w*h>.85*g.size and min(edge)<5:continue
        if min(w,h)/max(w,h)<.17:score*=.35
        if kind!='panel' and patch.mean()>.12 and (g[y:Y+1,x:X+1]<165).mean()>.45 and smooth<.36:continue
        # 营销图整幅照片色阶连续，几乎没有空白。
        if kind!='panel' and (g[y:Y+1,x:X+1]>232).mean()<.08 and patch.mean()>.12 and smooth<.44:continue
        if w*h<.09*g.size:score*=.55
        if min(w,h)/max(w,h)<.16:continue
        result.append((score,refined,raw))
    selected=[]
    for score,box,raw in sorted(result,reverse=True):
        x,y,X,Y=box
        if selected and (score<selected[0][0]*.36 or (X-x)*(Y-y)<.27*max((r-l)*(b-t) for _,(l,t,r,b) in selected) or any(
                max(0,min(X,r)-max(x,l))*max(0,min(Y,b)-max(y,t))>.12*min((X-x)*(Y-y),(r-l)*(b-t))
                for _,(l,t,r,b) in selected)):continue
        selected.append((score,box))
    plans=[]
    for score,box in selected:
        # 给 emit 的 source 仍用原图像素。单独保存已转正的紧框，避免旋转两次扩大。
        if not angle and len(selected)==1:extend_colors(rgb,box)
        source=np.rint(np.multiply(transform(box,mat.T),scale)).astype(int).tolist()
        flat=np.rint(np.multiply(box,scale)).astype(int).tolist()
        plans.append((source,angle,flat))
    return plans,tables


def wall_bounds(gray,box):
    """细尺寸链或空白页边之外有一条更厚、更连续的墙。"""
    x,y,X,Y=box
    crop=gray[y:Y,x:X]
    result=list(box)
    for axis,img in enumerate((crop.T,crop)):
        # 不对大块着色区、灰底广告条做黑白线宽判断。
        band=round(.155*len(img))
        if band<10:continue
        for i,edge in enumerate((img[:band],img[::-1][:band])):
            strength=(edge<165).mean(1)
            if strength.mean()>.22:continue
            groups=nd.find_objects(nd.label(strength>.36)[0])
            walls=[s for s, in groups if strength[s].max()>.58 and
                   max(4,.003*len(img))<=s.stop-s.start<.025*len(img)]
            if not walls:continue
            best=max(walls,key=lambda s:(s.stop-s.start)*strength[s].mean())
            center=(best.stop+best.start)//2
            if center<.025*len(img):continue
            if any(s.start<best.start and (s.stop-s.start)>.61*(best.stop-best.start) for s, in groups):continue
            if strength[:best.start].mean()>.16:continue
            result[axis+2*i]+=center*(1-2*i)
    return result


def margin_frame(gray,box):
    """灰纸边的多数像素仍是同一底色；少量水印不应让它成为建筑。

    只提出四条内侧墙线均可见的候选。还须在框外看到足够宽的同色
    纸边，避免把实心墙、房间平涂或窄尺寸线当成页边。
    """
    result=list(box)
    background=False
    for axis,img in enumerate((gray.T,gray)):
        lo,hi=box[axis::2]
        patch=img[lo:hi+1,box[1-axis]:box[3-axis]+1]
        q=np.percentile(patch,[20,50,70],axis=1)
        flat=(q[1]>65)&(q[1]<190)&(q[2]-q[0]<18)
        for side,profile in ((axis,flat),(axis+2,flat[::-1])):
            ids=np.flatnonzero(~profile)
            count=int(ids[0]) if len(ids) else len(profile)
            if count<1 or count>.12*len(profile):continue
            if np.median(q[1,round(.15*len(profile)):round(.85*len(profile))])<195:continue
            result[side]+=count*(1 if side<2 else -1)
            pad=round(.08*len(profile))
            outside=img[max(0,lo-pad):lo] if side<2 else img[hi+1:hi+1+pad]
            outside=outside[:,box[1-axis]:box[3-axis]]
            if len(outside)>=.04*len(profile):
                tone=np.median(q[1,:count] if side<2 else q[1,-count:])
                if (abs(outside.astype(float)-tone)<15).mean()>.78:background=True
    if not background:return None
    # 白纸边也不是墙。边界必须有贯通深线，不能仅停在底色过渡上。
    for axis,img in enumerate((gray.T,gray)):
        lo,hi=result[axis::2]
        patch=img[lo:hi+1,result[1-axis]:result[3-axis]+1]
        strength=(patch<165).mean(1)
        for side,profile in ((axis,strength),(axis+2,strength[::-1])):
            band=profile[:max(4,round(.045*len(profile)))]
            ids=np.flatnonzero(band>.48)
            if not len(ids):return result,'灰页边内侧缺连续墙线，请核四边'
            count=int(ids[band[ids].argmax()])
            result[side]+=count*(1 if side<2 else -1)
    return result,''


def column_frame(gray,box):
    """查框外延续的柱列。贯通细线旁须有多处加粗柱头；尺寸线独自不算。

    一次只接一边。相邻多图或多边同时吻合时交复核，不把整页并进来。
    """
    proposals=[]
    for axis,img in enumerate((gray.T,gray)):
        lo,hi=box[axis::2]
        span=hi-lo
        low,high=max(0,round(lo-.6*span)),min(len(img),round(hi+.6*span))
        patch=img[low:high,box[1-axis]:box[3-axis]]
        strength=(patch<185).mean(1)
        for s, in nd.find_objects(nd.label(strength>.68)[0]):
            pos=low+s.start+int(strength[s].argmax())
            side=axis if pos<lo-.06*span else axis+2 if pos>hi+.06*span else None
            if side is None:continue
            width=max(3,round(.018*span))
            band=img[max(0,pos-width):pos+width+1,box[1-axis]:box[3-axis]]<135
            thick=nd.minimum_filter1d(band,7,axis=0).any(0)
            groups=[r for r, in nd.find_objects(nd.label(thick)[0]) if r.stop-r.start>=5]
            centers=np.array([(r.start+r.stop)/2 for r in groups])
            if len(centers)<3 or np.ptp(centers)<.65*band.shape[1]:continue
            if any(r.stop-r.start>.08*band.shape[1] for r in groups):continue
            proposal=list(box)
            proposal[side]=pos
            proposals.append(proposal)
    if not proposals:return None
    reason='框外多处边线和柱状笔画，范围不唯一，请核相邻图及尺寸链'
    if len(proposals)!=1:return proposals[0],reason
    result=proposals[0]
    side=next(i for i in range(4) if result[i]!=box[i])
    if abs(result[side]-box[side])<.12*(box[side%2+2]-box[side%2]):return result,reason
    return result,''

