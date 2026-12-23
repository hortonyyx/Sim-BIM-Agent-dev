"""逐段外墙的正射贴图。横轴沿墙，方向与该面楼轴的正方向相同。"""
from collections import defaultdict
import math
import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage as nd
from scipy.signal import find_peaks
from holes import _box, _runs, _width
from regular import overlap, center, smooth_runs


def planes(sections):
    """合并相邻截面的共面墙，保留每个高度上实际存在的区间。"""
    edges=[]
    for section in sections:
        lo,hi=section['z']
        for p in section['polygons']:
            ring=p['outer']
            sign=1 if sum(a[0]*b[1]-a[1]*b[0] for a,b in zip(ring,ring[1:]+ring[:1]))>0 else -1
            for a,b in zip(ring,ring[1:]+ring[:1]):
                length=math.dist(a,b)
                if length<3:continue
                dx,dy=[sign*(v-u)/length for u,v in zip(a,b)]
                side=('E' if dy>0 else 'W') if abs(dy)>abs(dx) else ('S' if dx>0 else 'N')
                j=int(side in 'EW')
                if a[j]>b[j]:a,b=b,a
                edges.append((length*(hi-lo),side,j,a,b,lo,hi))
    groups=defaultdict(list)
    for _,s,j,a,b,lo,hi in sorted(edges,reverse=True):
        slope=(b[1-j]-a[1-j])/(b[j]-a[j])
        for f in groups[s]:
            if abs(f['slope']-slope)>.065:continue
            if min(b[j],f['end'])-max(a[j],f['start'])<-.15:continue
            if max(abs(v[1-j]-f['base']-f['slope']*v[j]) for v in (a,b))>.32:continue
            break
        else:
            f=dict(side=s,start=a[j],end=b[j],slope=slope,base=a[1-j]-slope*a[j],pieces=[])
            groups[s].append(f)
        f['start']=min(f['start'],a[j])
        f['end']=max(f['end'],b[j])
        f['pieces'].append((lo,hi,a[j],b[j]))
    for s,faces in groups.items():
        j=int(s in 'EW')
        for i,f in enumerate(faces,1):
            f['id']=s+'x'+str(i)
            f['wall']=[[x,round(f['base']+f['slope']*x,4)][::1-2*j] for x in (f['start'],f['end'])]
            f['z']=[min(a for a,*_ in f['pieces']),max(b for _,b,*_ in f['pieces'])]
            yield f


def render(mesh,pack,scale=9):
    """只光栅化本墙附近的三角形，不让前塔或对面墙遮住退入的折面。"""
    from src.agent.geometry.mesh_observation import _apply_linear_rgb_factor
    frame=pack['mesh_frame']
    parts=[]
    for part,pts,_ in mesh._operation_parts(frame['yaw_degrees'],None)[0]:
        xyz=pts[part.faces]+frame['translation_m']
        norm=np.cross(xyz[:,1]-xyz[:,0],xyz[:,2]-xyz[:,0])
        good=abs(norm[:,2])<.45*np.linalg.norm(norm,axis=1)
        if not good.any():continue
        xyz=xyz[good]
        lut=_apply_linear_rgb_factor(np.repeat(np.arange(256)[:,None],3,axis=1),part.base_color_factor)
        parts.append((xyz,xyz.min(1),xyz.max(1),part.uv[part.faces[good]],np.asarray(part.texture),lut,part.alpha_mode))
    return [(f,rectify(f,parts,scale),scale) for f in planes(pack['outlines'])]


