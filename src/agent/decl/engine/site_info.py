"""输入身份、方向和墙脚证据。"""
import json, math, struct
import numpy as np
from src.agent.model_revision import north_axis_degrees


def identity(*records):
    out={}
    for rec in records:
        for d in (rec.get('building_identity'),rec.get('project'),rec.get('building'),rec):
            if not isinstance(d,dict): continue
            for dest,keys in [('name',('project_name','chinese_name','building_name','name','项目名','项目名称')),
                              ('address',('address','project_address','building_address','地址'))]:
                for k in keys:
                    v=d.get(k)
                    if isinstance(v,str) and v.strip(): out.setdefault(dest,v.strip())
            if d.get('chinese_name') and isinstance(d.get('name'),str): out.setdefault('alternate_name',d['name'])
    return out


def header(path):
    with path.open('rb') as f:
        magic,ver,_,size,kind=struct.unpack('<4sIII4s',f.read(20))
        if (magic,ver,kind)!=(b'glTF',2,b'JSON'): return {}
        return json.loads(f.read(size))


def grid_origin(doc):
    # 核各实例节点的东、北、高到 glTF 的换轴及其全部父变换。
    nodes=doc.get('nodes',[])
    origins=[]
    def walk(i,offset):
        n=nodes[i]
        if 'matrix' in n:
            m=np.array(n['matrix']).reshape(4,4).T
            if np.allclose(m[:3,:3],[[1,0,0],[0,0,1],[0,-1,0]]):
                origins.append((m[:3,3],offset))
                return
            if not np.allclose(m[:3,:3],np.eye(3)): raise ValueError
            offset=offset+m[:3,3]
        else:
            if 'rotation' in n or 'scale' in n: raise ValueError
            offset=offset+n.get('translation',[0,0,0])
        if 'mesh' in n: raise ValueError
        for j in n.get('children',[]): walk(j,offset)
    try:
        for i in doc['scenes'][doc.get('scene',0)]['nodes']: walk(i,np.zeros(3))
    except (ValueError,KeyError,IndexError,TypeError): return
    if not origins: return
    pts,shifts=map(np.array,zip(*origins))
    if np.ptp(shifts,axis=0).max()>.001: return
    return dict(east_m=float(np.median(pts[:,0])),north_m=float(-np.median(pts[:,2])),
                local_origin_m=(-shifts[0]*[1,1,-1])[[0,2,1]].tolist(),
                rebased=bool(np.linalg.norm((pts+shifts)[:,[0,2]],axis=1).max()<np.linalg.norm(shifts[0])*.1))


