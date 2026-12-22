"""只登记显式输入。转换件、启动配置和核数底稿留在 pack 中。"""
from pathlib import Path
from datetime import datetime,timezone
from zipfile import ZipFile
from xml.etree import ElementTree
import hashlib,json,os,subprocess,shutil,sys,uuid
from PIL import Image,ImageOps

IMAGES=set('jpg jpeg png webp bmp tif tiff gif jfif'.split())
TEXT=set('txt md csv log json xml html htm yaml yml tsv'.split())
def stamp(): return datetime.now(timezone.utc).isoformat()
def digest(path):
    with path.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()

def inventory(paths,skipped=None):
    rows=[]
    for i,p in enumerate(paths,1):
        ext=p.suffix.lower()[1:]
        if ext not in IMAGES|TEXT|{'pdf','docx','glb','obj'}:
            if skipped is None: raise ValueError(f'{p.name} 不支持，请先导出 PDF、OBJ 或 GLB')
            skipped.append(f'{p.name} 读不了，已跳过。要用就先导出 PDF、OBJ 或 GLB')
            continue
        rows.append(dict(name=f'input-{i}',path=str(p.resolve()),sha256=digest(p),type=ext))
    return rows

def originals(pack,ws):
    if 'inputs' in pack:return pack['inputs']
    root=Path(pack.get('input_dir',ws/'run'))
    paths=[root/'assets/input.glb',*sorted((root/'images').glob('*'))]
    paths.extend(sorted(f for f in root.glob('*') if f.suffix.lower()[1:] in TEXT))
    return inventory(p for p in paths if p.is_file())

def pdf(path,root):
    try: import fitz
    except ImportError:
        # 当命令执行，不依赖本机的脚本策略；路径走环境变量，免去引号问题。
        body=Path(__file__).with_name('pdf.ps1').read_text(encoding='utf-8-sig')
        env={**os.environ,'SIMBIM_PDF':str(Path(path).resolve()),'SIMBIM_OUT':str(Path(root).resolve())}
        r=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command','& {'+body+'} -Source $env:SIMBIM_PDF -Destination $env:SIMBIM_OUT'],env=env,capture_output=True)
        if r.returncode or not list(root.glob('*.png')): raise ValueError('PDF 打不开 '+Path(path).name+' '+r.stderr.decode('utf-8','replace')[-200:])
        if shutil.which('pdftotext'):
            subprocess.run(['pdftotext','-layout','-enc','UTF-8',path,root/'text.txt'],check=False)
        text=(root/'text.txt').read_text(encoding='utf8',errors='replace').split('\f') if (root/'text.txt').is_file() else []
        for i in range(1,1+len(list(root.glob('*.png')))):
            (root/f'{i}.txt').write_text(text[i-1] if i<=len(text) else '',encoding='utf8')
    else:
        with fitz.open(path) as doc:
            for i,p in enumerate(doc,1):
                (root/f'{i}.txt').write_text(p.get_text(),encoding='utf8')
                p.get_pixmap(matrix=fitz.Matrix(*(2*[3000/max(p.rect.width,p.rect.height)]))).save(root/f'{i}.png')