def rectify(f,parts,s):
    a,b=np.array(f['wall'])
    z,Z=f['z']
    length=math.dist(a,b)
    tangent=(b-a)/length
    normal=tangent[::-1]*[1,-1]
    size=(max(1,round((Z-z)*s)),max(1,round(length*s)))
    rgb=np.full((*size,3),128,'uint8')
    depth=np.full(size,np.inf,'f')
    low=np.r_[np.minimum(a,b)-.5,z]
    high=np.r_[np.maximum(a,b)+.5,Z]
    for xyz,lo,hi,uv,tex,lut,mode in parts:
        ids=np.flatnonzero(((lo<high)&(hi>low)).all(1))
        if not ids.size:continue
        local=xyz[ids,:,:2]-a
        dist=local@normal
        near=(abs(dist).min(1)<.42)&(np.ptp(dist,axis=1)<.85)
        for index in np.flatnonzero(near):
            i=ids[index]
            x=(local[index]@tangent)*s-.5
            y=(xyz[i,:,2]-z)*s-.5
            l,r=max(0,math.ceil(min(x))),min(size[1],math.floor(max(x))+1)
            u,v=max(0,math.ceil(min(y))),min(size[0],math.floor(max(y))+1)
            if r<=l or v<=u:continue
            x0,x1=x[:2]-x[2]
            y0,y1=y[:2]-y[2]
            den=x0*y1-x1*y0
            if abs(den)<1e-8:continue
            dx=np.arange(l,r)-x[2]
            dy=np.arange(u,v)[:,None]-y[2]
            p=(dx*y1-dy*x1)/den
            q=(dy*x0-dx*y0)/den
            rem=1-p-q
            d=abs(p*dist[index,0]+q*dist[index,1]+rem*dist[index,2])
            take=(p>=-1e-7)&(q>=-1e-7)&(rem>=-1e-7)&(d<depth[u:v,l:r])&(d<.46)
            if not take.any():continue
            coords=p[take,None]*uv[i,0]+q[take,None]*uv[i,1]+rem[take,None]*uv[i,2]
            tx=((coords[:,0]%1)*tex.shape[1]).astype(int)%tex.shape[1]
            ty=(((1-coords[:,1])%1)*tex.shape[0]).astype(int)%tex.shape[0]
            samples=tex[ty,tx]
            if mode=='BLEND' and samples.shape[1]>3:
                live=samples[:,3]>0
                take[take]=live
                samples=samples[live]
            rgb[u:v,l:r][take]=lut[samples[:,:3],[0,1,2]]
            depth[u:v,l:r][take]=d[take]
    valid=np.zeros(size,bool)
    factor=length*s/(f['end']-f['start'])
    for lo,hi,x,X in f['pieces']:
        valid[round((lo-z)*s):round((hi-z)*s),round((x-f['start'])*factor):round((X-f['start'])*factor)]=True
    rgb[~valid]=128
    return rgb


def atlas(root,strips,groups):
    """各墙段按实长展开，标签旁标 Z 范围，墙号与 rows 共用。"""
    tiles=[]
    for f,rgb,s in strips:
        im=Image.fromarray(rgb[::-1])
        draw=ImageDraw.Draw(im)
        for b in groups.get(f['id'],[]):
            x,X=[(v-f['start'])*im.width/(f['end']-f['start']) for v in b['x']]
            u,v=[im.height-(h-f['z'][0])*s for h in b['z'][::-1]]
            color='#00ffff' if b['kind']=='curtain' else '#ff6644' if b['kind']=='opening' else '#ffe441'
            draw.rectangle((x,u,X,v),outline=color,width=2)
        im.paste((128,128,128),mask=Image.fromarray(np.all(rgb[::-1]==128,2)))
        im.thumbnail((900,760))
        tile=Image.new('RGB',(max(116,im.width)+8,im.height+36),'white')
        tile.paste(im,(4,33))
        label=ImageDraw.Draw(tile)
        label.text((4,0),f['id']+('~' if any(b.get('inferred') for b in groups.get(f['id'],[])) else ''),fill='#00416a',font_size=16)
        label.text((4,17),'Z %g-%g'%tuple(round(t,1) for t in f['z']),fill='#00416a',font_size=12)
        tiles.append(tile)
    files=[]
    x=y=h=0
    def save():
        file='facets-'+str(len(files)+1)+'.jpg'
        sheet.crop((0,0,sheet.width,y+h)).save(root/file,quality=92)
        files.append(file)
    for tile in sorted(tiles,key=lambda im:-im.height):
        if x+tile.width>1570:x,y,h=0,y+h,0
        if y+tile.height>1580:
            save()
            x=y=h=0
        if not (x or y):sheet=Image.new('RGB',(1580,1580),'white')
        sheet.paste(tile,(x,y))
        x+=tile.width
        h=max(h,tile.height)
    if h:save()
    return files

