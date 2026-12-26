"""User wording, authoritative drawing bindings and readable declaration records."""
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
import math
import re

import readers as R


@lru_cache(maxsize=8)
def _load(path, stamp, size):
    return R.read(path)


def cached(path):
    stat=path.stat()
    return _load(str(path),stat.st_mtime_ns,stat.st_size)


def said(pk):
    rows=pk.get('said') or []
    if isinstance(rows,str):rows=[rows]
    return [(str(row.get('id') or f'Q{i}'),row.get('text','')) if isinstance(row,dict) else (f'Q{i}',row)
            for i,row in enumerate(rows,1) if isinstance(row,(dict,str))]


def wording(pk):
    return '\n\n'.join(ident+'\n'+text for ident,text in said(pk) if isinstance(text,str) and text)


def concrete(items):
    return [item for item in items or [] if item.get('kind') in ('fact','want','guess')]


def add_context(ws, job):
    """Quote the user once their wording is sorted, and only when it says something to build by."""
    path=ws/'read/resolved.json'
    if job.get('user_context_added') or not path.exists():return job
    policy=cached(ws/'read/state.json')['profile'].get('user_words',{})
    items=concrete(cached(path).get('user_items'))
    if job['kind'] not in policy.get('kinds',[]) or not items:return job
    label=dict(want='要求',fact='事实',guess='猜测')
    job['text']+=('\n用户只说过引号里的话\n「'+wording(cached(ws/'pack/pack.json'))+'」\n'
                  +'\n'.join(label[item['kind']]+'：'+item['say'] for item in items)+'\n'+policy['instruction'])
    job['user_context_added']=True
    return job


def generic(text):
    text=text.strip()
    return bool(re.fullmatch(r'(?:请|麻烦)?(?:按(?:照)?|根据|依据)(?:这些|这套|所给|提供的|上述|附件)?(?:资料|图纸|附件|材料)(?:把)?(?:整栋楼|整栋建筑|整栋|建筑|全楼|楼)?(?:建出来|建立模型|生成模型|建模|建)(?:[，,、 ]*(?:给仿真用|用于仿真))?[。！! ]*|(?:给|做|用于)仿真用?[。！! ]*',text))


def floor_words(text):
    """Floor ids in the user's own words, or nothing when they cannot be read as floors."""
    from declare import ids
    text=re.sub(r'平面图?|图$','',str(text or '')).strip()
    for pattern,name in ((r'地面[层層]?|首[层層]|底[层層]','G'),(r'天台|天面|[屋][顶頂面]','RF'),(r'夹层|夾層|閣樓|阁楼','M'),(r'地下([一二三四五六七八九\d])[层層]',None)):
        text=re.sub(pattern,(lambda m:'B'+str('一二三四五六七八九'.find(m[1])+1 or m[1])) if name is None else name,text)
    try:floors=list(ids(text))
    except (ValueError,TypeError):return []
    return floors if floors and all(re.fullmatch(r'G|[BF]\d+|M\d*|RF\d*|PH\d*',n) for n in floors) else []


def summary(value, pk):
    if not isinstance(value,dict) or not isinstance(value.get('items'),list):raise ValueError('原话整理须返回 items 数组')
    words=dict(said(pk));items=[]
    counts={'floors','basements','height','floor_height','area','rooms','lifts','parking'}
    for raw in value['items']:
        if not isinstance(raw,dict) or raw.get('kind') not in ('name','fact','want','guess') or raw.get('from') not in words or not isinstance(raw.get('say'),str):
            raise ValueError('原话条目须有 say/from/kind，from 必须对应原话编号')
        if not raw['say'].strip() or generic(raw['say']) or generic(words[raw['from']]):continue
        item={k:raw[k].strip() if k=='say' else raw[k] for k in ('say','from','kind')}
        if item['kind']=='want':item['want']=True
        if raw.get('check') and item['kind'] in ('fact','want'):
            check=raw['check']
            if not isinstance(check,dict) or check.keys()-counts-{'levels','part','role'}:raise ValueError('原话 check 字段不符合声明格式')
            if any(type(v) not in (int,float) or not math.isfinite(v) or v<0 for k,v in check.items() if k in counts):
                raise ValueError('原话核数必须是有限的非负数字')
            if check.keys()&counts:item['check']=deepcopy(check)
        if item not in items:items.append(item)
    items+=unsorted(pk,items)
    allowed=set(words)
    bindings={};owners={};order={ident:i for i,(ident,_) in enumerate(said(pk))}
    for binding in sorted(value.get('bindings',[]),key=lambda b:order.get(b.get('from'),-1)):
        if binding.get('from') not in allowed:continue
        name=binding.get('file');matches=[d['id'] for d in pk['drawings'] if name in (d['id'],d['image'],d['file'],pk.get('captions',{}).get(d['image']))]
        floors=floor_words(binding.get('levels'))
        # The sentence itself stays on record; an unreadable pairing is left to the drawings.
        if not matches or not floors:continue
        for floor in floors:owners[floor]=matches
    for floor,matches in owners.items():
        for did in matches:bindings.setdefault(did,[]).append(floor)
    bindings={did:','.join(floors)for did,floors in bindings.items()}
    return dict(items=items,bindings=bindings)


