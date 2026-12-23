"""Translate the source kernel at the declaration boundary. Never publish a probe."""
import overlay
import re
from src.agent.execution.source_proposal import compile_source_proposal
from src.agent.geometry.parametric_proposal import expand_parametric_proposal

HINTS={
    'source.floor_coverage':'房间没有铺满外框或伸出外框，请对齐轮廓并用 rest 填余区',
    'source.space_overlap':'空间重叠，请分开相交边或修正层底 z 和层高 h',
    'source.opening_overlap':'洞口重叠，请错开两段位置或上下沿',
    'source.opening_unbuilt':'洞口缺少完整宿主墙，请移到同一段共墙或外墙内',
    'source.unresolved_observations':'存在无法建成的构件，请核对用途和轮廓',
    'source.vertical_continuity_decision_required':'上下层同截面空间仍被楼板隔开，请把同一井道、楼梯或中庭合为一项 core，核对 levels',
    'source.vertical_separation_invalid':'分层与贯通定义冲突，请检查 core 引用、层号和层底',
}
REASONS={
    'ScaleMismatch':'尺寸量级异常，请把平面和标高统一换成米',
    'at most 100 declarations':'贯通段超过 100 组，请合并同名同截面核心',
    'unknown local member':'贯通层缺少对应空间，请检查 core 名称及 levels',
    'already selected':'同一层的核心重复贯通，请合并同名项',
    'member instances':'贯通层号重复或少于两层，请核对 levels',
    'continuous instance ID':'贯通空间与层号重名，请改核心名或层号',
    'explicitly declared spaces':'层内无房间，请核对 outline 并用 rest 填满余区',
    'requires at least one source space':'没有可建的空间，请在 rooms 指定用途和范围',
    'positive-area single ring':'轮廓面积为零或自交，请按环顺序填写角点',
    'polygon edge ':'边长过短，请合并相邻近点并核对吸附位置',
    'two-value interval':'区间请写起止两个数',
    'source_refs':'来源为空，请补图纸编号或推断依据',
    'opening cannot':'开敞段状态冲突，请核对 open 用途及门窗位置',
    'requires an exterior host':'窗不在外墙上，请检查 wall 两点是否同在外边界',
    'list of strings':'说明须为字符串数组，请核对 notes 和 frame.why',
    'role_evidence':'空间用途与依据冲突，请统一同一核心的用途',
    'missing fields':'缺字段或字段多余，请核对该项名称和必填项',
    'expected an object':'声明项请填写为对象',
    'duplicate source opening identity':'洞口重名，请分开命名',
    'window floor and source room disagree':'窗和房间不在同层，请改 levels',
    'window span/height':'窗宽或高度无效，请写正宽和递增上下沿',
    'expected one complete exterior host':'窗没有唯一外墙，请将两端放到同一段外墙',
    'requires one complete source boundary':'洞口跨过墙端，请缩短或移到一段完整墙上',
    'does not connect':'洞口两侧不通，请把端点移到两房共墙或外墙',
    'gap or overlap':'贯通层之间有间隙或重叠，请将上层 z 接到下层 z+h',
    'member footprints':'贯通房间截面不同，请核对核心边界及各层外框裁切',
    'member roles':'贯通房间用途不同，请统一 core 定义',
    'self-connection':'门两侧指向同一贯通空间，请指定相邻房间',
    'distinct spaces':'门两侧同名，请改成两个相邻房间',
    'positive width':'门窗宽高必须为正，请拉开端点和上下沿',
    'role evidence':'房间用途与依据矛盾，请核对用途和说明',
    'spanning':'跨层房间引用冲突，请核对 core 名称和覆盖层高',
    'continuous':'核心筒贯通冲突，请核对层号、名称和截面',
    'duplicate':'名称重复，请改用不同的层号或房名',
    'unique':'请使用唯一且非空的层号和房名',
    'IDs must':'请填写非空名称，去掉英文冒号',
    'positive length':'区间长度为零，请拉开两端',
    'holes must lie':'内孔越界，请把孔边移入房间轮廓',
    'hole ':'内孔无效，请检查孔边长度、交点和角点顺序',
    'ring must be CCW':'角点顺序有误，请按逆时针写外圈',
    'polygon':'轮廓无效，请按顺序写角点并去掉重复点、自交和零长边',
    'footprint':'外框或房间轮廓无效，请检查角点顺序和孔洞',
    'unknown local space':'门引用了不存在的房间，请核对房名',
    'height':'请核对正层高及门窗上下沿',
    'coordinates':'请用有限的米制坐标',
    'mesh_frame':'贴图配准无效，请重新备料',
    'nonblank strings':'请删除空白说明或补全 notes',
}

