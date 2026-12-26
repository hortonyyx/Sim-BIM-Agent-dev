"""从原图字样及外壳墨迹提供方向线索，不替作者选方向。"""
import os,re,json,subprocess,tempfile,math
from pathlib import Path
import numpy as np
from PIL import Image
import shapely as sh

DRIVE=r'车道|車道|进出口|進出口|出入口|停车|停車|泊車|泊车|IN\s*/\s*OUT|CAR\s*PARK|PARKING|DRIVEWAY|RUN\s*(?:IN|OUT)\b'
ENTRY=DRIVE+r'|入口|出口|大门|大門|ENTR(?:ANCE|Y)|EXIT'
LABEL=ENTRY+r'|[\u3400-\u9fff]+[街路道]|\b(?:STREET|ROAD|AVENUE|LANE)\b'

def read_text(run,out,files,turns=None,parallel=True):
    if not files:return {}
    found={}
    if parallel and os.name=='nt' and len(files)>1:
        # 每组在自己的临时目录识别四个方向，最后按文件顺序合并。
        from concurrent.futures import ThreadPoolExecutor
        workers=min(math.ceil(math.sqrt(len(files))),os.cpu_count() or 1)
        if workers>1:
            groups=[files[i::workers] for i in range(workers)]
            with ThreadPoolExecutor(workers) as pool:
                parts=list(pool.map(lambda batch:read_text(run,out,batch,turns,parallel=False),groups))
            result={k:v for part in parts for k,v in part.items()}
            return {k:result[k] for k in [f.name for _,f in files]+['warning'] if k in result}
    if os.name=='nt':
        with tempfile.TemporaryDirectory(dir=out) as td:
            directory=Path(td)
            for i,f in files:
                with Image.open(f) as im:
                    im.thumbnail((3000,3000))
                    for quarter in (range(4) if turns is not None else [0]):
                        image=im.convert('RGB').rotate(90*quarter,expand=True)
                        image.save(directory/f'{4*i+quarter}.png',compress_level=1)
            body=Path(__file__).with_name('ocr.ps1').read_text(encoding='utf-8-sig')
            result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',body],
                env={**os.environ,'SIMBIM_IMAGES':td},capture_output=True)
            if result.returncode:
                return {'warning':'本机文字识别不可用，请直接看图上街名和入口'}
            for line in (directory/'result.txt').read_text(encoding='utf-8-sig').splitlines():
                i,t,x,y=json.loads(line)
                found.setdefault(int(i),[]).append((t,x,y))
    labels={}
    for i,f in files:
        text=out/'read'/f.name.rsplit('-',1)[0]/(f.stem.split('-')[-1]+'.txt')
        angle=0
        if turns is not None:
            # 标题整体读通才转动纸面。侧向的街名、尺寸数字不作为证据。
            def evidence(q):
                return sum(bool(re.search(r'平面[图圖]?|樓層圖|\bFLOOR\b|\bPLAN\b',re.sub(r'(?<=[一-鿿])\s+(?=[一-鿿])','',t),re.I))
                           for t,u,v in found.get(4*i+q,[]))
            scores=list(map(evidence,range(4)))
            if scores.count(max(scores))==1 and not scores[0]:angle=scores.index(max(scores))
            turns[f.name]=angle
        lines=found.get(4*i+angle,[])
        if text.exists():lines+=[(phrase,None,None) for t in text.read_text(encoding='utf8',errors='ignore').splitlines()
                                for phrase in re.split(r'\s{3,}',t) if re.search(LABEL,phrase,re.I)]
        for t,x,y in lines:
            t=re.sub(r'(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])','',t.strip())
            t=' '.join(t.split())
            if re.search(LABEL,t,re.I):
                items=labels.setdefault(f.name,[])
                if not any(v[0]==t for v in items): items.append([t,x,y])
    return labels

def guide(pack):
    lines=[]
    for k,v in pack.get('labels',{}).items():
        lines.append(v if k=='warning' else k+' 图上字样（请核） '+'、'.join(t for t,*_ in v))
    import streets
    return lines+streets.describe(pack)

def ground(pack,mesh,root,rows=()):
    import elevation
    import prepare
    info=pack['street']
    base=np.median([s['z_m'] for s in info.values() if s] or [0])
    changes=[r['z'][1] for r in pack['outlines'] if 3<=r['z'][1]-base<=8]
    bands=[g['z'][0] for g in pack['storeys'] if 3<=g['z'][0]-base<=8]
    top=max([base+5,*changes,*bands])+1
    names=[]
    for side in prepare.SIDES:
        b=np.array(pack['bounds'],float)
        b[:,2]=[max(0,base-1.5),top]
        axis=int(side in ('East','West'))
        width=b[1,axis]
        # 先按两段切长边，超长墙继续分页以保留每米的像素数。
        count=max(1,math.ceil(width*25/1512))
        for i in range(count):
            b[:,axis]=[width*i/count,width*(i+1)/count]
            limit=88+math.ceil(max(width/count,top-b[0,2])*25)
            im=prepare.render(mesh,pack['mesh_frame'],b,side,root,limit)
            file=f'ground-{side}-{i+1}.jpg'
            elevation.paint(im,b,side,rows,prepare,ground=True).save(root/file,quality=93)
            names.append(file)
    pack['ground']=names
    pack['ground_top']=round(float(top),2)