def unsorted(pk, items):
    """Wording that no item covers stays on record as it was said."""
    covered={item['from'] for item in items}
    return [{'say':text.strip(),'from':ident,'kind':'name'} for ident,text in said(pk)
            if text.strip() and not generic(text) and ident not in covered]


def human(text, profile):
    """Readable wording: codes and floor ids become words, internal paths and ids go, printed drawing text stays."""
    text=str(text)
    for code,label in sorted(profile.get('vocabulary',{}).items(),key=lambda kv:-len(kv[0])):text=text.replace(code,label)
    text=re.sub(r'[A-Za-z0-9_-]+(?:[/\\][A-Za-z0-9_.+@-]+)*\.(?:json|jsonl|webp)\b','相关资料',text)
    text=re.sub(r'(?<![A-Za-z0-9_])(?:page|input)-?\d+(?:[-+]\d+)*','所附平面图',text)
    text=re.sub(r'(?<![A-Za-z0-9_])[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+(?![A-Za-z0-9_])','',text)
    text=re.sub(r'(?<![A-Za-z0-9/])G/F(?![A-Za-z0-9])','首层',text)
    text=re.sub(r'(?<![A-Za-z0-9])F(\d+)\s*[-–至、]\s*F?(\d+)(?![0-9.])',r'\1 至 \2 楼',text)
    text=re.sub(r'(?<![A-Za-z0-9])F(\d+)(?![0-9.])',r'\1 楼',text)
    text=re.sub(r'(?<![A-Za-z.])G(?![A-Za-z.])','首层',text);text=re.sub(r'(?<![A-Za-z0-9])RF\d*(?![A-Za-z0-9])','屋顶',text)
    return re.sub(r'(\d+)/(\d+)\s*次',r'\2 次中有 \1 次',text).replace('_','').strip()


def floors_text(levels):
    """F3, F4, F5, F7 -> F3-F5、F7."""
    runs=[]
    for name in levels:
        number=int(name[1:]) if re.fullmatch(r'F\d+',name) else None
        if runs and number is not None and runs[-1][1]==number-1:runs[-1]=[runs[-1][0],number,runs[-1][0]+'-'+name]
        else:runs.append([name,number,name])
    return '、'.join(run[2] for run in runs)


def sentence(text, limit=90):
    """The first statement that gives a reason; “there is no plan” is already in the note itself."""
    if isinstance(text,(list,tuple)):text='；'.join(str(part) for part in text)
    parts=[part.strip() for part in re.split(r'[。；;\n]',re.sub(r'(?:inferred|推断)\s*[：:]\s*|[（(]\s*inferred\s*[)）]','',str(text or ''))) if part.strip()]
    text=next((part for part in parts if not re.search(r'(?:无|没有|缺少?)[^，]{0,8}平面图?(?:，(?:主要)?用途为推断)?$',part)),next(iter(parts),''))
    return text if len(text)<=limit else text[:limit].rstrip('，、 ')+'…'


def differences(rows, facts):
    """What readers said about the user's wording, for the delivered conflicts."""
    own=[i for i,f in enumerate(facts) if re.fullmatch(r'Q\d+',str(f.get('from','')))]
    found=[]
    for row in rows:
        value=row.get('value')
        for text in value.get('uncertain') or [] if isinstance(value,dict) else []:
            if str(text).startswith('原话：') and (say:=str(text)[3:].strip()):
                match=[i for i in own if facts[i]['say'] in say or str(facts[i]['from']) in say]
                found.append(dict(say=say,facts=match or own))
    return found


def order_of(levels):
    from declare import ids
    return [name for level in levels for name in ids(level['id'])]


def floor_notes(notes, levels, profile):
    """How each floor without a drawing was treated; neighbours treated alike share one line."""
    order={name:i for i,name in enumerate(order_of(levels))};merged=[]
    for note in sorted((n for n in notes if n['levels']),key=lambda n:order.get(n['levels'][0],0)):
        last=merged[-1] if merged else None
        if last and (last['plan'],last['use'])==(note['plan'],note['use']) and order.get(note['levels'][0])==order.get(last['levels'][-1],-2)+1:
            last['levels']=last['levels']+note['levels']
        else:merged.append(dict(note))
    vocabulary=profile.get('vocabulary',{});lines=[]
    for note in merged:
        use={'unknown.general':'用途未能确定','void.general':'按露天处理',None:'用途未能确定'}.get(note['use']) or f"按{vocabulary.get(note['use'],note['use'])}处理"
        plan=f"沿用 {note['plan']} 的平面，" if note['plan'] else ''
        lines.append(human(f"{floors_text(note['levels'])} 没有平面图，{plan}{use}。依据：{note['why'] or '结合相邻楼层和立面推断'}",profile))
    return lines