def convergence(e,n,crs):
    # EPSG:2326 横轴墨卡托，International 1924 椭球。足点纬度一阶展开，
    # gamma = (E-E0) tan(phi) / (k0 N)，适用区内误差小于 0.001°。
    if str(crs).upper() in ('2326','EPSG:2326','HK1980','HK 1980 GRID'):
        de,dn=e-836694.05,n-819069.80
        if abs(de)>55000 or abs(dn)>45000: return
        phi=math.radians(22+18/60+43.68/3600)
        a,f=6378388.,1/297
        e2=f*(2-f)
        phi+=dn*(1-e2*math.sin(phi)**2)**1.5/(a*(1-e2))
        return math.degrees(de*math.tan(phi)*math.sqrt(1-e2*math.sin(phi)**2)/a)
    # WGS84 / UTM，以经线收敛角的一阶展开迭代足点纬度。
    if str(crs).isdigit() and int(crs)//100 in (326,327) and 1<=int(crs)%100<=60:
        if not (100000<=e<=900000 and 0<=n<=10000000):return
        a=6378137.
        f=1/298.257223563
        e2=f*(2-f)
        m=(n-(10000000 if int(crs)//100==327 else 0))/.9996
        mu=m/(a*(1-e2/4-3*e2**2/64-5*e2**3/256))
        k=(1-math.sqrt(1-e2))/(1+math.sqrt(1-e2))
        phi=mu+(1.5*k-27*k**3/32)*math.sin(2*mu)+21*k*k/16*math.sin(4*mu)+151*k**3/96*math.sin(6*mu)
        if abs(phi)>math.radians(85):return
        t=math.tan(phi)
        d=(e-500000)*math.sqrt(1-e2*math.sin(phi)**2)/(.9996*a)
        return math.degrees(t*d*(1-(1+t*t)*d*d/3))
    if str(crs)=='3857' and max(abs(e),abs(n))<=20037509:return 0.
    try:
        import pyproj
        proj=pyproj.Proj(crs)
        if not proj.crs.is_projected or proj.crs.axis_info[0].unit_conversion_factor!=1: return
        value=proj.get_factors(*proj(e,n,inverse=True)).meridian_convergence
        if math.isfinite(value): return value
    except (ImportError,ValueError,RuntimeError): return


def reference(manifest,doc):
    mesh=manifest.get('mesh_input') or {}
    axes,crs=set(),set()
    for d in (mesh.get('geometry'),mesh,manifest,doc.get('extras'),doc.get('asset',{}).get('extras')):
        if not isinstance(d,dict): continue
        cs=d.get('coordinate_system')
        cs=cs if isinstance(cs,dict) else {}
        a=north_axis_degrees({'coordinate_system':cs})
        if a is not None and math.isfinite(a): axes.add(round(a,7))
        for obj in (d,cs):
            c=obj.get('crs') or obj.get('epsg')
            if isinstance(c,(str,int)): crs.add(str(c).upper().removeprefix('EPSG:'))
    if len(axes)>1 or len(crs)>1: return dict(source='地理参照冲突，待核')
    if axes: return dict(north_deg=axes.pop(),source='输入 north_axis')
    grid=grid_origin(doc)
    if not grid: return dict(source='无可用地理参照')
    if not crs: return dict(grid=grid,tentative=True,source='输入未声明坐标系')
    code=next(iter(crs))
    gamma=convergence(grid['east_m'],grid['north_m'],code)
    if gamma is None or (not crs and not grid['rebased']):
        return dict(source='网格缺可用坐标系或配准')
    # 仅匹配投影范围与重定位结构，不能据此唯一识别 CRS。
    return dict(grid=grid,convergence_deg=round(gamma,7),north_deg=gamma,
                tentative=False,crs='EPSG:'+code if code.isdigit() else code,source='输入坐标系 '+
                ('EPSG:'+code if code.isdigit() else code))


def street(mesh,frame):
    # 近竖直面按水平投影长度加权，按各面朝外法向找连续的低位墙脚。
    sides={s:[] for s in 'NESW'}
    for part,v,_ in mesh._operation_parts(frame['yaw_degrees'],None)[0]:
        t=v[part.faces]+frame['translation_m']
        normal=np.cross(t[:,1]-t[:,0],t[:,2]-t[:,0])
        height=np.ptp(t[:,:,2],axis=1)
        z=t[:,:,2].min(1)
        for s,axis,sign in [('S',1,-1),('N',1,1),('E',0,1),('W',0,-1)]:
            w=normal[:,axis]*sign
            mask=(w>abs(normal[:,1-axis]))&(w>3*abs(normal[:,2]))&(height>.35)
            if mask.any(): sides[s].extend(zip(z[mask],w[mask]/height[mask]))
    result={}
    for s,items in sides.items():
        if not items: continue
        z,w=np.array(sorted(items)).T
        base=z[np.searchsorted(w.cumsum(),min(w.sum()*.1,2.))]
        near=z<=base+1.8
        cum=w[near].cumsum()
        low,mid,high=z[near][np.searchsorted(cum,cum[-1]*np.array([.1,.5,.9]))]
        result[s]=dict(z_m=round(float(mid),2),range_m=np.round([low,high],2).tolist())
    return result
