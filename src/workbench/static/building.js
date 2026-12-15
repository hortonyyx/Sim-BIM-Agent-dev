import { byId as $, element as el, button, icon } from './dom.js';

const params = new URLSearchParams(location.search);
const locale = params.get('lang') === 'zh-CN' ? 'zh-CN' : 'en';
const zh = locale === 'zh-CN';
const t = (en, cn) => zh ? cn : en;
const unit = params.get('unit');
const rootId = params.get('history');
const casePath = 'case/' + encodeURIComponent(unit);
const statuses = {
  completed:t('Completed','已完成'), running:t('Running','运行中'), queued:t('Queued','排队中'),
  pending:t('Queued','排队中'), failed:t('Failed','失败'), interrupted:t('Interrupted','已中断'),
  canceled:t('Cancelled','已取消'), cancelled:t('Cancelled','已取消'),
};
let detail, selectedId = params.get('version'), changing = false, fetching = false, opening = false, generation = 0;
const views = new Map();

function destination(raw) {
  const url = new URL(raw, location.origin);
  if (url.origin !== location.origin || !['http:', 'https:'].includes(url.protocol)) throw Error();
  url.searchParams.set('lang',locale);
  return url;
}
function buildingPath(history, version) {
  const url = destination('/static/building.html');
  url.searchParams.set('unit',unit);
  if (history) url.searchParams.set('history',history);
  if (version) url.searchParams.set('version',version);
  return url;
}
function link(label, raw, cls='') {
  const a = el('a',cls,label);
  a.href = destination(raw).href;
  return a;
}
function lineIcon(path) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
  const shape = document.createElementNS(svg.namespaceURI,'path');
  shape.setAttribute('d',path);
  svg.setAttribute('viewBox','0 0 24 24');
  svg.setAttribute('aria-hidden','true');
  svg.append(shape);
  return svg;
}
function date(node) {
  if (node.startedAt == null) return '';
  const stamp = new Date(typeof node.startedAt === 'number' ? node.startedAt*1000 : node.startedAt);
  if (Number.isNaN(stamp.getTime())) return '';
  const pad = n => String(n).padStart(2,'0');
  return [stamp.getFullYear(),pad(stamp.getMonth()+1),pad(stamp.getDate())].join('.') +
    ' ' + pad(stamp.getHours()) + ':' + pad(stamp.getMinutes());
}
function duration(node) {
  const live = node.status === 'running' && Number.isFinite(node.startedAt);
  let elapsed = live ? Date.now()/1000-node.startedAt : node.elapsedSeconds;
  if (!Number.isFinite(elapsed) && Number.isFinite(node.endedAt) && Number.isFinite(node.startedAt)) {
    elapsed = node.endedAt-node.startedAt;
  }
  if (!Number.isFinite(elapsed)) return '';
  const seconds = Math.max(0, Math.floor(elapsed));
  const h = Math.floor(seconds/3600), m = Math.floor(seconds%3600/60);
  return [h ? h+t('h','小时') : '', h || m ? m+t('m','分') : '', seconds%60+t('s','秒')].filter(Boolean).join(zh?'':' ');
}
function model(route) {
  const name = typeof route==='string' ? route : route?.model || '';
  return name.replace(/^gpt-([0-9.]+)-(sol|terra|astra|luna)$/i,(_,v,family)=>
    'GPT-'+v+' '+family[0].toUpperCase()+family.slice(1).toLowerCase())
    .replace(/^deepseek-flash$/i,'DeepSeek Flash');
}
function runName(node) {
  const config = node.config || {};
  const routes=[model(config.coordinator), ...(config.workers || []).map(model)].filter(Boolean);
  const counts=new Map();
  for (const name of routes) counts.set(name,(counts.get(name)||0)+1);
  const models=[...counts].map(([name,count])=>count>1 ? name+' × '+count : name);
  const version = /^(?:domain[- ])?v?(\d+)(?:[-+ ].*)?$/i.exec(node.domainVersion || '');
  const domain = version ? 'Domain v'+version[1] : '';
  return [date(node), node.releaseTag, domain, models.join(' + ')].filter(Boolean).join(' · ') || t('Run','跑测');
}
function original(root) { return root.nodes.find(n=>n.id===root.id) || root.nodes[0]; }
function shown(root) { return root.nodes.find(n=>n.id===root.adoptedId) || original(root); }
function editText(node) {
  const edits = node.config?.edits;
  return [edits?.instructions, ...(edits?.notes || []).map(n=>n.text)]
    .map(x=>x?.trim()).filter(Boolean).join(' · ');
}
function versionName(root,node) {
  if (node.id===root.id) return t('Original','原始模型');
  const number = root.nodes.filter(n=>n.id!==root.id).findIndex(n=>n.id===node.id)+1;
  return [t('Revision ','修订 ')+number,editText(node)].filter(Boolean).join(' · ');
}
function statusLine(node) {
  const meta = el('div','meta'), time = el('span','elapsed',duration(node));
  if (node.status==='running' && Number.isFinite(node.startedAt)) time.dataset.started=node.startedAt;
  const status = el('span','state',statuses[node.status] || t('Unknown','状态未知'));
  status.dataset.state=node.status;
  meta.append(status,time);
  return meta;
}
function trajectory(node) {
  const a = link(t('Trajectory','运行轨迹'),node.traceUrl,'text-action');
  a.prepend(lineIcon('M3 5h18M3 12h9m4 0h5M3 19h4m4 0h10'));
  return a;
}
function errorLine(node) {
  const msg = node.messageTranslations?.[locale] || node.message;
  return el('p','reason',msg || t('No model was delivered.','未交付模型。'));
}
function notice(message, retry) {
  const box = $('notice');
  delete box.dataset.request;
  box.hidden=!message;
  box.replaceChildren();
  if (!message) return;
  box.append(el('span','',message));
  if (retry) box.append(button(t('Retry','重试'),retry,{style:'text-action'}));
}
async function request(path,body) {
  const opts = body ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)} : {};
  const res = await fetch(destination('/api/parcel/'+path),{...opts,cache:'no-store'});
  if (!res.ok) {
    const payload=await res.json().catch(()=>({}));
    throw Object.assign(Error(payload.error || ''),{status:res.status});
  }
  return res.json();
}
async function change(delta) {
  if (changing || !detail) return;
  changing=true;generation++;
  const controls=[...document.querySelectorAll('[data-save]')];
  controls.forEach(b=>b.disabled=true);
  notice('');
  try {
    detail=await request(casePath,{revision:detail.revision,...delta});
    render();
  } catch (e) {
    changing=false;
    controls.forEach(b=>b.disabled=false);
    if (e.status===409) {
      await refresh();
      notice(t('The history changed. Review it and try again.','记录已更新，请核对后重试。'));
    } else notice(t('Could not save this choice.','未能保存选择。'),()=>change(delta));
  } finally { controls.forEach(b=>b.disabled=false);changing=false; }
}

