"""Two-beat question generation, independent of model transport."""
import hashlib
from pathlib import Path
import time

import numpy as np
from PIL import Image, ImageDraw

import readers as R
import paper
import reading_common as C
import reading_assets as I
import reading_records as E
import reading_photos as Photos
import level_evidence as L


def question(ws, profile, kind, target, images, context=None, variant=0):
    text = profile['prompts'][kind]
    if context:
        text += '\n' + C.compact(context)
    return dict(kind=kind, target=target, text=text, variant=variant,
                images=[Path(p).resolve().relative_to(ws).as_posix()
                        for p in images if p and Path(p).is_file()])


def manifest(ws, name, questions, state):
    path = ws/'read'/f'{name}.json'
    if path.exists():
        return R.read(path)
    start = time.time()
    profile = state['profile']
    priority = profile['transport']['priority']
    questions.sort(key=lambda q: priority.index(q['kind'])
                   if q['kind'] in priority else 0)
    jobs = []
    for q in questions:
        for rep in range(profile['readers'].get(q['kind'], {}).get('repeats', 1)):
            item = dict(q, variant=rep)
            jobs.append(R.emit(ws, item, profile['transport']['max_tokens'], name))
    result = dict(created=start, generated=time.time(), jobs=jobs)
    R.write(path, result)
    return result


def first(ws, state):
    profile = state['profile']
    a = R.assets(ws, core_span=profile['readers']['core'].get('zoom_m', 38))
    pk, index, other = a
    questions = []
    if E.wording(pk):
        q=question(ws,profile,'user_summary','all',[])
        q['text']+='\n用户原话\n'+E.wording(pk)
        q['text']+='\n图纸原文件名\n'+C.compact(pk.get('captions',{}))
        questions.append(q)
    groups = C.source_drawings(pk)
    photos = {p['id'] for p in Photos.sources(ws, pk)}
    for source in dict.fromkeys([*groups, *pk.get('reading', {})]):
        if source in photos:
            continue
        images = I.facts_images(ws, pk, source, groups.get(source, []))
        if images:
            questions.append(question(ws, profile, 'facts', source, images,
                                      dict(drawings=[d['id'] for d in groups.get(source, [])],original_filename=pk.get('captions',{}).get(source,source))))
    if 'building_use' in profile['readers']:
        gallery=R.montage([info['clean']for info in index.values()],
                          ws/'read/assets/building-use-plans.jpg',2400)
        questions.append(question(ws,profile,'building_use','all',[other['elevations'],gallery],
                                  dict(source_notes=pk.get('notes', []),shortlist={k:profile.get('vocabulary',{}).get(k,k)
                                       for k in C.USES if not k.startswith(('circulation.','void.'))})))
    base = C.baseline_drawing(pk)
    options = C.options(base, pk, ws)
    questions.append(question(ws, profile, 'orientation', base['id'],
                              [index[base['id']]['clean'], other['orientation']],
                              dict(options=options, notes=pk.get('notes', []), street=pk.get('street'))))
    for did, info in index.items():
        d = next(d for d in pk['drawings'] if d['id'] == did)
        for n, crop in enumerate(info['crops']):
            thumb = ws/'read/assets'/f'{did}-locator-{n}.jpg'
            with Image.open(info['clean']) as im:
                im = im.convert('RGB')
                mat = np.linalg.inv(paper.matrix(paper.frame(d)))
                x, y, X, Y = crop['box']
                points = paper.project(mat, [[x, Y], [X, y]])
                ImageDraw.Draw(im).rectangle([*points[0], *points[1]], outline='red', width=5)
                im.thumbnail((1000, 1000))
                im.save(thumb, quality=92)
            questions.append(question(ws, profile, 'core', f'{did}:{n}',
                                      [crop['file'], thumb]))
    R.write(ws/'read/base-options.json', dict(base=base['id'], options=options))
    return manifest(ws, 'beat1', questions, state)


