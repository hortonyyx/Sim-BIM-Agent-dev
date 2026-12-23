"""用转正 PNG 控制点重建像素到楼轴的映射。角度为图面逆时针。"""
import numpy as np
from scipy.spatial import cKDTree
if __package__:
    from .syntax import InputError
else:
    from syntax import InputError


def _shell_error(c, matrix):
    """假设外壳投到图上，比较两解与四向扫描所得外缘墨迹的距离。"""
    if not c.get('shell_px') or not c.get('shell_m'):
        return None
    points=np.asarray(c['shell_px'])@matrix[:,:2].T+matrix[:,2]
    ring=np.asarray(c['shell_m'],float)
    edges=np.roll(ring,-1,axis=0)-ring
    lengths=np.linalg.norm(edges,axis=1)
    samples=np.vstack([a+v*np.arange(n)[:,None]/n
                       for a,v,n in zip(ring,edges,np.ceil(320*lengths/lengths.sum()).astype(int)) if n])
    return float(cKDTree(points).query(samples)[0].mean())


def _solve(x,y):
    if len(x)==2 or np.linalg.matrix_rank(x)<2:
        uv=x*[1,-1]
        a,b=(uv*y).sum(),(uv[:,0]*y[:,1]-uv[:,1]*y[:,0]).sum()
        return [np.array([[a,b],[b,-a]])/(uv*uv).sum()]
    # m = R(theta) diag(su,sv)。消去两个有符号尺度后，只需求二维二次型最大方向。
    sums=(x*x).sum(0)
    u,v=x.T@y
    w=np.array([v[1],-v[0]])
    gram=np.outer(u,u)/sums[0]+np.outer(w,w)/sums[1]
    a,b=np.linalg.eigh(gram)[1][:,-1]
    rot=np.array([[a,-b],[b,a]])
    scale=np.diag(x.T@y@rot)/sums
    return [rot*scale]


def _remap(rows,t):
    # 旧候选只保留轴向线。重算两端点，长斜线不能冒充内墙。
    for d,x,a,b in rows:
        p,q=np.array([[x,s][::1-2*d] for s in (a,b)])@t[:,:2].T+t[:,2]
        delta=abs(p-q)
        axis=int(delta.argmin())
        if delta[axis]>.48 or delta[1-axis]<1.3:
            continue
        yield [axis,float((p[axis]+q[axis])/2),*sorted(map(float,(p[1-axis],q[1-axis])))]


def calibrate(c, anchors):
    """就地更新 c。同 syntax.calibrate，anchors 为 [[u,v,x,y], ...]。"""
    try:
        pts=np.asarray(anchors,float)
    except (ValueError,TypeError,OverflowError):
        pts=None
    if pts is None or pts.ndim!=2 or pts.shape[1]!=4 or len(pts)<2 or not np.isfinite(pts).all():
        raise InputError('anchors 至少两组 [像素u,v,米x,y]')
    center=pts.mean(0)
    x,y=np.hsplit(pts-center,2)
    if np.max(np.ptp(x,axis=0))<1e-6 or np.max(np.ptp(y,axis=0))<1e-6:
        raise InputError('anchors 点对重合，请拉开像素和米坐标')
    trials=[]
    for mat in _solve(x,y):
        if np.linalg.svd(mat,compute_uv=False).min()<1e-8:
            raise InputError('anchors 尺度退化，请核对米坐标')
        m=np.column_stack([mat,center[2:]-mat@center[:2]])
        trials.append((_shell_error(c,m),m))
    shell,m=min(trials,key=lambda t:t[0] or 0.)
    if np.linalg.det(m[:,:2])>=0:raise InputError('anchors 方向相反，请按原图左上像素核对点序')
    u=m[:,0]
    angle=round(float(np.degrees(np.arctan2(u[1],u[0]))),4)
    err=np.linalg.norm(x@m[:,:2].T-y,axis=1)
    i=int(err.argmax())
    worst=round(float(err[i]),4)
    report=f"点对最大残差 {worst:g} 米，逆时针 {angle:g}°"
    if worst>.45: report+=f'。请核第 {i+1} 对 {pts[i].tolist()}'
    if 'affine' in c:
        t=m@np.linalg.inv(np.vstack([c['affine'],[0,0,1]]))
        for key in ('walls','strokes','rails'):
            if key in c: c[key]=list(_remap(c[key],t))
    for key in ('x_anchors','y_anchors','residual_m','box','piece','part','outline','fit','score'):
        c.pop(key,None)
    c.update(affine=m.tolist(),rotation=angle,ambiguous=False,
             anchor_max_m=worst,anchor_errors_m=err.round(4).tolist(),anchor_worst=i+1,
             shell_error_m=None if shell is None else round(shell,4),anchor_report=report)
