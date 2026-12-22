// Navigation uses lightweight summaries. A full model context can contain dozens
// of images, so only read one inspected record, independently of the live cursor.
import {byId as $, element as el, button} from './dom.js';
import {caseURL} from './case-context.js';
import {previewAsset} from './preview.js';

const pretty=value=>typeof value==='string'?value:JSON.stringify(value,null,2);
const parse=value=>{
  if (typeof value!=='string' || !/^\s*[[{]/.test(value)) return value;
  try {return JSON.parse(value);} catch {return value;}
};
const formatDuration=n=>Number.isFinite(n)?n.toFixed(2)+' s':'';
const tokens=value=>value?.total_tokens ?? value?.totalTokens ?? value?.raw_usage?.total_tokens;
const compact=text=>String(text || '').replace(/\s+/g,' ').slice(0,220);
const tid=r=>[r.attempt,r.turn,r.step].join(':');

export function traceView(id,t,statusLabel,archive=null) {
  let locale='en',meta={},run,rows=[],selected='materials',tab='overview',controller,displayed,preview;
  const folded=new Set(), tr=(zh,en)=>locale==='en'?en:zh;
  const endpoint=(name,opts={})=>caseURL((archive?archive+'trace/':'/api/run/trace/')+name+'?'+new URLSearchParams({id,...opts}));
  const dt=sec=>Number.isFinite(sec)?new Date(sec*1000).toLocaleTimeString(locale==='en'?'en-GB':'zh-CN',{hour12:false}):'';
  const phases=()=>({
    session:t('traceSessionStart'),turn_start:tr('初始上下文','Initial context'),turn_end:t('traceTurnEnd'),
    error:tr('错误','Error'),final:tr('会话结果','Session result'),context:tr('上下文','Context'),
    automatic_request_recovery:t('traceRetry'),automatic_delivery_continuation:t('traceContinue'),
    verified_host_finish:tr('交付核验','Delivery verification'),native_session_resumed:tr('会话恢复','Session resumed'),
    run_failure_classified:tr('故障分类','Failure classification'),relay_error:tr('请求错误','Request error'),
    tool_presentation:tr('工具结果回传','Tool presentation'),response_truncation:tr('响应截断','Response truncated')
  });

  function organize(events) {
    const all=[...events.values()], labels=phases(), stream=[], children=new Map(), assigned=new Set();
    stream.push({id:'materials',title:tr('输入素材','Input files'),lane:'input',time:meta.started_at,
                 summary:tr('建筑概况与原始文件','Building brief and original files')});
    const workers=new Map(), receipts=new Map(), deferred=[];
    for (const row of all) {
      if (row.kind==='wire') receipts.set(row.wire,row);
      else if (row.source==='worker') {
        if (!workers.has(row.task)) workers.set(row.task,[]);
        workers.get(row.task).push(row);
      } else if (row.source==='harness' && ['message','tool'].includes(row.kind)) {
        if (!children.has(tid(row))) children.set(tid(row),[]);
        children.get(tid(row)).push(row);
      }
    }
    function append(r,parent,wire,task) {
      const row={...r,parent,wire,task:task || r.task};
      if (r.action==='session') row.status='recorded';
      if (row.status==='running' && run?.status!=='running') row.status='recorded';
      if (r.kind==='tool') {
        const name=(r.tool || '').split('__').pop() || t('traceResult');
        const summary=Object.values(r.args||{}).join(' · ') || r.result?.stage || r.result?.candidate || '';
        stream.push({...row,lane:'tool',title:name,summary:compact(summary)});
        for (const name of r.workers||[]) appendWorker(name,r.id);
      } else if (r.kind==='message') stream.push({...row,lane:'model',title:t('traceMessage'),summary:compact(r.text)});
      else if (r.kind==='worker') stream.push({...row,lane:'input',title:t('traceWorker'),summary:r.task});
      else if (r.kind==='step') {
        const request=receipts.get(wire);
        const title=task?t('traceWorker')+' · '+task:tr('请求 ','Request ')+'#'+wire;
        const model=request?.model || r.model || (!task?meta.model:'');
        const first=r.started ?? request?.started;
        const duration=request?.duration ?? (r.time!=null && first!=null && r.time>first?r.time-first:null);
        const info={...row,model,started:first,duration,first:request?.first,usage:request?.usage||r.result};
        if (!task && request) {
          stream.push({...info,id:r.id+'/input',part:'input',lane:'input',title:tr('输入','Input')+' #'+wire,
                       time:first,summary:tr('上下文与可用工具','Context and tools'),duration:null,
                       refs:request.refs,status:null});
          receipts.delete(wire);
        }
        if (task && r.refs.length) {
          stream.push({...info,id:r.id+'/input',part:'input',lane:'input',title:tr('协作输入','Worker input'),
                       time:first,summary:task,duration:null,refs:[r.refs[0]],status:null});
        }
        stream.push({...info,part:'model',lane:'model',title,summary:compact(r.text || model),time:first,
                     refs:[...r.refs,...(request?.refs||[])]});
      } else {
        stream.push({...row,lane:'input',title:labels[r.action] || r.action || r.kind,summary:compact(r.text)});
      }
    }
    function appendWorker(name,parent) {
      if (assigned.has(name) || !workers.has(name)) return;
      assigned.add(name);
      const list=workers.get(name), head=list.find(r=>r.kind==='worker');
      if (head) append(head,parent,null,name);
      let lead=head?.id || parent;
      for (const r of list) {
        if (r===head) continue;
        if (r.kind==='step') lead=head?.id || parent;
        append(r,lead,null,name);
        if (r.kind==='step') lead=r.id;
      }
    }
    // Host steps restart at one after recovery. Wire calls keep a single,
    // monotonically increasing sequence across attempts, including failed ones.
    let sequence=0;
    const main=all.filter(r=>r.source==='harness'||r.source==='runtime').sort((a,b)=>
      (a.attempt ?? 1)-(b.attempt ?? 1) || Number(b.kind==='retry')-Number(a.kind==='retry'));
    for (const r of main) {
      if (r.source==='runtime' && r.kind!=='retry') {deferred.push(r);continue;}
      if (r.kind==='retry') {
        sequence=r.result?.prior_turn ?? r.result?.after_turn ?? sequence;
        append(r);continue;
      }
      if (r.kind==='step') {
        sequence++;
        append(r,null,receipts.has(sequence)?sequence:null);
        if (!stream.at(-1).wire) stream.at(-1).title=t('traceStep')+' '+r.step;
        for (const child of children.get(tid(r)) || []) append(child,r.id,sequence);
        children.delete(tid(r));
      } else if (!['tool','message'].includes(r.kind)) append(r);
    }
    for (const list of children.values()) for (const r of list) append(r);
    for (const name of workers.keys()) appendWorker(name);
    for (const [wire,r] of receipts) append({...r,id:'orphan:'+wire,kind:'step',status:r.ended?'completed':'running'},null,wire);
    for (const r of deferred) {
      append(r);
      const last=stream.pop();
      const at=stream.findIndex(item=>item.time>r.time);
      if (at<0) stream.push(last); else stream.splice(at,0,last);
    }
    // Older standalone records have no Harness journal or wire identifiers.
    const legacy=all.filter(r=>!['harness','runtime','worker'].includes(r.source) && r.kind!=='wire');
    const steps=new Map(legacy.filter(r=>r.kind==='step').map(r=>[tid(r),r.id]));
    for (const r of legacy) {
      const parent=['tool','message'].includes(r.kind)?steps.get(tid(r)):null;
      append(r,parent,null);
      const row=stream.at(-1);
      if (r.kind==='step') row.title=t('traceStep')+' '+r.step;
      if (r.title) row.title=r.title;
    }
    return stream;
  }

  const config=()=>({id:'settings',title:tr('运行配置','Run settings'),lane:'input'});
  function selectedRow() {return selected==='settings'?config():rows.find(r=>r.id===selected);}
  function select(row,focus=false) {
    selected=row.id;tab='overview';displayed=null;
    $('inspector').classList.add('open');
    if (focus) {
      $('trace-find').value='';
      let parent=row.parent;
      while (parent) {folded.delete(parent);parent=rows.find(r=>r.id===parent)?.parent;}
      drawList();
    }
    updateSelection();
    if (focus) $('trace-list').querySelector('[aria-current=true]')?.scrollIntoView({block:'nearest'});
    inspect(row);
  }
  function updateSelection() {
    for (const el of document.querySelectorAll('[data-event]')) {
      el.setAttribute('aria-current',String(el.dataset.event===selected));
    }
  }
  function drawList() {
    const query=$('trace-find').value.toLowerCase().trim();
    const groups=new Set(rows.map(r=>r.parent).filter(Boolean)), hidden=new Set(), list=document.createDocumentFragment();
    const levels=new Map();
    for (const row of rows) {
      const level=row.parent?(levels.get(row.parent)||0)+1:0;
      levels.set(row.id,level);
      if (query) {
        if (![row.title,row.summary,row.task,row.text,row.tool,JSON.stringify(row.args),JSON.stringify(row.result)]
          .join(' ').toLowerCase().includes(query)) continue;
      } else if (hidden.has(row.parent) || folded.has(row.parent)) {hidden.add(row.id);continue;}
      const item=el('li','receipt');item.dataset.lane=row.lane;
      item.style.setProperty('--depth',String(Math.min(level,3)));
      if (groups.has(row.id) && !query) {
        const open=!folded.has(row.id);
        const toggle=button(open?tr('收起','Collapse'):tr('展开','Expand'),()=>{
          if (open) folded.add(row.id); else folded.delete(row.id);
          drawList();
        },{style:'trace-twist',glyph:'chevron',iconOnly:true});
        toggle.setAttribute('aria-expanded',String(open));item.append(toggle);
      } else item.append(el('span','trace-indent'));
      const line=el('button','receipt-line');line.type='button';line.dataset.event=row.id;
      const stem=el('span','receipt-title',row.title);
      const info=el('span','receipt-summary',row.summary || (row.task?row.task:''));
      line.append(el('i','type-dot'),stem,info);
      if (row.status==='running'||row.status==='failed') {
        const state=el('span','receipt-state',statusLabel(row.status));state.dataset.status=row.status;
        line.append(state);
      } else line.append(el('time','receipt-time',formatDuration(row.duration)||dt(row.time)));
      line.title=[row.title,row.summary,row.task].filter(Boolean).join(' · ');
      line.onclick=()=>select(row);item.append(line);list.append(item);
    }
    $('trace-empty').hidden=!!list.childNodes.length || !query;
    $('trace-list').replaceChildren(list);
    $('trace-collapse').textContent=folded.size?tr('全部展开','Expand all'):tr('收起调用','Collapse calls');
    $('trace-collapse').disabled=!groups.size;
    updateSelection();
  }
  function drawTracks() {
    const lanes=[['input',tr('输入','Input')],['model',tr('模型','Model')],['tool',tr('工具','Tool')]];
    $('tracks').replaceChildren(...lanes.map(([key,label])=>el('span','track-name',label)));
    const marks=document.createDocumentFragment();
    rows.forEach((r,index)=>{
      const bar=el('button','trace-mark');
      bar.dataset.lane=r.lane;bar.dataset.event=r.id;
      bar.style.gridColumn=String(index+1);bar.style.gridRow=String(1+lanes.findIndex(l=>l[0]===r.lane));
      bar.title=[r.title,r.summary,dt(r.time)].filter(Boolean).join(' · ');
      bar.setAttribute('aria-label',bar.title);
      bar.onclick=()=>select(r,true);marks.append(bar);
    });
    $('markers').style.gridTemplateColumns='repeat('+rows.length+',minmax(5px,1fr))';
    $('markers').replaceChildren(marks);
  }

  function block(label,value,open=true) {
    const group=el('details','trace-block');group.open=open;
    group.append(el('summary','',label),el('pre','',pretty(parse(value))));return group;
  }
  function facts(values) {
    const list=el('dl','trace-facts');
    for (const [key,val] of values) if (val!=null && val!=='') list.append(el('dt','',key),el('dd','',val));
    return list;
  }
  function showPreview(name,url,kind) {
    const dialog=$('trace-preview'), root=$('dialog-body');
    $('preview-title').textContent=name;
    preview?.abort();preview=new AbortController();
    dialog.showModal();
    if (url.startsWith('data:image/')) {
      const img=el('img','preview-image');img.alt=name;img.src=url;root.replaceChildren(img);
    } else previewAsset({name,url,kind},root,t,locale,preview.signal);
  }
  function materials(body,data) {
    const input=data.input || {};
    if (input.taskBrief) body.append(block(tr('建筑概况','Building brief'),input.taskBrief));
    if (input.edits) body.append(block(tr('修订要求','Edit instructions'),input.edits));
    for (const [i,group] of (input.blocks||[]).entries()) {
      const box=el('section','trace-files');
      box.append(el('h3','',group.caption || tr('素材组 ','Group ')+(i+1)));
      for (const [j,file] of (group.assets||[]).entries()) {
        const url=endpoint('material',{asset:i+'.'+j}), line=el('div','trace-file');
        line.append(button(file.name,()=>showPreview(file.name,url.href,file.kind),{glyph:file.kind,style:'asset-open'}));
        const link=el('a','',tr('下载','Download'));
        const download=new URL(url);download.searchParams.set('download','1');
        link.href=download.href;link.download=file.name;line.append(link);box.append(line);
      }
      body.append(box);
    }
    if (!input.blocks?.length) body.append(el('p','hint',tr('未记录素材','No files recorded')));
  }
  function settings(body,data) {
    const input=data.input || {}, cfg=data.config||{};
    body.append(facts([[tr('主控模型','Coordinator'),input.coordinator?.model || cfg.model],
      [tr('协作模型','Workers'),(input.workers||[]).map(w=>w.model).join(', ')||'—'],
      ['Domain',input.domainVersion || cfg.versions?.domain],['Runtime',input.runtimeVersion || cfg.versions?.runtime],
      [tr('执行环境','Host'),cfg.runtime],[tr('推理强度','Reasoning effort'),cfg.reasoning_effort],
      [tr('请求次数','Requests'),data.terminal?.model_requests],[tr('工具调用','Tool calls'),data.terminal?.tool_calls_reserved]]));
    body.append(block(tr('运行参数','Parameters'),cfg),block(tr('冻结输入','Frozen inputs'),input,false),
      block(tr('初始消息','Initial messages'),data.messages,false),block(tr('交付记录','Delivery receipt'),data.terminal,false));
  }
  function showData(body,row,payload) {
    const {data,images=[]}=payload;
    if (payload.snapshot) {
      body.append(el('p','trace-notice',tr('仅显示归档记录，原工作区不可用。','Showing saved records only. Original workspace unavailable.')));
      if (tab==='raw') body.append(el('pre','trace-raw',pretty(data)));
      else if (row.id==='materials') {
        for (const asset of data.inputs || []) body.append(block(asset.name || asset.kind,asset,false));
        if (!data.inputs?.length) body.append(el('p','hint',tr('未记录素材','No files recorded')));
      } else body.append(block(row.title,data));
      return;
    }
    if (tab==='raw') {
      body.append(el('p','hint',tr('已隐藏凭据和私有推理，图片见预览。','Credentials and private reasoning omitted. See Preview for images.')),
                  el('pre','trace-raw',pretty(data)));return;
    }
    if (row.id==='materials') {materials(body,data);return;}
    if (row.id==='settings') {settings(body,data);return;}
    const records=data.records || [], input=data.request || records.find(r=>r.final_request_body)?.final_request_body;
    const output=data.response || records.find(r=>r.raw_response)?.raw_response;
    const call=records.find(r=>r.type==='tool_call'||r.event_type==='tool_invocation');
    const done=records.find(r=>r.type==='tool_result'||r.event_type==='tool_execution');
    const use=row.usage || output?.usage || records.find(r=>r.usage)?.usage || {};
    if (tab==='overview') {
      body.append(facts([[tr('来源','Source'),row.task || row.model || (row.source==='harness'?'DeepSeek Harness':row.source)],
        [tr('状态','Status'),row.status && statusLabel(row.status)],[tr('开始','Started'),dt(row.started??row.time)],
        [tr('耗时','Duration'),formatDuration(row.duration)],[tr('首个事件','First event'),formatDuration(row.first)],
        ['Token',tokens(use)?.toLocaleString(locale)],[tr('输入 / 输出','Input / output'),use.input_tokens!=null?
          use.input_tokens+' / '+(use.output_tokens??'—'):use.inputTokens!=null?use.inputTokens+' / '+(use.outputTokens??'—'):null]]));
    }
    if (images.length) {
      const strip=el('div','trace-images');
      images.forEach((src,i)=>{
        const title=tr('图片 ','Image ')+(i+1),image=el('img'),link=el('button');
        image.loading='lazy';image.src=src;image.alt=title;link.title=title;link.onclick=()=>showPreview(title,src);
        link.append(image);strip.append(link);
      });body.append(strip);
    }
    if (row.kind==='tool') {
      if (call && !done && row.status!=='running') body.append(el('p','trace-notice',tr('未记录工具返回。','Tool result not recorded.')));
      if (call) body.append(block(t('traceInputs'),call.input??call.full_arguments));
      if (done?.truncated && data.presented==null)
        body.append(el('p','trace-notice',tr('原始日志已截断，尚无完整回传记录。','Native log truncated. Full tool presentation unavailable.')));
      if (data.delivery) body.append(block(tr('完整交付凭据','Delivery receipt'),data.delivery));
      if (data.presented!=null) body.append(block(tr('模型收到的结果','Result sent to model'),data.presented));
      if (done) body.append(block(t('traceResult'),done.raw_result??done.result,data.presented==null));
      if (done?.shown_result) body.append(block(tr('回传内容','Presented result'),done.shown_result,false));
      if (!call && !done) body.append(block(tr('日志','Log'),records));
    } else if (row.part==='input' && input) {
      const messages=input.input || input.messages;
      if (messages && Array.isArray(messages)) {
        messages.forEach((m,i)=>body.append(block((i+1)+' · '+(m.role||m.type||'message'),m.content??m,
          tab==='preview'||i>=messages.length-2)));
        if (input.tools) body.append(block(tr('可用工具','Available tools'),input.tools,false));
      } else body.append(block(tr('完整输入','Full input'),input));
    } else if (row.part==='model' && output) {
      for (const entry of (output.output || output.choices || [output])) {
        if (entry.type==='private_reasoning_omitted') continue;
        const name=entry.name || entry.role || entry.type || t('traceResult');
        const contents=entry.arguments ?? entry.message?.content ?? entry.content ?? entry;
        body.append(block(name,Array.isArray(contents)&&contents.every(c=>typeof c.text==='string')?
          contents.map(c=>c.text).join('\n'):contents));
      }
      if (output.error) body.append(block(tr('异常','Error'),output.error));
      if (Object.keys(use).length) body.append(block('Token',use,false));
    } else {
      if (row.part && (row.wire || row.task)) body.append(el('p','trace-notice',tr('暂无完整请求或响应，以下为已记录事件。','Full request or response unavailable. Showing recorded events.')));
      for (const record of records) body.append(block(record.phase||record.event_type||record.event||record.type,record.text||record));
      if (row.action==='turn_start' && data.messages?.length) body.append(block(tr('初始消息','Initial messages'),data.messages));
    }
  }

  function display(row,payload) {
    const body=$('inspect-body'), tabs=$('inspect-tabs');
    const names=[['overview',tr('概述','Overview')],['preview',tr('预览','Preview')],['raw',tr('原始内容','Raw')]];
    tabs.replaceChildren(...names.filter(([key])=>key!=='preview'||(!payload.snapshot&&!['materials','settings'].includes(row.id))).map(([key,name])=>{
      const link=button(name,()=>{tab=key;display(row,payload);},{style:'inspect-tab'});
      link.setAttribute('role','tab');link.setAttribute('aria-selected',String(tab===key));return link;
    }));
    body.replaceChildren();showData(body,row,payload);body.scrollTop=0;
  }
  async function inspect(row) {
    if (!row || !run) return;
    const key=[locale,row.id,row.refs?.length,row.status,row.wire,run.status,
      row.kind==='tool' && row.result?.truncated && rows.some(r=>r.wire===row.wire+1)].join('/');
    if (key===displayed) return;
    displayed=key;controller?.abort();controller=new AbortController();
    const {signal}=controller;
    $('inspect-title').textContent=row.title;
    $('inspect-tabs').replaceChildren();
    $('inspect-body').replaceChildren(el('p','hint',t('load')));
    const setup=['settings','materials'].includes(row.id);
    if (row.declaration) {
      display(row,{data:{records:[{event:row.title,tools:row.text,usage:row.result}]}});
      return;
    }
    const saved=()=>display(row,{snapshot:true,data:setup?run.config:row});
    if (archive && !run.hasSource) {saved();return;}
    const url=setup?endpoint('setup'):endpoint('detail',{refs:(row.refs||[]).join(','),turn:row.wire || 0,part:row.part||'event'});
    try {
      const response=await fetch(url,{signal,cache:'no-store'});
      if (!response.ok) throw Error();
      const payload=await response.json();
      if (!signal.aborted) display(row,setup?{data:payload}:payload);
    } catch {
      if (signal.aborted) return;
      displayed=null;
      if (archive) {saved();return;}
      $('inspect-body').replaceChildren(el('p','trace-notice',tr('暂时无法读取记录。','Record unavailable.')),
        button(tr('重试','Retry'),()=>inspect(row)));
    }
  }
  $('trace-settings').onclick=()=>select(config());
  $('trace-materials').onclick=()=>select(rows[0],true);
  $('inspect-close').onclick=()=>$('inspector').classList.remove('open');
  $('preview-close').onclick=()=>$('trace-preview').close();
  $('trace-preview').onclose=()=>{preview?.abort();$('dialog-body').replaceChildren();};
  $('trace-find').oninput=drawList;
  $('trace-collapse').onclick=()=>{
    if (folded.size) folded.clear();else for (const r of rows) if (r.parent) folded.add(r.parent);
    drawList();
  };
  return {render(events,lang,metadata,current) {
    locale=lang;meta=metadata;run=current;
    $('trace-settings').textContent=tr('运行配置','Run settings');
    $('trace-materials').textContent=tr('输入素材','Input files');
    $('trace-find').placeholder=tr('搜索步骤、模型、工具','Search steps, models, tools');
    $('trace-find').setAttribute('aria-label',$('trace-find').placeholder);
    $('trace-empty').textContent=tr('没有匹配的步骤','No matching events');
    for(const name of ['preview-close','inspect-close']) $(name).setAttribute('aria-label',tr('关闭','Close'));
    rows=organize(events);
    $('trace-heading').textContent=tr('运行轨迹','Trace');
    drawTracks();drawList();inspect(selectedRow());
  }};
}