def inherited(f,rgb,s,rows):
    """把主面测量裁到本墙。保留原编号，使原来的 use / drop 仍能控制该排。"""
    z,Z=f['z']
    start,end=f['start'],f['end']
    scale=rgb.shape[1]/(end-start)
    valid=np.any(rgb!=128,2)
    for r in rows:
        if f['side']!=r['side'] or r.get('default')=='none':continue
        for b in r['boxes']:
            if 'wall_plane' in b:
                m,c=b['wall_plane']
                mid=(max(start,b['x'][0])+min(end,b['x'][1]))/2
                if abs(m-f['slope'])>.065 or abs(m*mid+c-f['slope']*mid-f['base'])>.45:continue
            l,t=max(start,b['x'][0]),min(end,b['x'][1])
            a,h=max(z,b['z'][0]),min(Z,b['z'][1])
            if t-l<.22 or h-a<.3:continue
            if b['kind']=='opening' and a-b['z'][0]>.7:continue
            image=valid[round((a-z)*s):round((h-z)*s),round((l-start)*scale):round((t-start)*scale)]
            if not image.size or image.mean()<.18:continue
            yield dict(b,x=[l,t],z=[a,h],parent=r['id'])


def courses(rows):
    """跨面取实测的层距和相位，不以本面反光作为排数上限。"""
    for r in rows:
        if r['kind']!='band' or r.get('default')=='none':continue
        zs=sorted({center(b['z']) for b in r['boxes'] if _width(b)>4})
        if len(zs)<4:continue
        step=np.median(np.diff(zs))
        if not 2.45<step<5.6:continue
        for run in np.split(zs,np.flatnonzero(abs(np.diff(zs)-step)>.24*step)+1):
            if len(run)<4:continue
            h=np.median([np.ptp(b['z']) for b in r['boxes'] if center(b['z']) in run])
            yield run,step,h


def single_rows(f,rgb,s,street):
    """Short recessed walls are measured from their own texture without a floor grid."""
    import regions
    valid=np.any(rgb!=128,2)
    info=dict(rgb=rgb,g=rgb.mean(2,dtype='f'),valid=valid,scale=s,street=street-f['z'][0])
    domain=dict(x=[0,rgb.shape[1]],z=[0,rgb.shape[0]],mask=valid,
                plane=[f['slope'],f['base']],edge_wall=True)
    scale=(f['end']-f['start'])*s/rgb.shape[1]
    measured=regions.measure(f['side'],info,domain)
    for pane in measured:
        if not regions.new_support(info,pane,measured,edge_wall=True):continue
        yield dict(pane,x=[round(f['start']+x*scale,3) for x in pane['x']],
                   z=[round(f['z'][0]+z,3) for z in pane['z']])


