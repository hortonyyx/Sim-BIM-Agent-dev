"""保留最近一次完整交付的声明。包由 delivery 整体发布。"""
import json,shutil

FILES=('Sim-BIM.html','building.json','materials.json','evidence.json','datapackage.json','inputs/user_text.json')
PREVIEWS=('plan.png','facades.jpg','audit/scene.json','audit/bounds.json')

def content(b):
    result=dict.fromkeys(('核心筒','房间','门','窗','百叶','开放口','幕墙','有图层分间'),0)
    if b is None: return result
    for level in b.levels:
        layout=level.get('layout')
        if not layout: continue
        cells=list(layout['cells'].values())
        result['核心筒']+=sum(c['core'] for c in cells)
        result['房间']+=sum(not c['core'] and c['base']!='unassigned' for c in cells)
        result['有图层分间']+=max(0,len(cells)-1) if layout['plan']['c'] else 0
        result['门']+=sum(o['kind']=='door' for o in level.get('opens',[]))
        result['窗']+=sum(o['kind']=='window' for o in level.get('opens',[]))
        for o in level.get('opens',[]):
            if o['kind']=='open':
                detail=b.aperture_details.get(level['owners'][o['space']]+':door:'+o['id'],{})
                result['百叶' if detail.get('kind')=='louver' else '开放口']+=1
        result['幕墙']+=level.get('curtains',0)
    return result

def load_best(ws):
    path=ws/'best/audit/result.json'
    return json.loads(path.read_bytes()) if path.is_file() else None

def compare(current,best):
    if not best: return []
    old=best['content']
    losses=[f'{k} {old[k]}→{v}' for k,v in current.items() if v<old.get(k,0)]
    return [f"这次比上一稿（通过的第 {best['attempt']} 稿）少了"+'、'.join(losses)+'，是有意的吗？'] if losses else []

def copy_files(src,dst,declaration=None):
    for name in (*PREVIEWS,'building.json','audit/result.json'):
        f=declaration if name=='building.json' and declaration is not None else src/name
        if not f.exists() and name in PREVIEWS: continue
        target=dst/name
        target.parent.mkdir(parents=True,exist_ok=True)
        tmp=target.with_suffix(target.suffix+'.new')
        shutil.copyfile(f,tmp)
        tmp.replace(target)

def record(path,stats):
    ws=path.parent
    best=load_best(ws)
    improved=path.is_file() and stats['published']
    winner=stats if improved else best
    if winner:
        stats['best']={'attempt':winner['attempt'],'path':'best/building.json','errors':winner['errors']}
    result=ws/'audit/result.json'
    result.write_text(json.dumps(stats,ensure_ascii=False),encoding='utf-8-sig')
    if not stats['published']:
        folder=ws/'audit/failed'
        folder.mkdir(exist_ok=True)
        raw=path.read_text(encoding='utf-8-sig',errors='replace') if path.is_file() else ''
        try:draft=json.loads(raw)
        except ValueError:draft=raw
        row=dict(attempt=stats['attempt'],declaration=draft,errors=stats['errors'])
        if 'exception' in stats:row['exception']=stats['exception']
        (folder/f"{stats['attempt']}.json").write_text(json.dumps(row,ensure_ascii=False,indent=2),encoding='utf8')
    if improved:
        folder=ws/'best'
        copy_files(ws,folder,path)

def deliver(ws):
    best=load_best(ws)
    if best:
        if (ws/'building.json').is_file() and (ws/'building.json').read_bytes()!=(ws/'best/building.json').read_bytes():
            shutil.copyfile(ws/'building.json',ws/'audit/last-building.json')
        copy_files(ws/'best',ws)
        import go
        if best['published']:go.run(ws/'building.json')
    return best