def main_use(plans, key):
    """The use of a plan's undivided space, followed through its reference."""
    seen=set()
    while key in plans and key not in seen:
        seen.add(key);plan=plans[key];rooms=plan.get('rooms')
        roles=[e[0] for e in rooms.values() if isinstance(e,list) and len(e)==2 and e[1]=='rest'] if isinstance(rooms,dict) else [rooms]
        found=next((r for r in [plan.get('draft'),*roles] if isinstance(r,str) and r!='unknown.general'),None)
        if found:return found
        key=plan.get('$ref')
    return None


def records(pk, resolved, rows, profile, levels=()):
    import level_evidence as L
    items=resolved.get('user_items') or unsorted(pk,[])
    facts=[{k:deepcopy(v) for k,v in item.items() if k!='kind'} for item in items if item['kind']!='guess']
    guesses=['用户推测：'+item['say'] for item in items if item['kind']=='guess']
    captions=pk.get('captions',{});order=dict(floor=0,height=1,elevation=1,use=2)
    for source,value in resolved.get('facts',{}).items():
        chosen=[]
        for fact in sorted((f for f in value.get('facts',[]) if isinstance(f,dict) and f.get('kind') in order),key=lambda f:-1 if f.get('quantity')=='floor_height' else order[f['kind']]):
            text,where=(' '.join(str(fact.get(k) or '').split()) for k in ('text','levels'))
            if not text or len(text)>60:continue
            row={'say':'图上写明：'+text+(f'（{where}）' if where and where not in text else ''),'from':captions.get(source,source)}
            if fact.get('quantity')=='floor_height' and (height:=L.metres(fact)) and (scope:=L.names(fact.get('scope_ids'))):
                row['check']=dict(floor_height=height,levels=','.join(scope))
            if row not in chosen:chosen.append(row)
        facts+=[row for row in chosen[:6] if row not in facts]
    names={d['id']:captions.get(d['image'],'') for d in pk.get('drawings',[])}
    vocabulary=profile.get('vocabulary',{})
    body=resolved.get('building_use') or {}
    if body.get('major_use') and body.get('inferred',True) and body['major_use']!='unknown.general':
        guesses.append(f"主体用途按{vocabulary.get(body['major_use'],body['major_use'])}处理。依据：{sentence(body.get('evidence')) or '综合平面布局和立面'}")
    guesses+=[resolved[k] for k in ('orientation_doubt','table_doubt') if resolved.get(k)]
    segments={s['id']:s.get('levels') or [] for s in resolved.get('missing_segments',[])}
    notes=[]
    for row in rows:
        value=row['value'];floors=segments.get(row['job']['target'])
        if row['job']['kind']!='missing_use' or not isinstance(value,dict) or not floors:continue
        notes.append(dict(levels=floors,plan=names.get(value.get('inherit'),''),use=value.get('major_use'),
                          why=sentence(value.get('visible_reason') or value.get('evidence'))))
    resolved['floor_notes']=notes
    guesses+=floor_notes(notes,levels,profile)
    conflicts=[]
    for entry in differences(rows,facts):
        entry['say']=human(entry['say'],profile)
        if entry not in conflicts:conflicts.append(entry)
    return dict(facts=facts,guesses=list(dict.fromkeys(human(g,profile) for g in guesses)),conflicts=conflicts[:8])


def repair_conflicts(data, rows):
    known=data.setdefault('conflicts',[])
    for entry in differences(rows,data.get('facts',[])):
        entry['say']=human(entry['say'],{})
        if entry not in known and len(known)<8:known.append(entry)


def repair_guesses(data, rows, resolved, profile):
    """A floor settled by a follow-up question no longer reads as undecided."""
    from declare import ids
    notes=resolved.get('floor_notes',[]);plans=data['plans'];guesses=data.setdefault('guesses',[])
    before=set(floor_notes(notes,data['levels'],profile))
    for row in rows:
        key,value=row['job'].get('plan_key'),row.get('value')
        floors=[name for level in data['levels'] if level['plan']==key for name in ids(level['id'])]
        use=main_use(plans,key)
        if not floors or not use or not isinstance(value,dict) or plans[key].get('image'):continue
        known=[n for n in notes if set(n['levels'])&set(floors)]
        if known and all(n['use']==use for n in known):continue
        plan=known[0]['plan'] if known and plans[key].get('$ref') else ''
        notes=[dict(n,levels=[name for name in n['levels'] if name not in floors]) for n in notes]
        notes.append(dict(levels=floors,plan=plan,use=use,why=sentence(value.get('evidence'))))
    at={name:main_use(plans,level['plan']) for level in data['levels'] for name in ids(level['id'])}
    for note in notes:
        uses={at.get(name) for name in note['levels']}
        if note['use'] in (None,'unknown.general') and len(uses)==1:note['use']=uses.pop() or note['use']
    resolved['floor_notes']=[note for note in notes if note['levels']]
    guesses[:]=[text for text in guesses if text not in before]+floor_notes(notes,data['levels'],profile)