def cached_expander():
    """一次展开内只复用成功的同值环校验，返回独立坐标数组。"""
    from types import FunctionType
    from src.agent.geometry.parametric_proposal import ring
    checked={}
    def cached_ring(value,*,simple_polygon=False):
        if not isinstance(value,list) or any(not isinstance(p,list) or len(p)!=2 or
                any(type(v) not in (int,float) for v in p) for p in value):
            return ring(value,simple_polygon=simple_polygon)
        key=tuple(map(tuple,value)),simple_polygon
        if key not in checked:checked[key]=ring(value,simple_polygon=simple_polygon)
        return [p.copy() for p in checked[key]]
    fn=expand_parametric_proposal
    local=FunctionType(fn.__code__,dict(fn.__globals__,ring=cached_ring),fn.__name__,fn.__defaults__,fn.__closure__)
    local.__kwdefaults__=fn.__kwdefaults__
    return local


def expand(plan):
    """旧 SDK 单批容量不足时逐层展开，贯通和校验仍对全楼做。"""
    expand_parametric_proposal=cached_expander()
    try:
        return expand_parametric_proposal(plan)
    except ValueError as exc:
        if not any(k in str(exc) for k in ('expanded floor/volume instances',
                'aperture expansion exceeds','continuous_spaces must be a list of at most')): raise
    from copy import deepcopy
    from src.agent.geometry.input_scale import check_floor_placements
    from src.agent.geometry.parametric_continuity import apply_continuous_spaces
    instances=deepcopy(plan['instances'])
    check_floor_placements((f'{i}.z',v['z'],f'{i}.height',v['height']) for i,v in enumerate(instances))
    ids=[i['id'] for i in instances]+[c['id'] for c in plan['continuous_spaces']]
    if len(ids)!=len(set(ids)): raise ValueError('duplicate instance')
    def single(v,doors):
        k=v['template']
        part=dict(plan,instances=[v],templates={k:dict(plan['templates'][k],doors=doors)},continuous_spaces=[])
        try: return expand_parametric_proposal(part)
        except ValueError as exc:
            if 'aperture expansion exceeds' not in str(exc) or len(doors)<2: raise
        mid=len(doors)//2
        first=single(v,doors[:mid])
        first['geometry']['openings'].extend(single(v,doors[mid:])['geometry']['openings'])
        return first
    proposal=None
    for v in instances:
        part=single(v,plan['templates'][v['template']]['doors'])
        if proposal is None:
            proposal=part
            g=part['geometry']
            continue
        other=part['geometry']
        for key in ('floors','openings'): g[key].extend(other[key])
        for key in ('footprint_x','footprint_y'):
            g[key]=[min(g[key][0],other[key][0]),max(g[key][1],other[key][1])]
    for item in plan['continuous_spaces']:
        apply_continuous_spaces(dict(continuous_spaces=[item]),instances,{},g['floors'],[],g['openings'])
    return proposal


