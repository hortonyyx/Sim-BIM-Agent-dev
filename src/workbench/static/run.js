import { byId as $, element as el } from './dom.js';
import { tr } from './language.js';
import { caseURL, caseNavigation, caseUnit, readOnlyCase } from './case-context.js';
import { traceView } from './trace-view.js';

const url=new URL(location.href), id=url.searchParams.get('id');
const archive=caseUnit && /^history-[a-z0-9]+(?:-[a-z0-9]+)*$/.test(id)
  ? '/api/parcel/history/'+caseUnit+'/'+id+'/' : null;
const runId=/^run-\d{8}-\d{6}-[a-f0-9]{8}$/;
let locale=url.searchParams.get('lang'), cursor='', run=null, meta={}, runs=[], error='', timer;
let active=true, follow=location.hash==='#live', polling=false;
const events=new Map();
let buildingNames;
const t=key=>tr(locale,key);
const statuses={running:'traceRunning',completed:'traceCompleted',failed:'traceFailed',interrupted:'traceInterrupted'};
const statusLabel=value=>t(statuses[value] || 'traceUnknown');
function dateLabel(seconds) {
  if (!Number.isFinite(seconds)) return '';
  return new Intl.DateTimeFormat(locale==='en'?'en-GB':'zh-CN',{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}).format(seconds*1000);
}
const activity=traceView(id,t,statusLabel,archive);
function elapsed() {
  if (!Number.isFinite(meta.started_at)) return '';
  const end=meta.ended_at || (run?.status==='running' ? Date.now()/1000 : null);
  if (!end) return '';
  const seconds=Math.max(0,Math.floor(end-meta.started_at));
  return Math.floor(seconds/60)+'m '+String(seconds%60).padStart(2,'0')+'s';
}
function deliveryUrl() {
  if (archive) {
    if (!run?.modelReady) return null;
    const model=new URL(archive+'model.html',location.origin);
    model.searchParams.set('lang',locale);
    return model;
  }
  if (run?.status!=='completed' || !run.viewer) return null;
  const path=new URL(run.viewer,location.origin);
  if (path.origin!==location.origin || !/^\/results\/[a-f0-9]{16}\//.test(path.pathname) ||
      !path.pathname.endsWith('/'+id+'/Sim-BIM.html')) return null;
  const viewer=caseURL('/static/viewer.html');
  viewer.searchParams.set('lang',locale);viewer.hash=path.pathname;return viewer;
}
function renderHeader() {
  $('run-title').textContent=buildingNames?.[locale] || meta.workspace_name || t('activity');
  document.title=$('run-title').textContent+' · Sim-BIM';
  const line=$('run-status-line');
  line.textContent=run ? t(run.status) : t('traceConnecting');
  if (archive && run) line.textContent+=' · '+(locale==='en'?'Read-only history':'只读历史')+
    (run.messageTranslations?.[locale] || run.message ? ' · '+(run.messageTranslations?.[locale] || run.message) : '');
  line.dataset.status=run?.status || 'waiting';
  $('stop-run').hidden=readOnlyCase || !!archive || run?.mode!=='declaration' || run.status!=='running';
  const items=[[t('traceModel'),meta.model],[t('traceStart'),dateLabel(meta.started_at)],[t('traceElapsed'),elapsed()]];
  if (run?.progress) {
    const p=run.progress, zh=locale==='zh-CN';
    const phase=zh?p.phase:({'备料':'Preparing','读图':'Reading','首版退路':'Using single session','建模':'Modelling','复核':'Reviewing','验包':'Checking','完成':'Complete','中断':'Interrupted','可续跑':'Ready to resume'})[p.phase];
    const count=p.phase==='读图' && p.questions ? p.questions.answered+' / '+p.questions.total : '';
    items.push([zh?'进度':'Progress', [phase,count,p.tool].filter(Boolean).join(' · ')],
      [zh?'请求 / 落地':'Requests / Builds',p.calls+' / '+p.builds],
      [zh?'输入 / 输出 / 命中':'Input / Output / Cached',p.input_tokens+' / '+p.output_tokens+' / '+(p.missing_cache?'—':p.cached_tokens)]);
    if (p.reading_fallback) items.push([zh?'首版退路':'Single session fallback',p.reading_fallback.reason]);
  }
  const fragment=document.createDocumentFragment();
  for (const [name,value] of items) if (value) {
    const item=el('div');item.append(el('dt','',name),el('dd',name===t('traceElapsed')?'elapsed-value':'',value));fragment.append(item);
  }
  if (runId.test(meta.parentRunId || '')) {
    const entry=el('div'), value=el('dd'), link=el('a','',t('openParentRun'));
    const parentUrl=new URL(location.href);parentUrl.searchParams.set('id',meta.parentRunId);parentUrl.hash='';
    link.href=parentUrl.href;value.append(link);entry.append(el('dt','',t('parentRun')),value);fragment.append(entry);
  }
  $('run-meta').replaceChildren(fragment);
  const target=deliveryUrl(), link=$('delivery-link');
  link.hidden=!target;if (target) link.href=target.href;
  const download=$('download-link');download.hidden=!target;
  if (target) download.href=archive ? archive+'Sim-BIM.html' : target.hash.slice(1)+'?download=1';
  const warning=error ? t(error) : (!archive && (run?.status==='failed'||run?.resumable)?run.message:'');
  $('run-error').textContent=warning || '';$('run-error').hidden=!warning;
  $('events-placeholder').hidden=!!events.size;
  $('events-placeholder').textContent=t(run && run.status!=='running' ? 'traceEmpty':'traceWaiting');
}
function renderHistory() {
  const select=$('run-history');select.parentElement.hidden=!!caseUnit || runs.length<2;
  select.replaceChildren(...runs.map(record=>new Option([dateLabel(record.started_at) || record.id,
    ...(record.parentRunId?[t('revision')]:[]),statusLabel(record.status)].join(' · '),record.id)));
  select.value=id;
}
function renderLanguage() {
  caseNavigation(locale);
  document.documentElement.lang=locale;
  $('language-switch').setAttribute('aria-label',t('language'));
  document.querySelectorAll('[data-t]').forEach(node=>{node.textContent=t(node.dataset.t);});
  document.querySelectorAll('[data-lang]').forEach(node=>node.setAttribute('aria-pressed',String(node.dataset.lang===locale)));
  renderHeader();renderHistory();renderTimeline();
}
function renderTimeline() { activity.render(events,locale,meta,run); }
function setLocale(next) {
  locale=next;url.searchParams.set('lang',locale);
  history.replaceState(null,'',url.href);renderLanguage();
}
async function poll() {
  if (!active || polling) return;
  polling=true;
  let again=true, delay=1100;
  try {
    const query=new URLSearchParams({id});if (cursor) query.set('cursor',cursor);
    const response=await fetch(caseURL(archive ? archive+'trace.json' : '/api/run/trace?'+query),{cache:'no-store'});
    if (!response.ok) {
      if(response.status===404 || response.status===400){again=false;error='traceMissing';return;}
      throw Error('activity');
    }
    const page=await response.json();error='';
    const changed=page.events.length>0 || page.run.status!==run?.status;
    const pane=$('trace-list').parentElement;
    const atTail=pane.scrollTop+pane.clientHeight>=pane.scrollHeight-50;
    const reading=!!document.activeElement?.closest('#trace-list');
    for (const row of page.events) {
      const prior=events.get(row.id);
      const refs=prior?.refs || row.refs || [];
      if (row.ref && !refs.includes(row.ref)) refs.push(row.ref);
      events.set(row.id,{...prior,...row,refs,started:prior?.started ?? row.started ?? row.time});
    }
    run=page.run;meta=page.meta || meta;cursor=page.cursor || '';
    if (!url.searchParams.has('lang') && meta.locale && locale!==meta.locale) {
      locale=meta.locale;renderLanguage();
    } else if (changed) renderTimeline();
    if (page.events.length && follow && atTail && !reading && run.status==='running') {
      pane.scrollTop=pane.scrollHeight;
    }
    if (page.more) delay=0;
    else if (run.status!=='running') {
      again=false;
      const entry=runs.find(r=>r.id===id);if (entry && entry.status!==run.status) {entry.status=run.status;renderHistory();}
      const viewer=deliveryUrl();
      if (follow && viewer && active) {
        follow=false;url.hash='';history.replaceState(null,'',url.href);location.assign(viewer.href);
      }
    }
  } catch { error='traceReconnect';delay=2400; }
  finally {
    polling=false;renderHeader();
    if (again && active) {clearTimeout(timer);timer=setTimeout(poll,delay);}
  }
}
async function loadHistory() {
  try {
    const response=await fetch(caseURL('/api/runs'),{cache:'no-store'});
    if (response.ok) {runs=(await response.json()).runs;renderHistory();}
  } catch { /* The open run remains available if history cannot be read. */ }
}
locale=locale==='zh-CN'?'zh-CN':'en';
$('stop-run').onclick=async e=>{
  const button=e.currentTarget;button.disabled=true;
  try {
    const response=await fetch(caseURL('/api/stop'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});
    if (!response.ok) throw Error();
  } catch {button.disabled=false;error='traceReconnect';renderHeader();}
};
document.querySelectorAll('[data-lang]').forEach(node=>{node.onclick=()=>setLocale(node.dataset.lang);});
$('run-history').onchange=e=>{
  const selected=runs.find(entry=>entry.id===e.target.value);
  if (!selected) return;
  url.searchParams.set('id',selected.id);url.hash=selected.status==='running'?'live':'';location.assign(url.href);
};
window.addEventListener('pagehide',()=>{active=false;clearTimeout(timer);});
window.addEventListener('pageshow',e=>{if (e.persisted){active=true;if(!caseUnit) loadHistory();poll();}});
renderLanguage();
if (runId.test(id) || archive) {
  if(!caseUnit) loadHistory();
  else fetch(caseURL('/api/parcel/case/'+caseUnit),{cache:'no-store'})
    .then(r=>r.ok?r.json():null).then(info=>{buildingNames=info?.names;renderHeader();}).catch(()=>{});
  poll();
} else {error='traceMissing';renderHeader();}