// Only visible cards own a WebGL context. Remember the orbit for each run, including
// when the user switches between an original and a revision in the comparison view.
const observe = new IntersectionObserver(entries=>{
  for (const {target,isIntersecting} of entries) {
    if (!target.isConnected) continue;
    const frame=target.querySelector('iframe');
    if (!isIntersecting) {frame?.remove();continue;}
    if (frame) continue;
    const viewer = el('iframe');
    const url = destination(target.dataset.src);
    url.hash='preview';
    const view=views.get(target.dataset.tree);
    if (view) url.searchParams.set('view',view.join(','));
    viewer.title=target.dataset.title;
    viewer.setAttribute('sandbox','allow-scripts');
    viewer.src=url.href;
    target.prepend(viewer);
  }
},{rootMargin:'100px 0px'});
window.addEventListener('message',event=>{
  const data=event.data;
  if (event.origin!=='null' || data?.type!=='sim-bim:preview-view' ||
      !Array.isArray(data.view) || data.view.length!==6 || !data.view.every(n=>Number.isFinite(n)&&Math.abs(n)<100)) return;
  const frame = [...document.querySelectorAll('.preview iframe')].find(f=>f.contentWindow===event.source);
  if (frame) views.set(frame.parentElement.dataset.tree,data.view);
});
function preview(root,node) {
  const panel = el('div','preview');
  const title = runName(original(root))+' · '+versionName(root,node);
  panel.dataset.tree=root.id;panel.dataset.title=title;
  if (node.previewUrl) {
    panel.dataset.src=node.previewUrl;
    observe.observe(panel);
  }
  const open = link('',node.modelUrl,'square expand');
  open.title=t('Open full viewer','全屏查看');
  open.setAttribute('aria-label',open.title+' · '+title);
  open.append(lineIcon('M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5'));
  if (!node.previewUrl) panel.append(link(t('Open model','打开模型'),node.modelUrl,'action'));
  panel.append(open);
  return panel;
}
function runCard(root) {
  const first=original(root), node=shown(root);
  const item=el('article',node.modelReady?'card':'record');
  const info=el('div','info'), title=el('h2','run-name');
  if (node.modelReady) {
    item.append(preview(root,node));
    title.append(link(runName(first),node.modelUrl));
  } else title.textContent=runName(first);
  info.append(title);
  if (node.id!==first.id) {
    const version=el('p','chosen',versionName(root,node));
    version.title=version.textContent;info.append(version);
  }
  const actions=el('div','actions');
  actions.append(statusLine(first));
  if (node.canEdit) actions.append(productEdit(node));
  if (first.traceUrl) actions.append(trajectory(first));
  if (root.nodes.length>1) {
    const history=link(t('Revisions','修订历史')+' ('+(root.nodes.length-1)+')',buildingPath(root.id),'text-action');
    history.prepend(lineIcon('M6 3v11a4 4 0 0 0 4 4h7m-11-8h11M17 7l3 3-3 3m0 2 3 3-3 3'));
    actions.append(history);
  }
  if (['failed','interrupted','cancelled','canceled'].includes(first.status)) info.append(errorLine(first));
  info.append(actions);
  item.append(info);
  return item;
}
function productEdit(node) {
  const action=button(t('Edit this version','从此版本编辑'),()=>launch(node.id),{style:'text-action'});
  action.prepend(icon('edit'));
  return action;
}
function versionPanel(root,node) {
  const panel=el('article','card detail');
  if (node.modelReady) panel.append(preview(root,node));
  const info=el('div','info');
  info.append(el('h2','run-name',versionName(root,node)));
  const meta=statusLine(node);
  meta.prepend(el('span','',node.id===root.id ? date(node) : runName(node)));
  info.append(meta);
  if (!node.modelReady && !['pending','running','queued'].includes(node.status)) info.append(errorLine(node));
  const actions=el('div','actions');
  if (node.traceUrl) actions.append(trajectory(node));
  if (node.canEdit) {
    actions.append(productEdit(node));
  } else if (node.modelReady && node.editable!==false && node.editUrl) {
    const edit=link(t('Edit this version','从此版本编辑'),node.editUrl,'text-action');
    edit.prepend(icon('edit'));actions.append(edit);
  }
  const selected=root.representativeId===node.id;
  const eligible=node.representativeEligible ?? !root.nodes.some(n=>n.parentId===node.id && n.modelReady);
  if (node.id!==root.id && root.rankable!==false && node.modelReady && (selected || eligible)) {
    const control=button(selected?t('Clear representative','取消代表版本'):t('Set as representative','设为代表版本'),
      ()=>change({rootId:root.id,nodeId:selected ? null : node.id}),
      {style:'action save '+(selected?'':'primary')});
    control.dataset.save='';
    actions.append(control);
  }
  info.append(actions);panel.append(info);
  return panel;
}
function revisions(root) {
  const view=el('div','comparison'), side=el('aside','lineage');
  const selected=root.nodes.find(n=>n.id===selectedId) || shown(root);
  selectedId=selected.id;
  side.append(el('h2','',t('Revision history','修订历史')));
  const seen=new Set(), byParent=new Map();
  for (const n of root.nodes) {
    if (!byParent.has(n.parentId)) byParent.set(n.parentId,[]);
    byParent.get(n.parentId).push(n);
  }
  let panel=versionPanel(root,selected);
  function add(node,list) {
    if (seen.has(node.id)) return;
    seen.add(node.id);
    const item=el('li'), version=button('',()=>{
      if (node.id===selectedId) return;
      selectedId=node.id;
      history.replaceState(null,'',buildingPath(root.id,node.id));
      side.querySelector('[aria-current]')?.removeAttribute('aria-current');
      version.setAttribute('aria-current','true');
      const oldPreview=panel.querySelector('.preview');
      if (oldPreview) observe.unobserve(oldPreview);
      const next=versionPanel(root,node);
      panel.replaceWith(next);panel=next;
    },{style:'node'});
    const name=versionName(root,node);
    version.setAttribute('aria-label',name);version.title=name;
    if (node.id===selectedId) version.setAttribute('aria-current','true');
    const text=el('span','node-name',name);
    if (root.representativeId===node.id) {
      const mark=el('span','star','★');
      mark.title=t('Representative','代表版本');version.setAttribute('aria-label',name+' · '+mark.title);
      version.append(mark);
    }
    version.append(text);
    const subtitle=[date(node),node.status==='completed'?'':statuses[node.status]].filter(Boolean).join(' · ');
    version.append(el('span','node-time',subtitle));
    item.append(version);list.append(item);
    const children=byParent.get(node.id);
    if (children?.length) {
      const nested=el('ul');item.append(nested);
      children.forEach(child=>add(child,nested));
    }
  }
  const list=el('ul','tree');
  add(original(root),list);
  root.nodes.forEach(n=>add(n,list));
  side.append(list);view.append(side,panel);
  return view;
}
function listView(roots) {
  const list=el('div','cards');
  if (!roots.length) {
    const empty=el('div','empty');
    empty.append(icon('mesh'),el('h2','',t('No runs yet','暂无跑测记录')));
    list.append(empty);
  }
  if (roots.filter(r=>shown(r).modelReady).length===1) list.classList.add('single');
  roots.forEach(root=>list.append(runCard(root)));
  return list;
}
function openMapChoice() {
  const form=$('map-options');
  form.replaceChildren();
  for (const root of detail.roots.filter(r=>r.rankable)) {
    const action=button(runName(original(root)),()=>{
      $('map-dialog').close();
      if (root.id!==detail.rootId) change({mapRootId:root.id});
    },{style:'map-item'});
    action.setAttribute('aria-pressed',String(detail.rootId===root.id));
    if (shown(root).id!==root.id) action.append(el('small','',versionName(root,shown(root))));
    if (root.id===detail.rootId) action.append(lineIcon('m5 12 4 4L19 6'));
    form.append(action);
  }
  $('map-dialog').showModal();
}
function render() {
  const name=detail.names?.[locale] || detail.names?.en || unit;
  const roots=[...detail.roots].sort((a,b)=>Number(original(b).startedAt)-Number(original(a).startedAt));
  const root=roots.find(r=>r.id===rootId);
  document.title=name+' · Sim-BIM';
  $('building').hidden=!root;$('building').textContent=name;
  $('heading').textContent=root?t('Revision history','修订历史'):name;
  $('context').textContent=root?runName(original(root)):
    (zh?'共 '+roots.length+' 次跑测':roots.length+(roots.length===1?' run':' runs'));
  const materials=$('materials');
  materials.hidden=!!root || !detail.hasMaterials;
  if (!materials.hidden) {
    materials.href=destination('/建筑素材库/index.html?unit='+encodeURIComponent(unit)).href;
    materials.textContent=t('Building materials','建筑素材');
  }
  $('map-choice').hidden=!!root || roots.filter(r=>r.rankable).length<2;
  const launchButton=$('launch'), launchStatus=$('launch-status');
  launchButton.hidden=!!root;
  launchButton.disabled=detail.canLaunch===false;
  launchStatus.hidden=!!root || detail.canLaunch!==false;
  if (launchStatus.hidden) launchButton.removeAttribute('aria-describedby');
  else launchButton.setAttribute('aria-describedby','launch-status');
  $('content').setAttribute('aria-busy','false');
  observe.disconnect();
  $('content').replaceChildren(root ? revisions(root) : listView(roots));
}
function signature(data) {
  return JSON.stringify(data,function(key,value){
    return key==='elapsedSeconds' && this.status==='running' ? undefined : value;
  });
}
async function refresh() {
  if (fetching || changing || document.hidden || $('map-dialog').open) return;
  const ticket=++generation;
  fetching=true;
  try {
    const incoming=await request(casePath);
    if (ticket!==generation) return;
    if (signature(incoming)!==signature(detail)) {
      detail=incoming;render();
    }
    if ($('notice').dataset.request==='error') notice('');
  } catch {
    if (ticket!==generation) return;
    notice(t('Could not load this building.','无法加载建筑记录。'),refresh);
    $('notice').dataset.request='error';
  } finally {fetching=false;}
}
async function launch(runId) {
  if (!detail || detail.canLaunch===false || opening) return;
  opening=true;$('launch').disabled=true;notice('');
  const official=detail.canLaunch===true;
  const tab=official ? window.open('about:blank','_blank') : null;
  if (tab) tab.opener=null;
  try {
    const result=await request('prepare/'+encodeURIComponent(unit),runId ? {locale,runId} : {locale});
    if (!official) { location.assign(destination(result.url)); return; }
    const url=new URL(result.url);
    if (url.protocol!=='http:' || url.hostname!=='127.0.0.1' || !url.port || url.username || url.password ||
        url.pathname!==(runId ? '/static/viewer.html' : '/')) throw Error();
    if (tab && !tab.closed) tab.location.replace(url.href);
    else location.assign(url.href);
  } catch (error) {
    if (tab && !tab.closed) tab.close();
    notice(error.message || t('Could not open the workbench.','无法打开工作台。'),()=>launch(runId));
  } finally {
    opening=false;$('launch').disabled=detail.canLaunch===false;
  }
}
document.documentElement.lang=locale;
$('home').href=destination('/parcel');
const map=destination('/parcel');map.searchParams.set('unit',unit);
$('district').href=map;$('district').textContent=t('Kowloon Bay','九龙湾');
$('building').href=buildingPath();
$('launch').append(icon('plus'),document.createTextNode(t('New run','新建跑测')));
$('launch-status').textContent=t('New runs will be available when the released Agent is connected.',
  '接入正式版 Agent 后即可新建跑测。');
$('launch').onclick=()=>launch();
$('map-choice').textContent=t('Map model','选择地块模型');
$('map-choice').onclick=openMapChoice;
$('map-choice').dataset.save='';
$('map-title').textContent=t('Choose a model for the map','选择地块模型');
$('close').append(icon('close'));$('close').setAttribute('aria-label',t('Close','关闭'));
$('close').onclick=()=>$('map-dialog').close();
for (const b of document.querySelectorAll('[data-lang]')) {
  b.setAttribute('aria-pressed',String(b.dataset.lang===locale));
  b.onclick=()=>{
    const url=new URL(location.href);url.searchParams.set('lang',b.dataset.lang);
    location.replace(url);
  };
}
$('heading').textContent=t('Loading…','加载中…');
window.addEventListener('pageshow',refresh);
window.addEventListener('focus',refresh);
document.addEventListener('visibilitychange',refresh);
setInterval(refresh,8000);
setInterval(()=>{
  if (!document.hidden) for (const node of document.querySelectorAll('[data-started]')) {
    node.textContent=duration({status:'running',startedAt:Number(node.dataset.started)});
  }
},1000);
refresh();