def convert(doc,out):
    import numpy as np,prepare
    path=Path(doc['path'])
    root=out/'read'/doc['name']
    root.mkdir(parents=True,exist_ok=True)
    ext=doc['type']
    if ext in IMAGES:
        with Image.open(path) as im:
            for i in range(getattr(im,'n_frames',1)):
                im.seek(i)
                # 相片只需供首条消息阅读，原件仍在输入目录。避免先写整张 PNG 再重压。
                frame=ImageOps.exif_transpose(im).convert('RGB')
                tiny=frame.copy() if max(frame.size)<512 else frame.resize((256,256))
                dark=np.asarray(tiny.convert('L'))<205
                photo=bool(dark.mean()>.68 and np.unique(np.asarray(tiny.convert('L'))).size>160)
                if photo:
                    doc['photo']=True
                    frame.thumbnail((1600,1600))
                name=f"{doc['name']}-{i+1}"
                target=out/'raw/images'/(name+'.webp')
                frame.save(target,quality=89 if photo else 95,method=1)
                doc.setdefault('deskew',{})[f'{i+1}.png']=0 if photo else prepare.skew(np.asarray(frame.convert('L')))
    elif ext in TEXT:
        raw=path.read_bytes()
        try:t=raw.decode('utf-16' if raw.startswith((b'\xff\xfe',b'\xfe\xff')) else 'utf-8-sig')
        except UnicodeDecodeError:t=raw.decode('gb18030')
        (root/'text.txt').write_bytes(t.encode())
    elif ext=='pdf':pdf(path,root)
    elif ext=='docx':
        import io
        with ZipFile(path) as z:
            for name in z.namelist():
                if name.startswith(('word/document.','word/header','word/footer','word/footnotes','word/endnotes')) and name.endswith('.xml'):
                    xml=ElementTree.fromstring(z.read(name))
                    (root/(Path(name).stem+'.txt')).write_text('\n'.join(''.join(n.text or '' for n in p.findall('.//{*}t')) for p in xml.findall('.//{*}p')),encoding='utf8')
                elif name.startswith('word/media/'):
                    raw=z.read(name)
                    try:
                        with Image.open(io.BytesIO(raw)) as im: im.convert('RGB').save(root/(Path(name).name+'.png'))
                    except OSError: (root/Path(name).name).write_bytes(raw)
    elif ext=='obj':
        import trimesh
        scene=trimesh.load_scene(path,skip_materials=True)
        doc['height_candidates_m']={u:[round(float(v)*k,4) for v in scene.extents] for u,k in
                                   dict(mm=.001,cm=.01,m=1,inch=.0254,ft=.3048).items()}
        scene.export(str(root/'model.glb'))
    for p in list(root.glob('*.png')):
        with Image.open(p) as im:
            target=out/'raw/images'/f"{doc['name']}-{p.name}"
            im.convert('RGB').save(target.with_suffix('.webp'),quality=90,method=1)
            tilt=prepare.skew(np.asarray(im.convert('L')))
            doc.setdefault('deskew',{})[p.name]=tilt
        p.unlink()
    doc['files']=[str(f.relative_to(out).as_posix()) for f in sorted(root.iterdir())]+[str(f.relative_to(out).as_posix()) for f in sorted((out/'raw/images').glob(doc['name']+'-*'))]