def height_pairs(bounds,boxes,wall,eps):
    """Index XY within Z slabs instead of materializing all inter-storey pairs."""
    import numpy as np
    import shapely as sh
    from collections import defaultdict
    count=len(bounds)
    pairs=[]
    def query(indices):
        if len(indices)<2:return
        indices=np.asarray(indices,dtype=np.intp)
        i,j=sh.STRtree(boxes[indices]).query(boxes[indices])
        live=i<j
        a,b=indices[i[live]],indices[j[live]]
        lo,hi=np.minimum(a,b),np.maximum(a,b)
        pairs.append(lo*count+hi)
    # Walls with positive height overlap share at least one event interval.
    starts,ends=defaultdict(list),defaultdict(list)
    for i in np.flatnonzero(wall):
        starts[bounds[i,2]].append(int(i))
        ends[bounds[i,5]].append(int(i))
    active=set()
    for z in sorted(starts.keys()|ends.keys()):
        active.difference_update(ends[z])
        active.update(starts[z])
        query(sorted(active))
    # Horizontal faces can be EPS apart, so query neighbouring height buckets.
    groups=defaultdict(list)
    for i in np.flatnonzero(~wall):groups[int(np.floor(bounds[i,2]/eps))].append(int(i))
    for bucket,indices in groups.items():query(indices+groups.get(bucket+1,[]))
    if not pairs:return np.empty(0,dtype=np.intp),np.empty(0,dtype=np.intp)
    packed=np.unique(np.concatenate(pairs))
    return packed//count,packed%count


