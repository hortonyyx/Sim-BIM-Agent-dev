"""go.py prompt | go.py prepare [run目录] | go.py fit 图名 u0,v0,u1,v1 [逆时针度数] | go.py building.json | go.py look S 0-15 | go.py look plan x,y,X,Y"""
from time import perf_counter
START=perf_counter()
import sys,json,re
from pathlib import Path
import prepare

def save(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,allow_nan=False),encoding='utf-8-sig')

def examples(data,project):
    # 示例原文由说明书维护。只检查占位名和示例句，避免匹配正常用途或参数。
    brief=Path(__file__).resolve().parents[1]/'agent_brief.md'
    if not brief.exists(): return []
    sample=brief.read_text(encoding='utf-8-sig')
    words=re.findall(r'「([^」]+)」',sample)
    words.extend(re.findall(r'"why"\s*:\s*"([^"]+)"',sample))
    for phrase in re.findall(r'"notes"\s*:\s*\[([^\]]+)\]',sample):
        words.extend(re.findall(r'"([^"]+)"',phrase))
    raw=json.dumps(data,ensure_ascii=False)
    return [w for w in words if w in raw and w not in str(project)]


def annotate(b,m):
    import check
    def digest(): return check._digest({k:v for k,v in m.items() if k!='source_model_sha256'})
    if not (b.pack.get('project') or b.pack.get('bearings') or b.aperture_details): return
    if m['source_model_sha256']!=digest(): raise ValueError('内核输出摘要不匹配')
    if b.pack.get('project'): m['project']=b.pack['project']
    bearing=b.pack.get('bearings') or {}
    if bearing.get('true_deg'):
        m['coordinate_system']['north_axis']=dict(value_deg=bearing['true_deg']['N'],source=bearing['source'])
    if bearing: m['coordinate_system']['bearings']=bearing
    details=b.aperture_details
    by_id={o['id']:o for o in m['openings']}
    louvers=set()
    for oid,info in details.items():
        if oid not in by_id:
            b.errors.append('洞口用途未绑定，请核对 '+oid)
            continue
        by_id[oid].update(info)
        if info['kind']=='louver':
            louvers.add(oid)
            by_id[oid]['connectivity']=None
    if louvers:
        m['connections']=[c for c in m['connections'] if c['opening_id'] not in louvers]
    if details:
        b.stats['opening_details']=details
        for c in m['connections']:
            if c['opening_id'] in details: c.update(details[c['opening_id']])
    m['source_model_sha256']=digest()
    b.verified_model=True