def local_bands(f,rgb,s,templates,lintel):
    """沿本墙法向量窗带。跨面参考仍需本面有重复的明暗或冷暖变化。"""
    z,Z=f['z']
    valid=np.any(rgb!=128,2)
    if Z-z<7 or valid.mean()<.09:return []
    minimum=2 if Z-z<12 and valid.mean()>.5 else 3
    g=rgb.mean(2,dtype='f')
    color=rgb[:,:,2].astype('f')-rgb[:,:,0]
    signal=g-.52*color
    w=g.shape[1]
    # 归一化本墙有效像素，避免灰色缺口本身产生一排窗。
    def profile(values):
        live=valid.sum(1)
        means=(values*valid).sum(1)/np.maximum(1,live)
        good=np.flatnonzero(live>0)
        return np.interp(np.arange(len(live)),good,means[good])
    line=profile(signal)
    y=nd.gaussian_filter1d(line,.12*s)
    peaks,props=find_peaks(-y,prominence=5,width=(.48*s,2.7*s),distance=2.25*s)
    centers=z+(props['left_ips']+props['right_ips']+1)/(2*s)
    own=[]
    if len(centers)>=minimum:
        for d in np.unique(np.round(np.diff(centers),1)):
            if not 2.55<d<5.15:continue
            for seq in np.split(np.arange(len(centers)),np.flatnonzero(abs(np.diff(centers)-d)>.16*d)+1):
                if len(seq)>=minimum:
                    own.append((centers[seq],d,np.median(props['widths'][seq])/s))
    # 暗墙上玻璃反而比墙亮，色差的局部峰可佐证这种反相窗。
    cool=nd.gaussian_filter1d(profile(color),.12*s)
    p,props=find_peaks(cool,prominence=4.5,width=(.45*s,2.65*s),distance=2.3*s)
    zs=z+(props['left_ips']+props['right_ips']+1)/(2*s)
    if len(zs)>=minimum and np.median(props['prominences'])>=6:
        d=np.median(np.diff(zs))
        if 2.5<d<5 and np.all(abs(np.diff(zs)-d)<.24*d):
            own.append((zs,d,np.median(props['widths'])/s))
    mixed=[]
    if minimum==2 and not own:
        # Tint can reverse between neighboring panes (for example a blind or a
        # reflection). Independently bounded colour peaks still locate the rows.
        candidates=[]
        for sign in (-1,1):
            _,q=find_peaks(sign*cool,prominence=12,width=(.6*s,2.7*s),distance=2.25*s)
            candidates.extend(zip(z+(q['left_ips']+q['right_ips']+1)/(2*s),q['widths']/s))
        candidates.sort()
        if len(candidates)==2:
            zs,hs=np.array(candidates).T
            d=zs[1]-zs[0]
            if 2.5<d<5:mixed.append((zs,d,np.median(hs)))
    bright=[]
    light=nd.gaussian_filter1d(profile(g),.12*s)
    _,q=find_peaks(light,prominence=12,width=(.6*s,2.7*s),distance=2.25*s)
    zs=z+(q['left_ips']+q['right_ips']+1)/(2*s)
    if len(zs)>=minimum:
        d=np.median(np.diff(zs))
        if 2.5<d<5:
            for seq in np.split(np.arange(len(zs)),np.flatnonzero(abs(np.diff(zs)-d)>.24*d)+1):
                if len(seq)>=minimum:bright.append((zs[seq],d,np.median(q['widths'][seq])/s))
    best=(0,[])
    for index,(c,d,h) in enumerate([*templates,*own,*mixed,*bright]):
        c=c[(c>=max(z+.1,lintel+.4))&(c<Z-.15)]
        if len(c)<minimum or len(c)<best[0]*.58:continue
        h=np.clip(h,.29*d,.59*d)
        ids=(c-z)*s
        # 退台将窗带切在边缘时，只在本排高度内将采样点移到实有贴图上。
        missing=valid.mean(1)<.1
        if missing.any():
            for i,row in enumerate(ids):
                if not missing[min(len(g)-1,int(row))]:continue
                low=max(0,round(row-.65*h*s))
                high=min(len(g),round(row+.65*h*s))
                hit=np.flatnonzero(~missing[low:high])
                if len(hit)>.36*h*s:ids[i]=low+np.mean(hit)+.5
        half=round(.44*d*s)
        def sample(offset):
            return np.rint(ids[:,None]+offset+np.arange(-round(.09*d*s),round(.09*d*s)+1)-.5).astype(int).clip(0,len(g)-1)
        a,m,b=sample(-half),sample(0),sample(half)
        def contrast(array):
            return .5*(array[a].mean(1)+array[b].mean(1))-array[m].mean(1)
        diff=contrast(signal)
        light_panes=index>=len(templates)+len(own)+len(mixed)
        mixed_tint=len(templates)+len(own)<=index<len(templates)+len(own)+len(mixed)
        if light_panes:diff=-diff
        reflected=-contrast(color)
        if mixed_tint:diff=abs(reflected)*2.1
        reverse=not mixed_tint and not light_panes and (reflected.mean(1)>2.3).mean()>.48
        if reverse:diff=np.maximum(diff,reflected*2.1)
        peer=index<len(templates)
        ok=valid[m].mean(1)>.75
        weight=(diff*ok).sum(1)/np.maximum(ok.sum(1),1)
        strong=(weight>5)&(ok.mean(1)>.28)
        shared=peer and len(c)>=8 and np.median(np.abs(diff).mean(1))>9
        if shared:
            # 同楼多面通长横窗，转角反光使局部明暗翻转，保留相位。
            flips=((abs(diff)>7)&ok).sum(1)/np.maximum(ok.sum(1),1)
            shared=(flips>.42).mean()>.64
        if not shared and strong.sum()<max(minimum,.36*len(c)):continue
        if len(c)<6 and np.median(weight)<(5 if reverse else 9):continue
        columns=((diff>5)&ok).sum(0)>.43*np.maximum(2,ok.sum(0))
        spans=smooth_runs(columns,.68*s)
        if not shared and columns.sum()<.35*(ok.any(0)).sum():continue
        if shared or columns.mean()>.64 or len(c)>8 and strong.mean()>.72:
            spans=[(0,w)]
        spans=[(l,r) for l,r in spans if r-l>1.45*s]
        if not spans:continue
        panes=[]
        for i,level in enumerate(z+ids/s):
            if weight[i]<2 and (i==0 or i==len(c)-1) and not shared:continue
            if weight[i]<3 and np.std(g[m[i]])<5:continue
            for l,r in spans:
                rows=smooth_runs(ok[i,l:r],.5*s)
                for p,q in rows:
                    if q-p<1.25*s:continue
                    from regions import foliage
                    if foliage(rgb[m[i],l+p:l+q]):continue
                    if light_panes and np.ptp(np.percentile(g[m[i],l+p:l+q],[10,90]))<12:continue
                    x,X=[f['start']+v*(f['end']-f['start'])/w for v in (l+p,l+q)]
                    pane=_box(f['side'],'band',x,X,max(z,level-h/2),min(Z,level+h/2),.75)
                    if weight[i]<6:pane.update(inferred=True,reason='推断：同列上下及邻面窗带',confidence=.48)
                    panes.append(pane)
        score=(strong.sum()+.25*len(c))*columns.mean()**.25 if not shared else len(c)+.35*strong.sum()
        if not peer and reverse and strong.mean()>=.75:score*=1.3
        if panes and score>best[0]:best=(score,panes)
    return best[1]


