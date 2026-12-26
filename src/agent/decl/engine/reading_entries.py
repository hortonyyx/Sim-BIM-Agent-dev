"""Recover explicit locations and ask once about only the entries still missing one."""
from copy import deepcopy
import json
import re
import readers as R


def role(spec):
    import merge as M
    value=spec[0] if isinstance(spec,list) and spec else spec.get('role',spec.get('function')) if isinstance(spec,dict) else spec
    return value if M.usable(value) else None


def named_blocks(name, drawing):
    import blocks
    groups=re.findall(r'[\[（(【]([^\]）)】]+)[\]）)】]',name)
    groups+=re.findall(r'([0-9]+(?:\s*[、,，]\s*[0-9]+)*)\s*(?:号?块|段)',name)
    tokens=[]
    for group in groups:
        try:tokens+=list(blocks.numbers(group))
        except ValueError:continue
    tokens=list(dict.fromkeys(tokens))
    index={str(b['id']) for b in drawing.get('blocks',[])}
    return tokens if tokens and all(t in index for t in tokens) else []


def occupied(plan):
    import blocks
    found={}
    for key,value in plan.get('use',{}).items() if isinstance(plan.get('use'),dict) else []:
        try:
            for token in blocks.numbers(key):found[token]=value
        except ValueError:pass
    for spec in plan.get('rooms',{}).values():
        if isinstance(spec,dict) and 'blocks' in spec:
            try:
                for token in blocks.numbers(spec['blocks']):found.setdefault(token,role(spec))
            except ValueError:pass
    return found


def prepare(result, drawing):
    import merge as M
    from declare import role_name,canonical
    plan=result['plan'];taken=occupied(plan)
    for name,spec in list(plan['rooms'].items()):
        use=role(spec)
        rest=isinstance(spec,list) and len(spec)==2 and spec[1]=='rest'
        channel=use and (canonical(use).startswith('circulation.') or role_name(use) in ('corridor','lobby'))
        special=use and not channel and (result.get('major_use') or plan.get('draft') or canonical(use).startswith(('stair.','shaft.','plant.','service.toilet')) or role_name(use) in ('stairwell','shaft','restroom','electrical/mechanical'))
        primary={canonical(v) for v in (result.get('major_use'),plan.get('draft')) if M.usable(v)}
        wrong=rest and special and canonical(use) not in primary
        tokens=named_blocks(name,drawing)
        if use and tokens and (rest or not M.valid_room(spec)) and all(taken.get(t,use)==use for t in tokens):
            plan['rooms'][name]=dict(role=use,blocks=tokens,merge=True)
        elif wrong:
            plan['rooms'].pop(name)
            pending(result,name,spec,'其余空间不能用这个用途填满；缺位置')


def pending(result,name,spec,why):
    item=dict(name=str(name),role=role(spec),reason=why)
    if item not in result.setdefault('pending_entries',[]):result['pending_entries'].append(item)


