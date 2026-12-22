"""GEOS 叠加重试。先保留原精度，仅失败的局部改用固定精度。"""
import shapely as sh
from shapely.errors import GEOSException

def surfaces(g):
    """去掉裁剪后只在端点或共边接触的点线，防止混维集合传给下一次差集。"""
    if g.geom_type in ('Polygon','MultiPolygon'):return g
    polygons=[]
    def visit(t):
        if t.geom_type=='Polygon':polygons.append(t)
        elif hasattr(t,'geoms'):
            for v in t.geoms:visit(v)
    visit(g)
    if not polygons:return sh.Polygon()
    return polygons[0] if len(polygons)==1 else union_all(polygons)

def _retry(op,a,b,grid_size):
    try:return op(a,b,grid_size=grid_size)
    except GEOSException:
        for step in (.0001,.001,.01):
            try:
                def repair(g):
                    t=sh.set_precision(sh.make_valid(g),step)
                    if isinstance(t,sh.GeometryCollection) and t.area:t=surfaces(t)
                    return t
                return sh.set_precision(op(repair(a),repair(b),grid_size=step),0)
            except GEOSException:continue
        raise

def intersection(a,b,grid_size=None):return _retry(sh.intersection,a,b,grid_size)
def difference(a,b,grid_size=None):return _retry(sh.difference,a,b,grid_size)
def symmetric_difference(a,b,grid_size=None):return _retry(sh.symmetric_difference,a,b,grid_size)
def union(a,b,grid_size=None):return _retry(sh.union,a,b,grid_size)

def union_all(values,grid_size=None):
    try:return sh.union_all(values,grid_size=grid_size)
    except GEOSException:
        for step in (.0001,.001,.01):
            try:return sh.union_all(sh.make_valid(values),grid_size=step)
            except GEOSException:continue
        raise
