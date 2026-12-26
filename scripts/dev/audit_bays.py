"""离线复核首层实量；不写入原备料和原声明。"""
import argparse
from pathlib import Path
import json
import sys
from time import perf_counter
from concurrent.futures import ThreadPoolExecutor
from PIL import Image,ImageDraw,ImageFont

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'src/agent/decl/engine'))
import bays
import prepare
import copy
import numpy as np


def audit(source,out):
    source=Path(source); out=Path(out);out.mkdir(parents=True,exist_ok=True)
    meta=json.loads((source/'pack/pack.json').read_bytes())
    old=json.loads((source/'pack/rows.json').read_bytes())
    images={s:Image.open(source/f'pack/{name}.webp').convert('RGB') for s,name in [('N','North'),('E','East'),('S','South'),('W','West')]}
    scale=prepare.camera(meta['bounds'],'West',max(images['W'].size))[3]
    mesh=None
    if scale<16:
        path=Path(meta.get('mesh_path') or Path(meta['input_dir'])/'assets/input.glb')
        if path.is_file():mesh=prepare.MeshObservation(path)
    start=perf_counter()
    if mesh is not None:
        meta=copy.deepcopy(meta)
        meta['bounds'][1][2]=min(meta['bounds'][1][2],max((a or {}).get('z_m',0) or 0 for a in meta.get('street',{}).values())+8)
        def render(s):
            name={'N':'North','E':'East','S':'South','W':'West'}[s]
            return prepare.render(mesh,meta['mesh_frame'],meta['bounds'],name,out,88+round(max(np.ptp(meta['bounds'],axis=0))*25))
        with ThreadPoolExecutor(4) as pool:images=dict(zip(images,pool.map(render,images)))
    with ThreadPoolExecutor(4) as pool:
        results=dict(zip(images,pool.map(lambda side:bays.survey(images[side],meta,side),images)))
    seconds=perf_counter()-start
    data={}
    for s,d in results.items():
        bays.comparison(images[s],meta,s,d['rows'],out/(s+'.jpg'))
        data[s]=dict(rows=d['rows'],unclear=d['unclear'],walls=d['walls'])
    report=dict(source=str(source.resolve()),seconds=round(seconds,4),sides=data)
    (out/'survey.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    # 另保留旧框，供改动前后对照。
    for s in images:
        base=(meta.get('street',{}).get(s) or {}).get('z_m',0) or 0
        rows=[dict(r,boxes=[p for p in r.get('boxes',[]) if p['z'][0]<base+1]) for r in old if r['side']==s and 'wall' not in r]
        rows=[r for r in rows if r['boxes']]
        bays.comparison(images[s],meta,s,rows,out/(s+'-old.jpg'))
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('source');parser.add_argument('out')
    args=parser.parse_args();report=audit(args.source,args.out)
    print(json.dumps(dict(seconds=report['seconds'],counts={s:sum(len(r['boxes']) for r in d['rows']) for s,d in report['sides'].items()})))