def indexed_compiler():
    # 仅在本次调用的函数副本内为 SDK 提供包围盒索引，不改仓库或全局模块。
    from types import FunctionType
    from src.agent.geometry import source_bim as sdk
    import numpy as np
    import shapely as sh
    def bind(fn,**overrides):
        local=FunctionType(fn.__code__,dict(fn.__globals__,**overrides),fn.__name__,fn.__defaults__,fn.__closure__)
        local.__kwdefaults__=fn.__kwdefaults__
        return local
    def candidates(items,n):
        if not items:return
        bounds=[]
        for item in items:
            x,y,z=zip(*item.vertices)
            bounds.append((min(x),min(y),min(z),max(x),max(y),max(z)))
        a=np.array(bounds)
        eps=sdk.EPS*2
        boxes=sh.box(a[:,0]-eps,a[:,1]-eps,a[:,3]+eps,a[:,4]+eps)
        # 先按标高分段再查平面，高楼里上下隔着几层的面不必两两配对。
        wall=np.array([item.geometry_type=='wall' for item in items])
        i,j=height_pairs(a,boxes,wall,eps)
        live=(a[i,2]<=a[j,5]+eps)&(a[j,2]<=a[i,5]+eps)
        # 层顶浮点累加可能比相邻层底多几个 ulp，不能据此建立竖墙接触。
        live &= (wall[i]==wall[j]) & (~wall[i] | (np.minimum(a[i,5],a[j,5])-np.maximum(a[i,2],a[j,2])>1e-9))
        i,j=i[live],j[live]
        for k in np.lexsort((j,i)):yield items[i[k]],items[j[k]]

    def pairs(items,n):
        from itertools import combinations
        if n!=2 or not items or not hasattr(items[0],'z_floor') or any(s.vertical_sections for s in items):
            return combinations(items,n)
        # 包围盒仅用于排除不可能有体积交叠的空间，真实相交仍由内核计算。
        boxes=[]
        for s in items:
            x,y=zip(*s.polygon)
            boxes.append((min(x),min(y),s.z_floor,max(x),max(y),s.z_floor+s.height))
        a=np.asarray(boxes)
        shapes=sh.box(a[:,0],a[:,1],a[:,3],a[:,4])
        i,j=sh.STRtree(shapes).query(shapes)
        live=(i<j)&(a[i,2]<a[j,5])&(a[j,2]<a[i,5])
        live&=(a[i,0]<a[j,3])&(a[j,0]<a[i,3])&(a[i,1]<a[j,4])&(a[j,1]<a[i,4])
        i,j=i[live],j[live]
        return ((items[i[k]],items[j[k]]) for k in np.lexsort((j,i)))

    # SDK 为每个墙中点在同一圈边中找最近边。一次构造线段，按原顺序
    # 批量算 GEOS 距离，等距仍取首条。只在此函数副本中绑定，保留通用回退。
    from src.agent.geometry import source_naming
    from types import SimpleNamespace
    def fast_names(payload):
        edges={}
        def nearest(*args,**kw):
            key=kw.get('key')
            if (len(args)==1 and isinstance(args[0],zip) and hasattr(key,'__code__')
                    and key.__code__.co_freevars==('mid',) and 'distance' in key.__code__.co_names):
                group=tuple(args[0])
                if group not in edges:edges[group]=sh.linestrings(group)
                point=key.__closure__[0].cell_contents
                return group[int(sh.distance(edges[group],point).argmin())]
            return min(*args,**kw)
        return bind(source_naming.build_public_names,min=nearest)(payload)
    def local_import(name,globals=None,locals=None,fromlist=(),level=0):
        if name==source_naming.__name__ and fromlist==('build_public_names',):
            return SimpleNamespace(build_public_names=fast_names)
        return __import__(name,globals,locals,fromlist,level)
    wall_bounds={}
    # 同一扇门验宿主、验两侧接触和验重叠共用投影。
    projections={}
    def on_wall(vertices,wall):
        key=wall.id,tuple(map(tuple,vertices))
        if key not in projections:projections[key]=sdk._on_wall(vertices,wall)
        return projections[key]
    parents={}
    def contained(vertices,wall):
        # 高度及水平包围盒必须相交，先排除明确分离的墙。
        if wall.id not in wall_bounds:
            wall_bounds[wall.id]=[(min(d)-2*sdk.EPS,max(d)+2*sdk.EPS) for d in zip(*wall.vertices)]
        for value,(lo,hi) in zip(vertices[0],wall_bounds[wall.id]):
            if value<lo or value>hi:return False
        aperture=on_wall(vertices,wall)
        if aperture is None or not aperture.is_valid or aperture.area<=sdk.EPS**2:return False
        if wall.id not in parents:parents[wall.id]=sdk._wall_polygon(wall).buffer(sdk.EPS)
        return parents[wall.id].covers(aperture)
    contacts=bind(sdk._contacts,combinations=candidates)
    from rescue import residual
    def coverage(expected,actual):
        return tuple(sh.Polygon() if residual(p) else p for p in sdk._coverage_regions(expected,actual))
    def overlap(a,b):
        area=sdk._space_overlap_area(a,b)
        if 0<area<=.05 and residual(overlay.intersection(a,b)) and not (a.covers(b) or b.covers(a)):return 0.
        return area
    # SDK 对同一模板每层重新验证相同的环。只复用成功结果，键包含全部几何和检查参数。
    checked={}
    def cell_polygon(cell,**kw):
        if not cell.polygon:return sdk.cell_polygon(cell,**kw)
        key=(tuple(cell.x),tuple(cell.y),tuple(map(tuple,cell.polygon)),
             tuple(tuple(map(tuple,h)) for h in (cell.holes or [])),tuple(sorted(kw.items())))
        if key not in checked:checked[key]=sdk.cell_polygon(cell,**kw)
        return checked[key]
    build=bind(sdk.build_source_bim,cell_polygon=cell_polygon,_contacts=contacts,_contained=contained,_on_wall=on_wall,combinations=pairs,
               __builtins__=dict(vars(__import__('builtins')),__import__=local_import),
               _coverage_regions=coverage,_space_overlap_area=overlap)
    return bind(compile_source_proposal,build_source_bim=build)

def compile_plan(plan):
    try:
        return indexed_compiler()(expand(plan),
                                       vertical_continuity_policy='explicit_stack_v1')
    except Exception as exc:
        return None,dict(source_geometry_ready=False,error=f'{type(exc).__name__}: {exc}')