def _retained_inherited(f,rgb,s,rows,missing=False):
    """把主面测量裁到本墙。保留原编号，使原来的 use / drop 仍能控制该排。"""
    z,Z=f['z']
    start,end=f['start'],f['end']
    scale=rgb.shape[1]/(end-start)
    valid=np.any(rgb!=128,2)
    for r in rows:
        if f['side']!=r['side'] or r.get('default')=='none':continue
        for b in r['boxes']:
            l,t=max(start,b['x'][0]),min(end,b['x'][1])
            a,h=max(z,b['z'][0]),min(Z,b['z'][1])
            if t-l<.22 or h-a<.3:continue
            if b['kind']=='opening' and a-b['z'][0]>.7:continue
            image=valid[round((a-z)*s):round((h-z)*s),round((l-start)*scale):round((t-start)*scale)]
            if not image.size or (image.mean()<.18)!=missing:continue
            yield dict(b,x=[l,t],z=[a,h],parent=r['id'])


def _retained_bands(f,rgb,s,templates,lintel):
    """沿本墙法向量窗带。跨面参考仍需本面有重复的明暗或冷暖变化。"""
    z,Z=f['z']
    valid=np.any(rgb!=128,2)
    if Z-z<7 or valid.mean()<.09:return []
    g=rgb.mean(2,dtype='f')
    color=rgb[:,:,2].astype('f')-rgb[:,:,0]
    signal=g-.52*color
    w=g.shape[1]
    # 归一化本墙有效像素，避免灰色缺口本身产生一排窗。
    def profile(values):
        live=valid.sum(1)
        means=(values*valid).sum(1)/np.maximum(1,live)
        good=np.flatnonzero(live>0)
        return np.interp(np.arange(len(live)),good,means[good])
    line=profile(signal)
    y=nd.gaussian_filter1d(line,.12*s)
    peaks,props=find_peaks(-y,prominence=5,width=(.48*s,2.7*s),distance=2.25*s)
    centers=z+(props['left_ips']+props['right_ips']+1)/(2*s)
    own=[]
    if len(centers)>=3:
        for d in np.unique(np.round(np.diff(centers),1)):
            if not 2.55<d<5.15:continue
            for seq in np.split(np.arange(len(centers)),np.flatnonzero(abs(np.diff(centers)-d)>.16*d)+1):
                if len(seq)>=3:
                    own.append((centers[seq],d,np.median(props['widths'][seq])/s))
    # 暗墙上玻璃反而比墙亮，色差的局部峰可佐证这种反相窗。
    cool=nd.gaussian_filter1d(profile(color),.12*s)
    p,props=find_peaks(cool,prominence=4.5,width=(.45*s,2.65*s),distance=2.3*s)
    zs=z+(props['left_ips']+props['right_ips']+1)/(2*s)
    if len(zs)>=3 and np.median(props['prominences'])>=6:
        d=np.median(np.diff(zs))
        if 2.5<d<5 and np.all(abs(np.diff(zs)-d)<.24*d):
            own.append((zs,d,np.median(props['widths'])/s))
    best=(0,[])
    for index,(c,d,h) in enumerate([*templates,*own]):
        c=c[(c>=max(z+.1,lintel+.4))&(c<Z-.15)]
        if len(c)<3 or len(c)<best[0]*.58:continue
        h=np.clip(h,.29*d,.59*d)
        ids=(c-z)*s
        # 退台将窗带切在边缘时，只在本排高度内将采样点移到实有贴图上。
        missing=valid.mean(1)<.1
        if missing.any():
            for i,row in enumerate(ids):
                if not missing[min(len(g)-1,int(row))]:continue
                low=max(0,round(row-.65*h*s))
                high=min(len(g),round(row+.65*h*s))
                hit=np.flatnonzero(~missing[low:high])
                if len(hit)>.36*h*s:ids[i]=low+np.mean(hit)+.5
        half=round(.44*d*s)
        def sample(offset):
            return np.rint(ids[:,None]+offset+np.arange(-round(.09*d*s),round(.09*d*s)+1)-.5).astype(int).clip(0,len(g)-1)
        a,m,b=sample(-half),sample(0),sample(half)
        def contrast(array):
            return .5*(array[a].mean(1)+array[b].mean(1))-array[m].mean(1)
        diff=contrast(signal)
        reflected=-contrast(color)
        reverse=(reflected.mean(1)>2.3).mean()>.48
        if reverse:diff=np.maximum(diff,reflected*2.1)
        peer=index<len(templates)
        ok=valid[m].mean(1)>.75
        weight=(diff*ok).sum(1)/np.maximum(ok.sum(1),1)
        strong=(weight>5)&(ok.mean(1)>.28)
        shared=peer and len(c)>=8 and np.median(np.abs(diff).mean(1))>9
        if shared:
            # 同楼多面通长横窗，转角反光使局部明暗翻转，保留相位。
            flips=((abs(diff)>7)&ok).sum(1)/np.maximum(ok.sum(1),1)
            shared=(flips>.42).mean()>.64
        if not shared and strong.sum()<max(3,.36*len(c)):continue
        if len(c)<6 and np.median(weight)<(5 if reverse else 9):continue
        columns=((diff>5)&ok).sum(0)>.43*np.maximum(2,ok.sum(0))
        spans=smooth_runs(columns,.68*s)
        if not shared and columns.sum()<.35*(ok.any(0)).sum():continue
        if shared or columns.mean()>.64 or len(c)>8 and strong.mean()>.72:
            spans=[(0,w)]
        spans=[(l,r) for l,r in spans if r-l>1.45*s]
        if not spans:continue
        panes=[]
        for i,level in enumerate(z+ids/s):
            if weight[i]<2 and (i==0 or i==len(c)-1) and not shared:continue
            if weight[i]<3 and np.std(g[m[i]])<5:continue
            for l,r in spans:
                rows=smooth_runs(ok[i,l:r],.5*s)
                for p,q in rows:
                    if q-p<1.25*s:continue
                    x,X=[f['start']+v*(f['end']-f['start'])/w for v in (l+p,l+q)]
                    pane=_box(f['side'],'band',x,X,max(z,level-h/2),min(Z,level+h/2),.75)
                    if weight[i]<6:pane.update(inferred=True,reason='推断：同列上下及邻面窗带',confidence=.48)
                    panes.append(pane)
        score=(strong.sum()+.25*len(c))*columns.mean()**.25 if not shared else len(c)+.35*strong.sum()
        if not peer and reverse and strong.mean()>=.75:score*=1.3
        if panes and score>best[0]:best=(score,panes)
    return best[1]