def apply(value, answer, drawing):
    """Only fill requested names/tokens; existing valid declarations always win."""
    import merge as M
    result=deepcopy(value);plan=result['plan'];taken=occupied(plan)
    wanted={r['name']:r for r in value.get('pending_entries',[])}
    source=answer if isinstance(answer,dict) else {}
    rawrooms=source.get('rooms',{})
    rawuse=source.get('use',{})
    rawrooms={n:s for n,s in rawrooms.items() if n in wanted} if isinstance(rawrooms,dict) else {}
    allowed={t for n in wanted for t in named_blocks(n,drawing)}
    rawuse={k:v for k,v in rawuse.items() if safe_numbers(k) and (set(safe_numbers(k))<=allowed or
        sum(item['role'] in (None,v) for item in wanted.values())==1)} if isinstance(rawuse,dict) else {}
    try:
        normalized=M.plan_answer(dict(major_use=value.get('major_use'),plan=dict(rooms=rawrooms,use=rawuse)),drawing)
        if drawing.get('paper') or drawing.get('candidates'):
            from reading_votes import off_sheet
            off_sheet(normalized['plan'],drawing,True)
    except (ValueError,TypeError,KeyError,AttributeError):normalized=dict(plan=dict(rooms={},use={}))
    remaining=set(wanted)
    for name,spec in normalized['plan']['rooms'].items():
        use=role(spec)
        tokens=spec.get('blocks',[]) if isinstance(spec,dict) else []
        if any(t in taken and taken[t]!=use for t in tokens):continue
        if name in plan['rooms']:continue
        if isinstance(spec,list) and len(spec)==2 and spec[1]=='rest':continue
        plan['rooms'][name]=spec;remaining.discard(name)
        for t in tokens:taken[t]=use
    for key,use in normalized['plan'].get('use',{}).items():
        tokens=safe_numbers(key)
        if not tokens or any(t in taken and taken[t]!=use for t in tokens):continue
        for t in tokens:plan.setdefault('use',{}).setdefault(t,use)
        for name in list(remaining):
            if set(named_blocks(name,drawing)) and set(named_blocks(name,drawing))<=set(tokens) and wanted[name]['role'] in (None,use):remaining.remove(name)
        matching=[n for n in remaining if wanted[n]['role'] in (None,use)]
        if len(matching)==1:remaining.remove(matching[0])
    result['pending_entries']=[wanted[n] for n in wanted if n in remaining]
    for name in remaining:
        message='补位置后仍未采用：'+name+'。改法：对照原图核边界或块号'
        result.setdefault('uncertain',[]).append(message)
        result.setdefault('entry_issues',[]).append(dict(path='rooms.'+name,code='answer_entry',status='待核对',reason=message,action='核对该条的位置'))
    return result


def safe_numbers(value):
    import blocks
    try:return list(blocks.numbers(value))
    except (ValueError,TypeError):return []


def collect(ws,state,rows):
    pack=R.read(ws/'pack/pack.json');path=ws/'read/beat2-entries.json'
    if not path.exists():
        jobs=[];seen=set()
        for row in rows:
            if row['job']['kind']!='plan' or not row['value'].get('pending_entries'):continue
            job=row['job'];drawing=next(d for d in pack['drawings'] if d['id']==job['target'])
            if job['target'] in seen:continue
            seen.add(job['target']);items=[]
            for other in rows:
                if other['job']['kind']=='plan' and other['job']['target']==job['target']:
                    for item in other['value'].get('pending_entries',[]):
                        if item not in items:items.append(item)
            text='这几条还缺位置，请只补它们，别改其他条。图上找不到就不写。\n'+json.dumps(items,ensure_ascii=False)
            text+='\n只回 {"rooms":{"原名字":["用途代码",x,y,X,Y]},"use":{"块号":"用途代码"}}；也可用 rooms 的 role、blocks 写位置。'
            # The original pictures, with the original compact block table once.
            text+='\n块号：'+str(next((line.split('"blocks":',1)[1].split('}',1)[0] for line in job['text'].splitlines() if '"blocks":' in line and '"uses":' in line),'、'.join(str(b['id']) for b in drawing.get('blocks',[]))))
            jobs.append(R.emit(ws,dict(kind='plan_entries',target=job['target'],variant=job['variant'],text=text,images=job['images'],entries=items),state['profile']['transport']['max_tokens'],'entries'))
        R.write(path,dict(jobs=jobs))
    answers,missing=R.collect(ws,R.read(path))
    if missing:return rows,missing
    for row in rows:
        if row['job']['kind']!='plan':continue
        answer=next((a for a in answers if a['job']['target']==row['job']['target']),None)
        if answer:
            drawing=next(d for d in pack['drawings'] if d['id']==row['job']['target'])
            row['value']=apply(row['value'],answer.get('value') if not answer.get('error') else {},drawing)
    return rows,[]