def issues(report):
    for key in ('source_validation','source_geometry_self_consistency'):
        item=report.get(key)
        if isinstance(item,dict) and item.get('findings'): return item['findings']
    return [dict(reason=report.get('error',''))]

def index(b,plan):
    labels={}
    for level in b.levels:
        k=level['id']
        layout=level['layout']
        owners=level['owners']
        for bid,block in b.blocks(level):
            xs,ys=zip(*block['footprint']['vertices'])
            bounds=min(xs),min(ys),max(xs),max(ys)
            labels[bid]=f"{bid} {level['template']} 外框 {bounds} 层底 {level['z']:g}m 层高 {level['height']:g}m"
        for name,cell in layout['cells'].items():
            bid=owners[name]
            labels[bid+':'+name]=f"{bid} {name} {cell['p'].bounds}"
        for o in level['opens']:
            kind={'door':'门','open':'开敞段','window':'窗'}[o['kind']]
            row=o['source_refs'][0].split()[-1] if o['other_space'] is None else o['other_space']
            bid=owners[o['space']]
            labels[bid+':door:'+o['id']]=f"{bid} {o['space']} {row} {kind}{o['id']} {o['p1']}→{o['p2']} 高{o['z']}m"
    for stack in plan['continuous_spaces']:
        floors=stack['instance_ids']
        name=stack['space']
        if not floors: continue
        first=floors[0]+':'+name
        labels[stack['id']]=labels.get(first,first)+f" 贯通至 {floors[-1]}"
        labels[stack['id']+':'+name]=labels[stack['id']]
    return labels

def prefix(items,fails):
    # Find the first failing prefix. Keep earlier items for pairwise conflicts.
    lo,hi=0,len(items)
    while hi-lo>1:
        mid=(lo+hi)//2
        if fails(items[:mid]): hi=mid
        else: lo=mid
    return items[hi-1]

def locate(plan,issue):
    """Re-expand valid subsets, including only stacks and doors with their hosts."""
    code=issue.get('code')
    reason=issue.get('reason','')
    floors=list(plan['templates'])
    def fails(keys,rooms=None,doors=None):
        templates={}
        for k in keys:
            t=plan['templates'][k]
            spaces=t['spaces'] if rooms is None or k!=keys[-1] else rooms
            names={s['id'] for s in spaces}
            openings=t['doors'] if doors is None or k!=keys[-1] else doors
            templates[k]=dict(t,spaces=spaces,doors=[o for o in openings if o['space'] in names
                                and (o['other_space'] is None or o['other_space'] in names)])
        stacks=[]
        for v in plan['continuous_spaces']:
            members=[k for k in v['instance_ids'] if k in templates and
                     any(s['id']==v['space'] for s in templates[k]['spaces'])]
            if len(members)>1: stacks.append(dict(v,instance_ids=members))
        _,report=compile_plan(dict(plan,templates=templates,continuous_spaces=stacks,
                            instances=[i for i in plan['instances'] if i['id'] in templates]))
        return not report['source_geometry_ready'] and any(
            x.get('code')==code and (code or x.get('reason','')==reason) for x in issues(report))
    k=prefix(floors,fails)
    keys=floors[:floors.index(k)+1]
    t=plan['templates'][k]
    if t['doors'] and not fails(keys,doors=[]):
        return k+':door:'+prefix(t['doors'],lambda v:fails(keys,doors=v))['id']
    if t['spaces'] and not fails(keys,rooms=[],doors=[]):
        return k+':'+prefix(t['spaces'],lambda v:fails(keys,rooms=v,doors=[]))['id']
    return k

