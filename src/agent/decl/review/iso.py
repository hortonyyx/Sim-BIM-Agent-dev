"""正交相机。原网格和稿子共用视口、深度比较与像素中心。"""
import base64
import gzip
import io
import json
from functools import cache

import numpy as np
from PIL import Image, ImageDraw, ImageColor
import shapely as sh

import check
from .draw import COLORS, INK, txt, save


class Raster:
    def __init__(self,cam,size=None):
        self.cam=cam
        self.rgb=np.full((size or 820,size or 875,3),[244,247,249],dtype=np.uint8)
        self.depth=np.full(self.rgb.shape[:2],-np.inf)

    def triangles(self,xyz,color=None,tex=None,uv=None,offset=0.):
        if not len(xyz):return
        p=self.cam(xyz)
        lo=np.maximum(np.ceil(p[:,:,:2].min(1)).astype(int),0)
        hi=np.minimum(np.floor(p[:,:,:2].max(1)).astype(int),[self.rgb.shape[1]-1,self.rgb.shape[0]-1])
        ab,ac=(p[:,1:]-p[:,:1]).transpose(1,0,2)
        det=ab[:,0]*ac[:,1]-ab[:,1]*ac[:,0]
        for i in np.flatnonzero((hi>=lo).all(1)&(abs(det)>1e-6)):
            x,y=lo[i]
            X,Y=hi[i]+1
            u,v,z=p[i,0]
            a,b,c=ab[i]
            e,f,g=ac[i]
            du=np.arange(x,X)-u
            dv=np.arange(y,Y)[:,None]-v
            s=(du*f-dv*e)/det[i]
            t=(dv*a-du*b)/det[i]
            depth=z+c*s+g*t+offset
            tile=self.depth[y:Y,x:X]
            mask=(s>=-1e-7)&(t>=-1e-7)&(s+t<=1.0000001)&(depth>tile)
            if not mask.any():continue
            if tex is None:
                pixels=color[i]
            else:
                A,B,C=uv[i]
                ij=A+(B-A)*s[mask,None]+(C-A)*t[mask,None]
                ix=(ij[:,0]*tex.shape[1]).astype(int)%tex.shape[1]
                iy=((1-ij[:,1])*tex.shape[0]).astype(int)%tex.shape[0]
                pixels=tex[iy,ix]
            tile[mask]=depth[mask]
            self.rgb[y:Y,x:X][mask]=pixels

def shell(data):
    tri=[]
    normals=[]
    for low,high,p in data.bands:
        top=sh.constrained_delaunay_triangles(p)
        xy=sh.get_coordinates(top).reshape(-1,4,2)[:,:3]
        tri.extend(np.dstack([xy,np.full(xy.shape[:2],high)]))
        normals.extend([[0,0,1]]*len(xy))
        for a,b in check.segments(sh.orient_polygons(p)):
            dx,dy=np.subtract(b,a)
            size=np.hypot(dx,dy)
            if size<1e-6:continue
            normals.extend([[dy/size,-dx/size,0]]*2)
            A,B,C,D=[*a,low],[*b,low],[*b,high],[*a,high]
            tri.extend([[A,B,C],[A,C,D]])
    for h in getattr(data,'shades',[]):
        v=np.array(h['polygon']['outer']);n=np.cross(v[1]-v[0],v[-1]-v[0]);n=n/max(1e-9,np.linalg.norm(n))
        for i in range(1,len(v)-1):tri.append(v[[0,i,i+1]]);normals.append(n)
    return np.asarray(tri),np.asarray(normals)

@cache
def mesh(folder):
    with gzip.open(folder/'texture.json.gz') as stream:
        payload=json.load(stream)
    textures=[np.asarray(Image.open(io.BytesIO(base64.b64decode(v.split(',')[1]))).convert('RGB')) for v in payload['textures']]
    raw=[]
    for part in payload['parts']:
        ix=np.array(part['indices']).reshape(-1,3)
        raw.append((np.array(part['positions']).reshape(-1,3)[ix],textures[part['texture']],np.array(part['uv']).reshape(-1,2)[ix]))
    return raw


def render(data,folder,out,size=None,roof=False):
    raw=mesh(folder)
    tri,n=shell(data)
    im=Image.new('RGB',(1770,1770),INK)
    d=ImageDraw.Draw(im)
    points=np.vstack([p.reshape(-1,3) for p,_,_ in raw]+[tri.reshape(-1,3)])
    if roof:
        cutoff=max(f.z for f in data.floors)-1
        upper=points[points[:,2]>=cutoff]
        if len(upper):points=upper
    for row,sign in enumerate((1,-1)):
        eye=np.array([.68*sign,-sign,.51])
        eye/=np.linalg.norm(eye)
        right=np.cross([0,0,1],eye)
        right/=np.linalg.norm(right)
        axes=np.array([right,np.cross(right,eye),eye]).T
        views=points@axes
        scale=np.min(np.array([826,786])/np.ptp(views[:,:2],axis=0))
        center=(views.max(0)+views.min(0))/2
        ratio=(size/875) if size else 1
        def cam(p):return (p@axes-center)*[scale*ratio,scale*ratio,1]+[437*ratio,410*ratio,0]
        left=Raster(cam,size)
        for p,tex,uv in raw:left.triangles(p,tex=tex,uv=uv)
        model=Raster(cam,size)
        light=np.clip(181+n@np.array([20*sign,-42*sign,51]),126,236)
        model.triangles(tri,color=np.column_stack((light-9,light,light+10)).astype('uint8'))
        openings=[]
        paint=[]
        for region,face in getattr(data,'regions',{}).values():
            if face['kind']!='wall' or region.get('boundary')!='outdoor' or not region.get('open'):continue
            v=np.array(region.get('polygon',face['polygon'])['outer'])
            for i in range(1,len(v)-1):
                openings.append(v[[0,i,i+1]])
                paint.append(ImageColor.getrgb(COLORS['open']))
        for o in data.ops:
            if o.normal@eye[:2]<.001:continue
            for i in range(1,len(o.v)-1):
                openings.append(o.v[[0,i,i+1]])
                paint.append(ImageColor.getrgb(COLORS[o.kind]))
        model.triangles(np.asarray(openings),color=paint,offset=.035)
        y=row*880
        title=('东南' if sign>0 else '西北')+('屋顶近景' if roof else '斜视')
        txt(d,(26,y+31),title+'    /    原网格',24,'white')
        txt(d,(910,y+31),title+' / 稿子 薄片含围屏/栏杆/雨篷；颜色见短表',19,'white')
        for j,r in enumerate((left,model)):
            panel=Image.fromarray(r.rgb)
            if size:panel=panel.resize((875,820))
            im.paste(panel,(7+881*j,y+59))
    return save(im,out,'roof-iso' if roof else 'iso','斜视 · 左原网格，右稿子')