def _retained_draft(root,pack,strips,rows):
    """图和编号同源。楼轴坐标用于手写覆盖，实际投放再匹配墙所在的直线。"""
    refs=list(courses(rows))
    groups={}
    output=[]
    # 横向跨度小、退台多时，四面底稿可能没有一致的层距。从有重复证据的墙借相位。
    if not refs and not pack.get('screened'):
        measured=[]
        for f,rgb,s in strips:
            panes=_retained_bands(f,rgb,s,[],pack['lintel'])
            zs=np.array(sorted({center(p['z']) for p in panes}))
            if len(zs)>=4:measured.append((zs,np.median(np.diff(zs)),np.median([np.ptp(p['z']) for p in panes])))
        for zs,d,h in measured:
            votes=[v for v,_,_ in measured if len(v)==len(zs) and np.median(abs(v-zs))<.4]
            if len(votes)>=2 and not any(len(other)==len(zs) and np.median(abs(other-zs))<.4 for other,_,_ in refs):
                refs.append((np.median(votes,axis=0),d,h))
    for f,rgb,s in strips:
        boxes=list(_retained_inherited(f,rgb,s,rows))
        angled=abs(f['slope'])>.045
        valid=np.any(rgb!=128,2)
        glass=sum(_width(b)*np.ptp(b['z']) for b in boxes if b['kind']=='curtain')
        field=rgb.astype('f')
        blue=field[:,:,2]-field[:,:,0]
        fraction=glass/((f['end']-f['start'])*np.ptp(f['z']))
        tint=np.median(blue[valid]) if valid.any() else 0
        reflective=fraction>.32 and (tint>10 or not any(len(v)>5 for v,_,_ in refs) and np.ptp(f['z'])>25)
        if not pack.get('screened') and not reflective and abs(tint)<44:
            local=_retained_bands(f,rgb,s,refs,pack['lintel'])
            old=[b for b in boxes if b['kind'] in ('band','window')]
            existing=len({tuple(p['z']) for p in old})
            measured=len({tuple(p['z']) for p in local})
            gain=sum(map(_width,local))>1.24*sum(map(_width,old))
            separate=sum(p['kind']=='window' for p in old)>1.35*existing
            if local and not separate and (measured>existing or measured==existing and (angled or gain)):
                lo=min(p['z'][0] for p in local)-.65
                hi=max(p['z'][1] for p in local)+.65
                keep=[]
                for b in boxes:
                    if not overlap(b['z'],(lo,hi)) or b['kind']=='opening':keep.append(b)
                    elif b['kind']=='curtain':
                        for a,t in ((b['z'][0],lo),(hi,b['z'][1])):
                            if t-a>2:keep.append(dict(b,z=[a,t]))
                boxes=keep+local
            elif angled and valid.mean()>.45 and not old and f['z'][1]-f['z'][0]>3:
                # 转角玻璃在两面都可能只剩一小条投影。
                r,g,b=rgb.astype('f').transpose(2,0,1)
                blue=(b-r>10)&(g>=r)&(g<158)&valid
                if blue.sum()>.53*valid.sum() and not any(p['kind']=='opening' for p in boxes):
                    boxes=[_box(f['side'],'curtain',f['start'],f['end'],f['z'][0]+a/s,
                                min(f['z'][1],f['z'][0]+t/s),.65)
                           for a,t in smooth_runs(blue.mean(1)>.39,1.35*s) if t-a>2*s] or boxes
        if angled and reflective and tint>10 and valid.mean()>.45 and fraction>.45:
            # 转角玻璃自身有连续色泽。只补同一材质连到的顶部，不延伸到无贴图或实墙。
            for pane in boxes:
                if pane['kind']!='curtain' or _width(pane)<.75*(f['end']-f['start']):continue
                stop=pane['z'][1]
                mask=(blue>8)&valid
                for a,t in smooth_runs(mask.mean(1)>.55,.4*s):
                    lo=f['z'][0]+a/s
                    hi=min(f['z'][1],f['z'][0]+t/s)
                    if lo<=stop-.5 and hi>stop+.4 and not any(
                            p['kind']!='curtain' and overlap((stop,hi),p['z']) for p in boxes):
                        pane['z']=[pane['z'][0],round(hi,3)]
                        boxes=[p for p in boxes if p==pane or p['kind']!='curtain' or p['z'][0]<stop-.1
                               or p['z'][1]>hi+.1 or overlap(p['x'],pane['x'])<_width(p)-.01]
        groups[f['id']]=boxes
        # 两次出现的同一平面中间可能退台几十层，落墙时只认本层实际存在的部分。
        area=sum((hi-lo)*(r-l) for lo,hi,l,r in f['pieces'])
        coverage=valid.sum()*(f['end']-f['start'])/(s*rgb.shape[1]*max(.001,area))
        output.append(dict(id=f['id'],side=f['side'],kind='facet',wall=f['wall'],z=f['z'],
                           pieces=f['pieces'],boxes=boxes,angled=angled,solid=bool(not boxes and coverage<.04)))
    return output