def audit(b):
    import prepare
    from declare import fid
    ground=next((l for l in b.levels if fid(l['id'])=='G'),None)
    openings=[]
    if ground:
        for o in ground['opens']:
            if o['other_space'] is not None:continue
            oid=ground['owners'][o['space']]+':door:'+o['id']
            kind=b.aperture_details.get(oid,{}).get('kind',o['kind'])
            if kind not in ('door','open'):continue
            face=next((s[0] for s in prepare.SIDES if any(s+' ' in t for t in o['source_refs'])),None)
            openings.append((face,kind,math.dist(o['p1'],o['p2'])))
    labels=b.pack.get('labels',{})
    captions=b.pack.get('captions',{})
    floor_plan=b.plans[ground['template']]['raw'].get('image') if ground else None
    ground_images={d['image'] for d in b.pack['drawings'] if d['id']==floor_plan or
                   re.search(r'ground|首层|首層|地面|地下平面|(?<!\w)g/?f\b',d['image']+' '+str(captions.get(d['image'],'')),re.I)}
    ground_images.update(k for k,v in captions.items() if re.search('ground|首层|首層|地面',str(v),re.I))
    for name in sorted(ground_images):
        words=' '.join([name,str(captions.get(name,'')),*(v[0] for v in labels.get(name,[]))])
        hit=re.search(DRIVE,words,re.I)
        if hit and not any(kind=='open' or width>=3 for _,kind,width in openings):
            b.review.append(f"车道口 {name} 读到「{hit[0]}」，首层四面没有 open 或宽至少 3 米的门，请看首层条图补 open 和 purpose")
    for k,p in b.plans.items():
        selected=p['c']
        if not selected:continue
        d=next(d for d in b.pack['drawings'] if d['file']==selected['file'])
        points=np.array(selected.get('shell_px',[]))
        ink=labels.get(d['image'],[])
        actual=p['out']
        level=next((l for l in b.levels if l['template']==k),None)
        if level:
            z=level['z']+level['height']/2
            row=next((r for r in b.pack['outlines'] if r['z'][0]<=z<r['z'][1]),None)
            if row:actual=prepare.polygon(row)
        a,c,x,y=actual.bounds
        rect=sh.box(a,c,x,y)
        # 只对缺角、凹口等离包围矩形较远的外缘采样。
        edge=actual.boundary
        sample=sh.line_interpolate_point(edge,np.arange(0,edge.length,.3))
        special=sample[sh.distance(sample,rect.boundary)>.55]
        def score(candidate):
            affine=np.asarray(candidate['affine'])
            error=0.
            if len(points) and len(special):
                xy=points@affine[:,:2].T+affine[:,2]
                from scipy.spatial import cKDTree
                error=float(np.minimum(cKDTree(xy).query(sh.get_coordinates(special))[0],4).mean())
            faces=[]
            if d['image'] in ground_images:
                w,h=b.pack['reading'][d['image']]['size']
                for text,u,v in ink:
                    if u is None or not re.search(ENTRY,text,re.I):continue
                    X,Y=affine@np.array([u*w,v*h,1])
                    face=min(zip([abs(X-a),abs(X-x),abs(Y-c),abs(Y-y)],'WESN'))
                    if face[0]<.22*max(x-a,y-c):faces.append(face[1])
            match=any(side in faces for side,_,_ in openings)
            return error-.8*match-.4*candidate.get('fit',0),error,match,faces
        now=score(selected)
        other,pick=min((score(t),i) for i,t in enumerate(d['candidates'],1) if not t.get('mirror'))
        if pick==selected['pick'] or now[0]-other[0]<.3:continue
        evidence=[]
        if now[1]-other[1]>.2:evidence.append(f"凹口、缺角到图上外缘平均 {now[1]:.2f}→{other[1]:.2f} 米")
        if other[2] and not now[2]:evidence.append(f"图上入口从 {','.join(now[3]) or '未对齐'} 转到 {','.join(other[3])}，与首层外门同面")
        if evidence and selected.get('up'):
            import paper
            b.review.append(f"平面朝向 {k} 选 {selected['up']}，{paper.up(d['candidates'][pick-1])} 更合，"+'，'.join(evidence)+'，请核街名后改 up')
        elif evidence:b.review.append(f"平面朝向 {k} 选 {selected['pick']}，摆法 {pick} 更合，"+'，'.join(evidence)+'，请核街名后改 pick')