def run(path):
    import review,facade,declare,drafts,kernel
    ws=path.resolve().parent
    review.CORE='core.png'
    for old in ws.glob('core*.png'):
        # 看图工具还占着时留着旧图，新图另起名字。
        try:old.unlink()
        except PermissionError:review.CORE=f'core-{perf_counter():.0f}.png'
    audit=ws/'audit'
    audit.mkdir(exist_ok=True)
    history=audit/'history.jsonl'
    b=None
    best=drafts.load_best(ws)
    attempt=1+len(history.read_text(encoding='utf-8-sig').splitlines()) if history.exists() else 1
    stats=dict(seconds={},kernel_ok=False,published=False,attempt=attempt)
    try:told=set(json.loads((audit/'result.json').read_text(encoding='utf-8-sig')).get('summary') or [])
    except (OSError,ValueError,AttributeError):told=set()
    (audit/'exception.txt').unlink(missing_ok=True)
    (audit/'reports.json').unlink(missing_ok=True)
    (audit/'moves.json').unlink(missing_ok=True)
    must,review_list=[],[]
    start=last=perf_counter()
    def mark(name):
        nonlocal last
        now=perf_counter()
        stats['seconds'][name]=round(now-last,3)
        last=now
    mark('startup')
    try:
        pack=prepare.read(ws/'pack/pack.json') if (ws/'pack/pack.json').exists() else dict(drawings=[],bounds=None,facts={},outlines=[],mesh_frame=None)
        data=prepare.read(path)
        if not isinstance(data,dict): raise ValueError('根节点请写为 JSON 对象')
        import syntax
        lost=syntax.restore_text(ws,data)
        if not pack.get('project'):
            records=[prepare.read(Path(pack.get('input_dir',ws/'run'))/f) for f in ('building_input.json','project.json','inputs.json') if (Path(pack.get('input_dir',ws/'run'))/f).exists()]
            pack['project']=prepare.site_info.identity(*records)
        import ledger
        config=ledger.prepare(ws,pack,data)
        prepare.resolve_north(pack,config,ws)
        import rescue
        notes=rescue.defaults(data,pack)
        rows=ws/'pack/rows.json'
        if rows.is_file():
            import regular
            pack['_bands']=list(regular.intervals(prepare.read(rows)))
        settled=prepare.read(audit/'settled.json') if (audit/'settled.json').is_file() else None
        b=declare.Building(data,pack,config.get('facts'),settled=settled) if settled is not None else declare.Building(data,pack,config.get('facts'))
        import settle
        moves=settle.record(b)
        if moves:save(audit/'moves.json',moves)
        b.review.extend(notes)
        b.data['delivery']=config
        copied=examples({k:v for k,v in data.items() if k!='delivery'},pack['project'])
        if copied: b.review.append('声明疑似照抄说明书示例，请核对或删除 '+'、'.join(copied))
        must,review_list=b.errors,b.review
        reports={name:p['c']['anchor_report'] for name,p in b.plans.items()
                 if p.get('c') and p['c'].get('anchor_report')}
        if reports:
            stats['anchor_reports']=reports
            review_list.extend(f'{name} {msg}' for name,msg in reports.items())
        stats.update(b.stats)
        mark('parse')
        if b.levels and all(l['template'] in b.plans for l in b.levels):
            import core_enclosure
            core_enclosure.configure(b,ws)
            b.layout()
            import public
            public.apply(b,ws/'pack')
            try:public.margins(b)
            except public.sh.errors.GEOSException:pass
            rescue.prepare_layouts(b)
            import authoring
            authoring.part_hint(b)
            import room_audit,core_match
            core_match.audit(b)
            for layout in {id(l['layout']):l['layout'] for l in b.levels}.values():
                try:room_audit.inspect(b,layout,ws/'pack')
                except Exception:review_list.append('请对图核单元块，自动比对未完成')
            mark('partition')
            facade.openings(b,ws/'pack')
            rescue.soft(b)
            core_enclosure.audit(b)
            # 解析期错误已经分流，保留后续核数结果。
            must=b.errors=list(b.errors)
            if lost:must.insert(0,f'中文变成了问号，如 {lost[0][:20]}，共 {len(lost)} 处，是经管道改文件丢的。先用 Set-Content -Encoding UTF8 把脚本存成文件再运行，补回这些名字')
            import bands
            bands.assess(b,ws/'pack')
            mark('openings')
            r=review.scene(b)
            if not pack['bounds']:
                box=[p['out'].bounds for p in b.plans.values()]
                pack['bounds']=[[min(t[0] for t in box),min(t[1] for t in box),0],
                                [max(t[2] for t in box),max(t[3] for t in box),max(l['z']+l['height'] for l in b.levels)]]
            save(audit/'scene.json',r)
            if ws!=Path.cwd() and ws.is_relative_to(Path.cwd()):
                save(Path.cwd()/'.last-decl.json',str(ws.relative_to(Path.cwd())))
            save(audit/'bounds.json',pack['bounds'])
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor() as pool:
                preview=pool.submit(review.pictures,ws,pack,r)
                mark('overlays')
                if not must:
                    plan=b.declaration()
                    mark('expand')
                    m,rep=rescue.compile_building(b,plan,ws)
                    stats['compiler']=rep.get('timings',{})
                    mark('geometry')
                    stats['kernel_ok']=rep['source_geometry_ready']
                    if not stats['kernel_ok']:
                        stats['kernel_issues']=list(kernel.translate(b,plan,rep))
                        must.extend(stats['kernel_issues'])
                if stats['kernel_ok']:
                    annotate(b,m)
                    if not must:save(audit/'source_model.json',m)
                    stats.update(validation=m['validation']['status'],openings_count=len(m['openings']))
                    try:
                        review.audit(b,m,ws/'pack')
                        import hints
                        hints.facades(b,ws/'pack',r,facade.SIDES)
                    except Exception as exc:
                        review_list.append('辅助复核未完成，请核对楼层、图纸与声明数量')
                        stats['audit_error']='辅助复核未完成'
                    rescue.advisories(b)
                    stats.update(b.stats)
                    mark('check')
                    if not must:
                        import delivery
                        delivery.publish(ws,b,m)
                        stats['published']=not must
                        rescue.finish(b,stats)
                        if stats['published'] and ('retries' in stats['rescue'] or 'delivery_retries' in stats['rescue']):
                            try:
                                r=review.scene(b)
                                save(audit/'scene.json',r)
                                preview.result()
                                review.pictures(ws,pack,r)
                            except Exception:review_list.append('构件修复后叠图更新失败，请查看成品')
                        mark('write')
                try:preview.result()
                except Exception:review_list.append('叠图生成失败，请核对配准及图纸')
    except json.JSONDecodeError as e:
        must.append(f'请修正 JSON 第 {e.lineno} 行第 {e.colno} 列的标点或引号')
    except Exception as exc:
        import traceback
        (audit/'exception.txt').write_text(traceback.format_exc(),encoding='utf8')
        stats['exception']='当前步骤未完成'
        phase=next(reversed(stats['seconds']))
        hint={'startup':'声明字段类型、楼层和备料','parse':'房间和核心筒的坐标','partition':'门窗范围和房名',
              'openings':'图纸及配准坐标','overlays':'房名、核心筒和连续层高','expand':'几何边界和门窗位置',
              'geometry':'楼层、数量和洞口'}.get(phase,'备料、贴图和文件写入')
        from syntax import InputError
        must.append(str(exc) if isinstance(exc,InputError) else '请检查'+hint+'，核对本次改动的范围与坐标')
    if 'overlays' not in stats['seconds']:
        # Never leave a stale success preview after a malformed edit.
        from PIL import Image, ImageDraw
        for file in ('plan.png','facades.jpg'):
            im=Image.new('RGB',(850,80),'white')
            ImageDraw.Draw(im).text((22,22),'Invalid declaration - no current geometry. See audit/result.json',fill='red',font_size=23)
            im.save(ws/file)
        save(audit/'scene.json',{})
    if b and config['warn']:
        review_list.append('账目已补默认或略过无效项，涉及'+'、'.join(sorted(config['warn'])))
    import reading_policy
    if reading_policy.active(ws):
        stats.update(errors=list(must), review=list(review_list))
        reading_policy.classify(ws, stats)
        import reading_units
        reading_units.recount(ws, stats)
        must, review_list = stats['errors'], stats['review']
        # 内部问题清单留在运行夹，不是交给用户的模型资源。
    if b and must and getattr(b,'clipping_causes',None):must[0]='；'.join(dict.fromkeys(b.clipping_causes))+'。'+must[0]
    must=list(dict.fromkeys(must))
    stats['content']=drafts.content(b)
    losses=drafts.compare(stats['content'],best)
    from digest import digest
    review_list=list(dict.fromkeys(losses+review_list))
    stats['summary']=summary=digest(review_list)
    if not stats['published'] and not must:must.append('缺可用楼层。示例 "levels":[{"id":"G","h":3,"plan":"p"}],"plans":{"p":{"rooms":"office.general"}}')
    stats.update(ok=not must,total=round(perf_counter()-start,3),errors=must,review=review_list)
    drafts.record(path.resolve(),stats)
    with (audit/'history.jsonl').open('a',encoding='utf-8-sig') as f:
        f.write(json.dumps({'必须改':must,'请看一眼':review_list},ensure_ascii=False)+'\n')
    print(('已发布 out' if stats['published'] else '未发布，保留原 out')+f" · 必须改 {len(must)} · {stats['total']:g} 秒")
    for s in must:print('必须改 · '+' '.join(s.splitlines()))
    # 和上次一字不差的提醒只报个数，免得每次落地都重看一遍。
    again=sum(s in told for s in summary)
    for s in summary:
        if s not in told:print('请看一眼 · '+s)
    if again:print(f'请看一眼 · 另有 {again} 条和上次一样，核过的不用再管')
    shown=[str(ws/n) for n in (review.CORE,'plan.png','facades.jpg') if (ws/n).is_file()]
    if shown:print('图 · 一轮里一起打开 '+' '.join(shown))
    return int(not stats['published'])