def uncertain_patch(f,rgb,s,box):
    """Missing pixels and dark imagery cannot sustain measured confidence."""
    l,r=[round((v-f['start'])*rgb.shape[1]/(f['end']-f['start'])) for v in box['x']]
    a,b=[round((v-f['z'][0])*s) for v in box['z']]
    patch=rgb[max(0,a):b,max(0,l):r]
    if not patch.size:return True
    valid=np.any(patch!=128,2)
    return valid.mean()<.9 or float(patch[valid].mean())<55


def draft(root,pack,strips,rows):
    """Retain the previous layout unless this wall supplies positive replacement evidence."""
    from regions import infer
    prior=pack.pop('_candidate_prior_rows',rows)
    output=_retained_draft(root,pack,strips,prior)
    names={r['id'].rstrip('~'):r['id'] for r in rows}
    groups={}
    for row,(f,rgb,s) in zip(output,strips):
        valid=np.any(rgb!=128,2)
        old=row['boxes']
        # Missing-texture inference is appended after the legacy measurement.
        # Counting those guesses as measured rows would change its phase choice.
        coordinates=np.array([[*b['x'],*b['z']] for b in old],dtype=float).reshape(-1,4)
        areas=(coordinates[:,1]-coordinates[:,0])*(coordinates[:,3]-coordinates[:,2])
        seen={tuple(v) for v in coordinates}
        for box in _retained_inherited(f,rgb,s,prior,missing=True):
            x,X=box['x'];z,Z=box['z']
            if (x,X,z,Z) in seen:continue
            covered=np.maximum(0,np.minimum(X,coordinates[:,1])-np.maximum(x,coordinates[:,0]))*np.maximum(
                0,np.minimum(Z,coordinates[:,3])-np.maximum(z,coordinates[:,2]))
            if np.any(covered>.28*np.minimum((X-x)*(Z-z),areas)):continue
            old.append(infer(box));seen.add((x,X,z,Z))
        def deleted(box):
            for change in pack.get('candidate_deletions',[]):
                if change['side']!=f['side'] or change.get('plane') is None:continue
                m,c=change['plane']
                if abs(m-f['slope'])>.065 or abs(c-f['base'])>.45:continue
                x,X=change['x'];z,Z=change['z']
                bounds=[max(x,f['start']),min(X,f['end']),max(z,f['z'][0]),min(Z,f['z'][1])]
                if max(abs(a-b) for a,b in zip([*box['x'],*box['z']],bounds))<.15:return True
            return False
        old=[b for b in old if not deleted(b)]
        for box in old:
            if 'parent' in box:
                parent=names.get(box['parent'].rstrip('~'))
                if parent:box['parent']=parent
                else:box.pop('parent')
            for change in pack.get('candidate_repairs',[]):
                if change['side']!=f['side']:continue
                m,c=change['plane']
                if abs(m-f['slope'])>.065 or abs(c-f['base'])>.45:continue
                x,X,z,Z=change['before']
                before=[max(x,f['start']),min(X,f['end']),max(z,f['z'][0]),min(Z,f['z'][1])]
                if max(abs(a-b) for a,b in zip([*box['x'],*box['z']],before))>.15:continue
                x,X,z,Z=change['after']
                box.update(x=[max(x,f['start']),min(X,f['end'])],z=[max(z,f['z'][0]),min(Z,f['z'][1])])
        # Measure independently before considering an inherited layout on another plane.
        foreign=any('wall_plane' in b and abs(b['wall_plane'][1]-f['base'])>.45 for b in old)
        clear=valid.mean()>.95 and rgb.mean(2).std()>25
        measurable=np.ptp(f['z'])>2.4 and f['end']-f['start']>1.4 and valid.mean()>.09
        if measurable and (not old or foreign and clear):
            street=(pack.get('street',{}).get(f['side']) or {}).get('z_m',0) or 0
            own=list(single_rows(f,rgb,s,street))
            local=local_bands(f,rgb,s,[],pack['lintel'])
            # A partial local detection is not evidence that the remaining old
            # windows vanished. Keep the old layout as inference in that case.
            if own and (not old or len(own)>=len(old)):old=own
            elif not old:old=local
        kept=[]
        for box in old:
            # Legacy layouts remain default-on; weak images only lower confidence.
            if box.get('inferred') or 'parent' not in box or foreign or uncertain_patch(f,rgb,s,box):
                box=infer(box)
            kept.append(box)
        row['boxes']=kept
        if any(b.get('inferred') for b in kept):row['id']=row['id'].rstrip('~')+'~'
        row['solid']=False if kept else row['solid']
        groups[f['id']]=kept
    pack['facet_images']=atlas(root,strips,groups)
    return output