def translate(b,plan,report):
    import check
    labels=index(b,plan)
    fields={}
    for level in b.levels:
        k=level['id']
        base='plans.'+level['template']
        for bid,_ in b.blocks(level):
            fields[bid]=(base+'.outline',k)
        for n,cell in level['layout']['cells'].items():
            key=level['owners'][n]+':'+n
            name=cell['base']
            if cell['core']:
                origin=b.cores[name][2]
                path=f'plans.{origin}.core.{b.aliases[origin,name]}'
            else: path=base+'.rooms.'+name
            fields[key]=(path,k)
        for o in level['opens']:
            key=level['owners'][o['space']]+':door:'+o['id']
            row=b.origins.get(key)
            path='facades.'+row[1].split('/')[0] if row else base+'.doors'
            fields[key]=(path,k)
    for stack in plan['continuous_spaces']:
        name=stack['space']
        fields[stack['id']]=fields[stack['id']+':'+name]=fields[stack['instance_ids'][0]+':'+name]
    grouped={}
    for issue in issues(report):
        code=issue.get('code')
        reason=issue.get('reason','')
        refs=[]
        for row in [issue,*issue.get('issues',[])]:
            for key in ('opening_id','space_id','floor_id','opening_ids','space_ids'):
                ids=row.get(key,[])
                refs.extend([ids] if isinstance(ids,str) else ids)
        refs=[v for v in refs if isinstance(v,str)]
        if not refs and reason:
            refs=[k for k in labels if (':' in k or k.startswith('Stack_')) and
                  (k+':' in reason or ' '+k+' ' in reason or reason.endswith(' '+k))]
        hint=HINTS.get(code)
        if not hint or code=='source.opening_unbuilt':
            hint=next((v for k,v in REASONS.items() if k in reason),hint)
        if not refs and plan['templates']:
            refs.append(locate(plan,issue))
        where=' 与 '.join(labels.get(v,v) for v in dict.fromkeys(refs)) or 'levels'
        edge=re.search(r'cell ([^:]+):([^:]+): polygon edge (\d+)',reason)
        if edge:
            floor,name,i=edge.groups()
            ring=next((s['polygon'] for s in plan['templates'].get(floor,{}).get('spaces',[])
                       if s['id']==name),[])
            if int(i)<len(ring):
                where+=f' 边 {i} {ring[int(i)]}→{ring[(int(i)+1)%len(ring)]}'
        if code=='source.floor_coverage' and 'missing_area_m2' in issue:
            where+=f" 缺 {issue['missing_area_m2']:.3f}㎡，越界 {issue.get('outside_area_m2',0):.3f}㎡"
        if 'volume_m3' in issue: where+=f" 重叠体积 {issue['volume_m3']:.3f}m³"
        if 'area_m2' in issue: where+=f" 重叠面积 {issue['area_m2']:.3f}㎡"
        if 'count' in issue: where+=f" 未处理 {issue['count']} 项"
        if code=='source.vertical_separation_invalid':
            details={'duplicate_interface':'同一楼板重复声明','separation_not_physical':'分隔处没有实体楼板',
                     'members_without_adjacent_interface':'指定空间没有相邻层交界','unknown_members':'空间不存在',
                     'duplicate_declaration':'重复声明','invalid_declaration':'缺少分隔说明或来源'}
            for item in issue.get('issues',[]):
                where+=' '+details.get(item.get('code'),'分层声明无效')
        matches=[fields[v] for v in refs if v in fields]
        path=matches[0][0] if matches else 'levels'
        problem,_,action=(hint or '几何未通过检查，请核对该项与相邻边，详见 audit/result.json').partition('，请')
        if not action:
            problem,action='几何未通过检查',problem.removeprefix('请')
        key=(path,problem,action,tuple(dict.fromkeys(v[0] for v in matches)))
        floors,example=grouped.setdefault(key,([],where))
        floors.extend(v[1] for v in matches)
    for (path,problem,action,_),(floors,example) in grouped.items():
        levels=check.ranges(dict.fromkeys(floors))
        yield f'{path}：{levels} {problem}（{example}）。改法：{action}'
