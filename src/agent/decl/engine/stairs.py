"""从平面图上认楼梯：先找等距踏步，再长到四周的墙，给出整间梯间。"""
import numpy as np
from scipy import ndimage as ndi

NEAR,FAR=.19,.305   # 踏步宽，米
SCALE=30            # 每米像素，够看清踏步又不慢


def texture(gray,ppm):
    """沿一个方向抹平后，另一方向是否按踏步宽重复。返回两个方向的强度图。"""
    result=[]
    for axis in (0,1):
        dark=255.-(gray if axis==0 else gray.T)
        rows=ndi.uniform_filter1d(dark,max(3,round(.5*ppm)),axis=1)
        rows=rows-ndi.uniform_filter1d(rows,max(3,round(.56*ppm)),axis=0)
        size=max(5,round(1.25*ppm))
        energy=ndi.uniform_filter1d(rows*rows,size,axis=0)+1e-6
        best=np.full(rows.shape,-1.)
        for k in range(max(3,int(NEAR*ppm)),int(np.ceil((FAR+.035)*ppm))+1):
            same=ndi.uniform_filter1d(rows*np.roll(rows,k,0),size,axis=0)/energy
            half=sum(ndi.uniform_filter1d(rows*np.roll(rows,v,0),size,axis=0) for v in (k//2,(k+1)//2))/energy/2
            best=np.maximum(best,np.where(half<-.1,same,-1.))
        best=np.where(energy>49,best,-1.)
        result.append(best if axis==0 else best.T)
    return result


def count(gray,box,axis,ppm):
    """逐条看，等距、连得上、中间留白的线才算踏步。返回条数、步距、起止。"""
    x,y,X,Y=box
    g=gray
    if axis:g,x,y,X,Y=gray.T,y,x,Y,X
    pad=round(.45*ppm)
    top,bottom=max(0,y-pad),min(len(g),Y+pad)
    width=round(.62*ppm)
    best=(0,0,None)
    for a in range(x,max(x+1,X-width+1),max(2,width//4)):
        part=g[top:bottom,a:a+width].astype(float)
        if part.shape[0]<8 or part.shape[1]<5:continue
        light=ndi.maximum_filter1d(np.percentile(part,75,axis=1),max(3,round(.33*ppm)))
        depth=light[:,None]-part
        strong=np.percentile(depth,97)
        if strong<28:continue
        cover=(ndi.maximum_filter(depth,(3,3))>max(20,.38*strong)).mean(1)
        tone=depth.mean(1)
        lines=[]
        for i in range(1,len(tone)-1):
            if cover[i]<=.8 or tone[i]<tone[i-1] or tone[i]<=tone[i+1]:continue
            if lines and i-lines[-1]<.12*ppm:
                if tone[i]>tone[lines[-1]]:lines[-1]=i
            else:lines.append(i)
        run=lines[:1]
        runs=[]
        for i,j in zip(lines,lines[1:]):
            step=np.mean(np.diff(run)) if len(run)>1 else j-i
            if (NEAR*ppm-1<=j-i<=.36*ppm+1 and abs(j-i-step)<=max(1.5,.22*step)
                    and tone[i:j+1].min()<.62*min(tone[i],tone[j])):run.append(j)
            else:
                runs.append(run)
                run=[j]
        for run in [*runs,run]:
            if len(run)>best[0]:
                best=(len(run),np.mean(np.diff(run))/ppm if len(run)>1 else 0,(top+run[0],top+run[-1]))
    return best


def flights(gray,ppm):
    result=[]
    for axis,score in enumerate(texture(gray,ppm)):
        a,b=max(3,round(.45*ppm)),max(3,round(.35*ppm))
        mask=ndi.binary_opening(score>.45,np.ones((a,b) if axis==0 else (b,a)))
        size=round(.3*ppm)
        mask=ndi.binary_closing(np.pad(mask,size+2),np.ones((size,size)))[size+2:-size-2,size+2:-size-2]
        labels,_=ndi.label(mask)
        for i,(ys,xs) in enumerate(ndi.find_objects(labels),1):
            h,w=(ys.stop-ys.start)/ppm,(xs.stop-xs.start)/ppm
            along,across=(w,h) if axis==0 else (h,w)
            area=(labels[ys,xs]==i).sum()/ppm**2
            if not .6<=along<=5 or not .9<=across<=7 or area<max(.9,.6*h*w):continue
            box=(xs.start,ys.start,xs.stop,ys.stop)
            n,step,ends=count(gray,box,axis,ppm)
            if n>=5 and NEAR<=step<=FAR:
                x,y,X,Y=box
                result.append(((x,ends[0],X,ends[1]) if axis==0 else (ends[0],y,ends[1],Y),axis,n,step))
    return result


def enclose(gray,ppm,flight):
    """从一跑踏步出发，并上旁边那一跑，再长到平台尽头和两侧的墙。"""
    (x,y,X,Y),axis,n,step=flight
    g=gray.astype(float)
    if axis:g,x,y,X,Y=g.T,y,x,Y,X
    H,W=g.shape
    x,y,X,Y=map(int,(x,y,X,Y))
    depth=ndi.maximum_filter(g,max(5,round(.6*ppm)))-g
    depth=np.clip(depth/max(np.percentile(depth[y:Y+1,x:X+1],96),25),0,1)
    lo,hi=max(0,int(x-3.4*ppm)),min(W,int(X+3.4*ppm))
    band=ndi.uniform_filter1d(depth[max(0,y-1):Y+2,lo:hi],max(3,round(.12*ppm)),axis=1)
    wave=np.exp(-2j*np.pi*np.arange(len(band))/(step*ppm))
    def beat(part):return abs((part*wave[:,None]).sum(0))/np.maximum(part.sum(0),.12*len(part))
    on=beat(band)>.33
    gap=round(.5*ppm)
    l,r=max(0,x-lo),min(hi-lo-1,X-lo)
    for _ in range(12):
        near=np.flatnonzero(on[max(0,l-gap):l])
        if not len(near) or r-l>4.4*ppm:break
        l=max(0,l-gap)+near[0]
    for _ in range(12):
        near=np.flatnonzero(on[r+1:r+1+gap])
        if not len(near) or r-l>4.4*ppm:break
        r+=1+near[-1]
    if r-l<1.95*ppm:
        # 另一跑常被箭头和折断线打花，按整条带子再听一次节拍。
        size=r-l
        found=[]
        for side in (-1,1):
            for shift in np.arange(0,.55,.1):
                a=l-round(shift*ppm)-size if side<0 else r+round(shift*ppm)
                if a<0 or a+size>band.shape[1]:continue
                found.append((beat(band[:,a:a+size].mean(1,keepdims=True))[0],a))
        if found and max(found)[0]>.17:
            a=max(found)[1]
            l,r=min(l,a),max(r,a+size)
    L,R=lo+l,lo+r
    ink=ndi.maximum_filter(depth,(3,3))>.45
    def end(start,side):
        inset=round(.12*(R-L))
        for d in range(int(.5*ppm),int(2.7*ppm)):
            t=start+side*d
            if not 1<=t<H-1:return t-side,1
            if ink[t,L+inset:R-inset].mean()>.78:return t,1
        return start+side*int(1.15*ppm),0
    top,a=end(y,-1)
    bottom,b=end(Y,1)
    def edge(start,side):
        inset=round(.1*(bottom-top))
        best=None
        for d in range(-int(.15*ppm),int(.55*ppm)):
            t=start+side*d
            if not 1<=t<W-1:return min(max(t,0),W-1)
            v=ink[max(0,top)+inset:bottom-inset,t].mean()
            if v>.62 and (best is None or v>best[0]+.05):best=(v,t)
        return best[1] if best else start
    L,R=edge(L,-1),edge(R,1)
    box=(L,top,R,bottom) if axis==0 else (top,L,bottom,R)
    return box,(R-L)/ppm,(bottom-top)/ppm,a+b


def wells(image,ppm):
    """返回每间梯间在图上的框 (x,y,X,Y)，像素。"""
    k=min(1,SCALE/ppm)
    if ppm<11:return []
    if k<.93:
        from PIL import Image
        image=image.resize((max(1,round(image.width*k)),max(1,round(image.height*k))),Image.Resampling.BOX)
    else:k=1
    gray=np.asarray(image.convert('L')).astype(float)
    ppm*=k
    rows=[]
    for f in flights(gray,ppm):
        box,w,h,walls=enclose(gray,ppm,f)
        # 只认出一跑的窄梯间，要有一整跑的踏步数，免得把厕所隔间当楼梯。
        if .85<=w<=5.2 and 2<=h<=9 and w*h<=34 and (w>1.9 or f[2]>=8):rows.append([box,walls,f[2]])
    rows.sort(key=lambda r:(-r[1],-r[2]))
    kept=[]
    for box,walls,n in rows:
        for v in kept:
            c=v[0]
            common=max(0,min(box[2],c[2])-max(box[0],c[0]))*max(0,min(box[3],c[3])-max(box[1],c[1]))
            small=min((box[2]-box[0])*(box[3]-box[1]),(c[2]-c[0])*(c[3]-c[1]))
            if common>.3*small:
                whole=(min(box[0],c[0]),min(box[1],c[1]),max(box[2],c[2]),max(box[3],c[3]))
                if (whole[2]-whole[0])*(whole[3]-whole[1])<=30*ppm**2 and walls==v[1]==2:v[0]=whole
                break
        else:kept.append([box,walls,n])
    return [tuple(float(t)/k for t in box) for box,_,_ in kept]