def main():
    if sys.argv[1:2]==['next']:
        import twobeat
        twobeat.main(sys.argv[2:])
    elif sys.argv[1:2]==['prompt']:
        print(prepare.prompt(Path('pack')))
    elif sys.argv[1:2]==['intake'] or (sys.argv[1:2]==['prepare'] and len(sys.argv)>2 and
            (len(sys.argv)>3 or sys.argv[2].startswith('-') or Path(sys.argv[2]).is_file() or
             not any((Path(sys.argv[2])/n).exists() for n in ('inputs.json','images','assets','building_input.json')))):
        import intake
        print(prepare.guide(intake.prepare_inputs(sys.argv[2:])))
    elif sys.argv[1:2]==['prepare']:
        if len(sys.argv)>3: sys.exit(__doc__)
        pack=prepare.build(Path(sys.argv[2]) if len(sys.argv)==3 else Path('run'))
        print(prepare.guide(pack))
        print(f"备料完成，先看 pack/pack.md 中的图片。{perf_counter()-START:.2f} 秒")
    elif sys.argv[1:2]==['fit']:
        if len(sys.argv) not in (4,5): sys.exit(__doc__)
        try:
            d=prepare.fit(*sys.argv[2:])
        except FileNotFoundError: sys.exit('请在有 run 和 pack 的目录运行 fit')
        except (ValueError,OverflowError) as e: sys.exit('补框失败，核对原图名、像素框和转角。'+(str(e) if re.match('[一-龥]',str(e)) else ''))
        print(prepare.describe(d))
        print(f"看 pack/{d['id']}-1.jpg，耗时 {perf_counter()-START:.2f} 秒")
    elif len(sys.argv)==4 and sys.argv[1]=='look':
        import review
        current=Path.cwd()
        if not (current/'pack/pack.json').exists() and not (current/'audit/scene.json').exists() and (current/'.last-decl.json').exists():
            candidate=(current/prepare.read(current/'.last-decl.json')).resolve()
            if candidate.is_relative_to(current): current=candidate
        try: review.look(current,*sys.argv[2:])
        except (ValueError,KeyError,FileNotFoundError) as exc: sys.exit('请检查备料、图号和范围。'+(str(exc) if re.match('[一-龥]',str(exc)) else ''))
    elif len(sys.argv)==4 and sys.argv[1]=='settle':
        # 子版开工前，把父版挪过的坐标写回声明，并记下这一版是改单还是复核。
        import settle
        data=prepare.read('building.json'); moves=Path(sys.argv[3])
        if moves.is_file():
            data=settle.settle(data,prepare.read(moves)); prepare.write(Path('building.json'),data)
        Path('audit').mkdir(exist_ok=True); save(Path('audit/settled.json'),settle.snapshot(data,sys.argv[2]))
    elif len(sys.argv)==2: sys.exit(run(Path(sys.argv[1])))
    else: sys.exit(__doc__)