def prepare_inputs(argv):
    import argparse,prepare
    from concurrent.futures import ThreadPoolExecutor
    parser=argparse.ArgumentParser()
    parser.add_argument('files',nargs='*',type=Path)
    parser.add_argument('--text',action='append',default=[])
    parser.add_argument('--omit-originals',action='store_true')
    parser.add_argument('--aligned',action='store_true')
    parser.add_argument('--obj-unit',choices=['mm','cm','m','inch','ft'])
    parser.add_argument('--obj-up',choices=['Y','Z'])
    args=parser.parse_intermixed_args(argv)
    files=[p for f in args.files for p in (sorted(x for x in f.rglob('*') if x.is_file()) if f.is_dir() else [f])]
    out=Path('pack')
    out.mkdir(exist_ok=True)
    words=[dict(id=f'Q{i}',time=stamp(),text=t) for i,t in enumerate(args.text,1)]
    prepare.write(out/'intake.json',dict(said=words,startup=dict(guide_sha256=digest(Path(__file__).resolve().parents[1]/'agent_brief.md'))))
    skipped=[]
    docs=inventory(files,skipped)
    raw=out/'raw'
    for d in ['raw','read']:
        if (out/d).exists():shutil.rmtree(out/d)
    (raw/'images').mkdir(parents=True)
    with ThreadPoolExecutor() as pool:list(pool.map(lambda d:convert(d,out),docs))
    meshes=[Path(d['path']) for d in docs if d['type']=='glb']
    notes=list(skipped)
    neutral=False
    original_reference=None
    for d in docs:
        if d['type']!='obj':continue
        if args.obj_unit and args.obj_up:
            import trimesh,numpy as np
            scene=trimesh.load_scene(out/'read'/d['name']/'model.glb')
            scene=scene.scaled(dict(mm=.001,cm=.01,m=1,inch=.0254,ft=.3048)[args.obj_unit])
            if args.obj_up=='Z':scene.apply_transform(trimesh.transformations.rotation_matrix(-np.pi/2,[1,0,0]))
            target=raw/(d['name']+'.glb')
            scene.export(str(target));meshes.append(target)
            d.update(unit=args.obj_unit,up=args.obj_up)
        else:notes.append(f"{d['name']} 各单位 XYZ 尺寸（米）{d['height_candidates_m']}，核后补 --obj-unit 和 --obj-up")
    if len(meshes)>1 and not args.aligned:
        notes.append('多网格未确认同坐标，分别查原件，核准后加 --aligned 再备料。')
    elif meshes:
        (raw/'assets').mkdir()
        target=raw/'assets/input.glb'
        if len(meshes)==1:shutil.copyfile(meshes[0],target)
        else:
            import trimesh
            combined=trimesh.Scene()
            for file in meshes:
                for mesh in trimesh.load_scene(file).dump():combined.add_geometry(mesh)
            combined.export(str(target))
        # 只给无贴图构件配中性预览，不把预览颜色当作材料证据。
        try:prepare.MeshObservation(target)
        except ValueError as exc:
            if not any(k in str(exc) for k in ('UV','base-color texture')):raise
            import numpy as np,trimesh
            original_reference=prepare.site_info.reference({},prepare.site_info.header(target))
            neutral=True
            scene=trimesh.load_scene(target)
            for mesh in scene.geometry.values():
                if mesh.visual.kind!='texture' or getattr(mesh.visual,'uv',None) is None or not any(
                    getattr(mesh.visual.material,k,None) is not None for k in ('image','baseColorTexture')):
                    mesh.visual=trimesh.visual.TextureVisuals(uv=np.zeros((len(mesh.vertices),2)),
                        image=Image.new('RGB',(2,2),(193,193,193)))
            scene.export(str(target))
            notes.append('无贴图构件以中性灰预览，不能作为外表证据。')
    # 原图名和明确写出的用途随转换件传入，供标题、剖面和照片提示使用。
    captions={}
    for d in docs:
        for file in d['files']:
            key=Path(file).name
            if (raw/'images'/key).is_file():captions[key]=Path(d['path']).name
    prepare.write(raw/'captions.json',captions)
    prepare.write(raw/'inputs.json',dict(photos=[v for d in docs if d.get('photo') for v in captions if v.startswith(d['name']+'-')]))
    pack=prepare.build(raw,out)
    if neutral:
        frame=pack['mesh_frame']
        if original_reference.get('grid'):
            pack['bearings']=prepare.bearings({},frame['yaw_degrees'],original_reference)
        mesh=prepare.MeshObservation(raw/'assets/input.glb')
        sides=set()
        for part,v,_ in mesh._operation_parts(frame['yaw_degrees'],None)[0]:
            if part.texture.size==(2,2) and np.all(np.asarray(part.texture)[:,:,:3]==193):continue
            t=v[part.faces]
            n=np.cross(t[:,1]-t[:,0],t[:,2]-t[:,0])
            for side,direction in prepare.SIDES.items():
                if np.any(n@direction>np.abs(n[:,2])):sides.add(side)
        pack['textured_sides']=sorted(sides)
    if len(meshes)==1 and not neutral and meshes[0].suffix.lower()=='.glb' and not meshes[0].is_relative_to(raw):
        pack['mesh_path']=str(meshes[0].resolve())
        (raw/'assets/input.glb').unlink()
    # 单帧照片可以直接重读；不在备料里保留全尺寸副本。
    sources={}
    for doc in docs:
        if doc['type'] not in IMAGES:continue
        with Image.open(doc['path']) as im:
            if getattr(im,'n_frames',1)!=1:continue
        file=raw/'images'/(doc['name']+'-1.webp')
        sources[file.name]=doc['path']
        file.unlink(missing_ok=True)
    pack['image_sources']=sources
    pack.update(inputs=docs,said=words,omit_originals=args.omit_originals)
    pack['notes']+=args.text+notes+[f"{d['name']} {Path(d['path']).name}" for d in docs]
    prepare.write(out/'pack.json',pack)
    (out/'pack.md').write_text(prepare.guide(pack),encoding='utf8')
    return pack