def source_question(ws, profile, pk, resolved, index, source, drawings):
    overlays = []
    options = []
    for d in drawings:
        opts = I.alignment_options(ws, pk, d, resolved)
        overlay = I.alignment_gallery(ws, pk, d, resolved, opts[:1])
        overlays.append(overlay)
        options.append(dict(id=d['id'], up=opts[0]['up'], score=opts[0]['score'],
                            source_box=d.get('source_px')))
    stamp = hashlib.sha256(C.compact(options).encode()).hexdigest()[:10]
    raw = R.montage([index[d['id']]['clean'] for d in drawings],
                    ws/'read/assets'/('source-'+R.plan_key(source)+'-'+stamp+'.jpg'), 2800)
    gallery = R.montage(overlays, ws/'read/assets'/('source-overlay-'+R.plan_key(source)+'-'+stamp+'.jpg'), 2800)
    return question(ws, profile, 'source_choice', source, [raw, gallery], dict(options=options))


def second(ws, state, resolved):
    a = R.assets(ws)
    pk, index, other = a
    pk = C.active_pack(pk, resolved)
    profile = state['profile']
    scopes = C.scope_map(pk, resolved)
    facts = resolved['facts']
    questions = []
    photo_questions = Photos.questions(ws, pk)
    questions.extend(photo_questions)
    choices = C.level_candidates(ws, facts)
    R.write(ws/'read/candidates.json', choices)
    automatic = next((c for c in choices if c.get('automatic')), None)
    if automatic:
        R.write(ws/'read/level-decision.json', dict(choice=automatic['choice'], automatic=True, reason=automatic['decision_reason'],
            evidence=automatic.get('evidence',{}), skipped_ids=automatic.get('skipped_ids',automatic.get('evidence',{}).get('skipped_ids',[])),
            numbering_uncertain=automatic.get('numbering_uncertain',[])))
    else:
        gallery = I.layer_gallery(ws, pk, choices)
        q = question(ws, profile, 'level_choice', 'all',
                              [other['elevations'], gallery],
                              dict(candidates=[dict(choice=o['choice'], rows=C.compressed_levels(o['levels']), hypothesis=o.get('hypothesis'),
                                                    **{k:o[k] for k in ('evidence','provenance','elevation_constraints','basement_note') if k in o}) for o in choices],
                                   facts=C.relevant_facts(facts,{'floor','height','elevation'}),
                                   scopes=scopes, bands=pk.get('storeys'), bounds=pk['bounds']))
        if any('evidence' in c for c in choices):
            q['text'] = q['text'].replace('四份都是数值候选，不是图上结论。', '候选含图注约束和拟合，各行来源见 provenance。')+'\n'+L.INSTRUCTION
        questions.append(q)
    align = {}
    for d in pk['drawings']:
        did = d['id']
        if did != resolved['base']:
            opts = I.alignment_options(ws, pk, d, resolved)
            align[did] = opts
            cfg = profile['readers']['align_choice']
            if len(opts) > 1 and (opts[0]['score'] < cfg['weak_score']
                                  or opts[0]['score']-opts[1]['score'] <= cfg['close_margin']):
                gallery = I.alignment_gallery(ws, pk, d, resolved, opts)
                questions.append(question(ws, profile, 'align_choice', did, [gallery],
                                          dict(options=opts, line_correlations=pk.get('core_angles', []))))
            resolved['ups'][did] = opts[0]['up']
        annotated = I.annotated_plan(ws, d, resolved['cores'][did])
        relevant = facts.get(d['image'], {})
        questions.append(question(ws, profile, 'plan', did, [annotated, index[did]['annotated']],
                                  dict(up=resolved['ups'][did], scope=scopes[did], facts=relevant,
                                       building_context=resolved.get('building_use'),
                                       uses=profile.get('vocabulary', C.USES), blocks=paper.summary(d))))
    for source, drawings in C.source_drawings(pk).items():
        if len(drawings)>1:
            questions.append(source_question(ws, profile, pk, resolved, index, source, drawings))
    for side, name in R.SIDES.items():
        for n, lo, hi, raw, labelled, rows in I.ground_segments(ws, pk, side, profile):
            q = question(ws, profile, 'ground', f'{side}:{n}', [raw, labelled],
                         dict(side=side, interval=[lo, hi], candidates=rows))
            if photo_questions:
                q['text'] += '\n明确实墙写solid并标米段及依据；看不清写unclear。'
            questions.append(q)
        picture = ws/'pack'/f'{name}.jpg'
        if picture.is_file():
            if '"parts"' in profile['prompts']['upper']:
                picture = I.upper_elevation(ws, pk, side)
                context = dict(side=side, ground_top=pk['ground_top'])
            else:
                # Frozen old tasks retain their exact text and image bytes.
                rows = [r for r in R.read(ws/'pack/rows.json') if r.get('side') == side and r.get('kind') != 'opening']
                context = R.candidate_summary(rows, side)
            questions.append(question(ws, profile, 'upper', side, [picture], context))
    # Ask about unpictured spans on the provisional candidate. Final selection
    # binds these by height, so these questions do not wait for the layer vote.
    from declare import ids
    covered = set()
    for value in scopes.values():
        try:
            covered.update(ids(value))
        except (ValueError, TypeError):
            pass
    planning_choices = [automatic] if automatic else choices
    row_lookup = {row[0]:row for row in C.compressed_levels(planning_choices[0]['levels'])}
    for choice in planning_choices[1:]:
        for row in C.compressed_levels(choice['levels']):
            row_lookup.setdefault(row[0], row)
    rows = sorted(row_lookup.values(), key=lambda row: row[1])
    runs, run = [], []
    previous = None
    bands = pk.get('storeys', [])
    for row in rows:
        if row[0] not in covered:
            zone = ('ground' if row[0] == 'G' else 'roof' if row[0].startswith(('R', 'PH'))
                    else tuple(i for i, band in enumerate(bands) if band['z'][0] <= row[1] < band['z'][1]))
            config=profile['readers']['missing_use']
            if run and (zone != previous or len(run)>=config.get('max_levels',3)
                        or row[1]+row[2]-run[0][1]>config.get('max_span_m',12)):
                runs.append(run)
                run = []
            run.append(row)
            previous = zone
        elif run:
            runs.append(run)
            run = []
    if run:
        runs.append(run)
    missing = []
    template_gallery = R.montage([index[d['id']]['annotated'] for d in pk['drawings']],
                                 ws/'read/assets/missing-plan-options.jpg', 2400)
    for n, run in enumerate(runs):
        lo, hi = run[0][1], run[-1][1]+run[-1][2]
        info = dict(id=str(n), z=[lo, hi], levels=[r[0] for r in run])
        missing.append(info)
        band = I.facade_band(ws, pk, lo, hi, 'missing-'+str(n))
        questions.append(question(ws, profile, 'missing_use', str(n), [band, template_gallery],
                                  dict(segment=info,building_context=resolved.get('building_use'), facts=C.relevant_facts(facts,{'floor','height','elevation','use'}), neighboring_scopes=scopes,
                                       geometry_options=dict(mesh_z_range=[pk['bounds'][0][2],pk['bounds'][1][2]],
                                                             reference_outline='mesh@'+str(round(max(0, pk['ground_top']/2),3))),
                                       shortlist={k:profile.get('vocabulary',{}).get(k,k)for k in C.USES}, choices=[dict(id=d['id'], matched_z=next(
                                           (o['z'] for o in pk['outlines'] if o['id']==d['candidates'][0].get('outline')), None))
                                           for d in pk['drawings']])))
    resolved.update(alignment=align, missing_segments=missing)
    R.write(ws/'read/resolved.json', resolved)
    return manifest(ws, 'beat2', questions, state)
