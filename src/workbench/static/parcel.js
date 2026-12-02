(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const offline = window.ParcelOffline;
  const url = new URL(location.href);
  let locale = (url.searchParams.get('lang') || offline?.locale) === 'zh-CN' ? 'zh-CN' : 'en';
  const t = key => window.ParcelText(locale,key);
  const api = '/api/parcel/';
  let overview = {cases:[]}, sceneData = {units:[]}, selected = url.searchParams.get('unit') || null;
  let detail = null, filter = '', ready = false, syncBusy = false, preparing = false;
  let errorKey = '', noticeAction, sceneFailure = false, progressCount = null, caseFailure = false;
  let geometryRequest = 0, sourceGeneration = new Map(), geometry = {}, dragId = null;
  const mutations = new Set(), opened = new Set(), geometryCache = new Map(), pendingCase = new Map();
  const icons = {
    download:'<path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/>',
    x:'<path d="m5 5 14 14M19 5 5 19"/>', plus:'<path d="M12 4v16M4 12h16"/>',
    pin:'<path d="M19 10c0 5-7 11-7 11S5 15 5 10a7 7 0 1 1 14 0Z"/><circle cx="12" cy="10" r="2"/>',
    overview:'<path d="m3 8 9-5 9 5-9 5-9-5Zm0 0v9l9 5 9-5V8m-9 5v9"/>',
    top:'<rect x="4" y="4" width="16" height="16" rx="1"/><path d="M4 11h8v9m0-14v5h8"/>',
    focus:'<path d="M8 4H4v4m12-4h4v4M4 16v4h4m12-4v4h-4"/><circle cx="12" cy="12" r="3.5"/>',
    search:'<circle cx="10" cy="10" r="6.5"/><path d="m15 15 6 6"/>',
    back:'<path d="m14.5 5-7 7 7 7"/>',next:'<path d="m9 5 7 7-7 7"/>',
    up:'<path d="m6 14 6-6 6 6"/>',down:'<path d="m6 10 6 6 6-6"/>',
    grip:'<path d="M8 6h1m6 0h1M8 12h1m6 0h1M8 18h1m6 0h1"/>'
  };
  function element(tag, cls='', value) {
    const e=document.createElement(tag);
    if(cls)e.className=cls;
    if(value!==undefined && value!==null)e.textContent=value;
    return e;
  }
  function drawIcon(i) {
    const shape=icons[i.dataset.icon];
    if(shape)i.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true">'+shape+'</svg>';
  }
  function icon(key) {
    const i=element('i'); i.dataset.icon=key; i.setAttribute('aria-hidden','true'); drawIcon(i); return i;
  }
  function button(label, callback, css='') {
    const b=element('button',css,label); b.type='button'; b.addEventListener('click',callback); return b;
  }
  function pageLink(raw) {
    if(!raw)return null;
    try {
      const link=new URL(raw,location.href);
      if(offline ? (link.protocol!==url.protocol || link.host!==url.host) : link.origin!==url.origin)return null;
      if(!['http:','https:','file:'].includes(link.protocol))return null;
      link.searchParams.set('lang',locale); return link.href;
    } catch { return null; }
  }
  function link(label,target) {
    const href=pageLink(target); if(!href)return null;
    const a=element('a','',label); a.href=href; a.target='_blank'; a.rel='noopener'; return a;
  }
  function updateUrl() {
    const next=new URL(location.href);
    next.searchParams.set('lang',locale);
    if(selected)next.searchParams.set('unit',selected); else next.searchParams.delete('unit');
    try { history.replaceState(null,'',next.href); } catch { /* Some local file browsers limit history writes. */ }
  }
  function notice(key,action=null) { errorKey=key; noticeAction=action; drawNotice(); }
  function drawNotice() {
    $('notice').hidden=!errorKey;
    $('noticeText').replaceChildren(document.createTextNode(errorKey?t(errorKey):''));
    if(noticeAction){
      const extra=noticeAction.href ? link(t(noticeAction.label),noticeAction.href) :
        button(t(noticeAction.label),noticeAction.fn,'retry');
      if(extra) $('noticeText').append(' ',extra);
    }
  }
  async function request(path,body) {
    const target=new URL(api+path,location.origin);
    target.searchParams.set('lang',locale);
    const options=body ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)} : {};
    const response=await fetch(target,{...options,cache:'no-store'});
    if(!response.ok){const e=new Error('HTTP '+response.status);e.status=response.status;throw e;}
    return response.json();
  }
  function textLanguage() {
    document.documentElement.lang=locale; document.title=t('title')+' · Sim-BIM';
    document.querySelectorAll('[data-t]').forEach(el=>{el.textContent=t(el.dataset.t);});
    document.querySelectorAll('[data-aria]').forEach(el=>{el.setAttribute('aria-label',t(el.dataset.aria));});
    document.querySelectorAll('[data-title]').forEach(el=>{el.title=t(el.dataset.title);});
    document.querySelectorAll('[data-placeholder]').forEach(el=>{el.placeholder=t(el.dataset.placeholder);});
    document.querySelectorAll('[data-lang]').forEach(el=>el.setAttribute('aria-pressed',String(el.dataset.lang===locale)));
    $('viewport').querySelector('canvas')?.setAttribute('aria-label',t('viewportHelp'));
    $('bimSwitch').setAttribute('aria-label',t('changeModel'));
    $('exportLink').href=api+'export?lang='+locale;
    $('exportLink').hidden=!!offline; $('offlineLabel').hidden=!offline;
    drawNotice(); drawProgress(); drawSummary(); drawCatalog(); drawPanel();
  }
  function drawSummary() {
    const rows=overview.cases || [];
    $('unitCount').textContent=rows.length || sceneData.units.length || (ready?'0':'—');
    $('completeCount').textContent=rows.length || ready ? String(rows.filter(r=>r.nodeId).length) : '—';
    const checked=$('bimSwitch').checked;
    $('layerLabel').textContent=t(checked?'modelLayer':'sourceMesh'); $('layerDot').classList.toggle('bim',checked);
  }
  function drawProgress() {
    $('loading').hidden=ready&&!sceneFailure;
    if(sceneFailure) {
      $('progress').hidden=true; $('loadText').replaceChildren(t('loadError'),' ',button(t('retry'),()=>location.reload(),'retry'));return;
    }
    $('loadText').textContent=t('loading')+(progressCount?' '+progressCount[0]+' / '+progressCount[1]:'');
    $('progress').hidden=false;
    if(progressCount){$('progress').max=progressCount[1] || 1;$('progress').value=progressCount[0];}
  }
  function runCount(count) { return count+' '+t(count===1?'oneRun':'runs'); }
  function unitName(unit) { return unit?.names?.[locale] || unit?.names?.en || ''; }
  function drawCatalog() {
    const items=document.createDocumentFragment(), text=filter.toLowerCase().trim();
    const all=overview.cases || [], rows=all.filter(row=>
      [row.id,...Object.values(row.names || {})].some(value=>value.toLowerCase().includes(text)));
    $('catalogCount').textContent=text ? rows.length+' / '+all.length : (all.length || '');
    for(const row of rows) {
      const b=button('',()=>choose(row.id),'row-button'); b.dataset.unit=row.id;
      const dot=element('i','status-dot'+(row.nodeId?' ready':''));dot.setAttribute('aria-hidden','true');
      b.append(dot,element('span','row-id',row.id));
      if(unitName(row))b.append(element('span','row-name',unitName(row)));
      b.append(element('span','row-meta',runCount(row.runCount || 0)),icon('next'));
      items.append(b);
    }
    if(!rows.length&&text) {
      const empty=element('div','empty');empty.append(element('strong','',t('noResults')),
        button(t('clear'),()=>{$('search').value='';filter='';drawCatalog();$('search').focus();},'retry'));
      items.append(empty);
    }
    $('buildingList').replaceChildren(items);
  }
  function dateLabel(node) {
    if(!node.startedAt)return '';
    const stamp=typeof node.startedAt==='number' ? new Date(node.startedAt*1000) : new Date(node.startedAt);
    if(Number.isNaN(stamp.getTime()))return '';
    return new Intl.DateTimeFormat(locale==='en'?'en-GB':'zh-CN',
      {year:'numeric',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}).format(stamp);
  }
  function durationText(seconds) {
    const total=Math.max(0,Math.floor(seconds)), hours=Math.floor(total/3600);
    const minutes=Math.floor(total%3600/60), parts=[];
    if(hours)parts.push(hours+t('hourShort'));
    if(hours||minutes)parts.push(minutes+t('minuteShort'));
    parts.push(total%60+t('secondShort'));
    return t('elapsed')+' '+parts.join(locale==='zh-CN'?'':' ');
  }
  function duration(node) {
    if(!node)return null;
    const live=node.status==='running'&&!offline&&Number.isFinite(node.startedAt);
    let seconds=node.elapsedSeconds;
    if(live)seconds=Date.now()/1000-node.startedAt;
    else if(!Number.isFinite(seconds)&&Number.isFinite(node.endedAt)&&Number.isFinite(node.startedAt))seconds=node.endedAt-node.startedAt;
    if(!Number.isFinite(seconds)||seconds<0)return null;
    const span=element('span','node-meta',durationText(seconds));
    if(live)span.dataset.elapsedStart=node.startedAt;
    return span;
  }
  function tickElapsed() {
    if(document.hidden)return;
    const now=Date.now()/1000;
    document.querySelectorAll('[data-elapsed-start]').forEach(span=>{
      span.textContent=durationText(now-Number(span.dataset.elapsedStart));
    });
  }
  function caseSignature(record) {
    return JSON.stringify(record,function(key,value){
      return key==='elapsedSeconds'&&this.status==='running'?undefined:value;
    });
  }
  const labels = ['queued','pending','running','completed','failed','interrupted','cancelled','canceled'];
  function statusLabel(status) { return t(labels.includes(status)?status:'unknown'); }
  function concise(value) {
    if(value==null||value==='')return '';
    if(Array.isArray(value))return value.map(concise).filter(Boolean).join(' · ');
    if(typeof value==='object') return Object.entries(value).map(([key,v])=>t(key)+' = '+concise(v)).join(', ');
    return String(value);
  }
  function route(model){
    if(!model || typeof model==='string')return model || '';
    return [model.provider,model.model].filter(Boolean).join(' / ') || concise(model);
  }
  function fields(config,runId) {
    const list=element('dl','fields');
    function add(key,value) {
      if(value===undefined||value===null||value==='')return;
      const f=element('div','field');f.append(element('dt','',t(key)),element('dd','',value));list.append(f);
    }
    add('caseId',runId);
    if(!config){add('config',t('missingConfig'));return list;}
    add('coordinator',route(config.coordinator));
    if(Array.isArray(config.workers))add('workers',config.workers.map(route).join('\n')||t('none'));
    add('brief',config.taskBrief);
    if(config.inputs?.length) {
      add('inputs',config.inputs.map(item=>typeof item==='string'?item:[item.name || item.kind,item.caption].filter(Boolean).join(' · ')).join('\n'));
    }
    if(config.thicknessCandidatesMm) add('thickness',Object.entries(config.thicknessCandidatesMm).map(([key,v])=>t(key)+'  '+concise(v)).join('\n'));
    if(config.parameters) add('parameters',Object.entries(config.parameters).map(([key,v])=>t(key)+'  '+concise(v)).join('\n'));
    if(config.edits){
      const edit=config.edits;
      add('edits',edit.instructions);
      if(Number.isFinite(edit.northAngle))add('northAngle',edit.northAngle+'°');
      if(edit.notes?.length)add('notes',edit.notes.map(n=>[n.text,(n.targets||[]).map(x=>x.label||x.id).join(', ')].filter(Boolean).join(' · ')).join('\n'));
    }
    if(config.locale)add('runLanguage',t(config.locale));
    return list;
  }
  function nodeRow(node,root,depth) {
    const row=element('div','node');
    if(depth){row.dataset.depth=depth;row.style.marginInlineStart=Math.min(depth,5)*8+'px';}
    row.dataset.node=node.id;
    const head=element('div','node-title');
    if(depth)head.append(element('span','node-level','↳'));
    const typ=node.kind==='edit'||node.parentId?'edit':'firstRun';
    const edits=(root.nodes || []).filter(n=>n.kind==='edit'||n.parentId);
    const arm=node.config?.parameters?.arm;
    const armName=arm==='G0'?t('generalCodex'):arm==='P'?'Sim-BIM Agent':'';
    const title=node.historical?[armName,t('archivedRun')].filter(Boolean).join(' · '):
      typ==='edit'?t('edit')+' '+(edits.findIndex(n=>n.id===node.id)+1):t(typ);
    head.append(element('strong','',title));
    const status=element('span','status',statusLabel(node.status));status.dataset.status=node.status;head.append(status);
    if(node.id===detail.nodeId&&root.id===detail.rootId) head.append(element('span','applied',t('onParcel')));
    else if(root.adoptedId===node.id) head.append(element('span','applied',t('adopted')));
    row.append(head);
    const line=[dateLabel(node),route(node.config?.coordinator)].filter(Boolean).join(' · ');
    const elapsed=duration(node);
    if(line||elapsed){
      const meta=element('p','node-meta',line);
      if(elapsed){if(line)meta.append(' · ');meta.append(elapsed);}
      row.append(meta);
    }
    if(node.status==='failed'||node.status==='interrupted')row.append(element('p','error-message',node.messageTranslations?.[locale] || node.message || t('openFailure')));
    if(node.status==='running' && !line)row.append(element('p','node-meta',t('working')));
    const actions=element('div','actions');
    for(const a of [node.modelReady&&link(t('model'),node.modelUrl),link(t('trace'),node.traceUrl),
      !offline&&node.editable!==false&&node.modelReady&&link(t('editFrom'),node.editUrl || node.modelUrl)])if(a)actions.append(a);
    if(!offline&&node.modelReady&&root.rankable!==false&&node.id!==root.adoptedId){
      const adopt=button(t('adopt'),()=>saveChange({rootId:root.id,nodeId:node.id}));adopt.disabled=mutations.has(selected);actions.append(adopt);
    }
    row.append(actions);
    const config=element('details','configuration');config.open=opened.has(node.id);
    const summary=element('summary','',t('config'));
    summary.addEventListener('click',()=>{if(config.open)opened.delete(node.id);else opened.add(node.id);});
    config.append(summary,fields(node.config,node.id));row.append(config);
    return row;
  }
  function remainingRoots() {return detail?.roots.filter(root=>root.rankable).map(root=>root.id) || [];}
  function reorder(id,to) {
    const order=remainingRoots(), from=order.indexOf(id);
    if(from<0||to<0||to>=order.length||from===to)return;
    order.splice(to,0,order.splice(from,1)[0]);saveChange({order},id);
  }
  function moveButton(key,id,index,disabled) {
    const b=button('',()=>reorder(id,index));b.append(icon(key==='orderUp'?'up':'down'));
    b.title=t(key);b.setAttribute('aria-label',t(key)+' · '+id);b.disabled=disabled||mutations.has(selected);b.dataset.move=key;return b;
  }
  function rootCard(root,index,ranked) {
    const group=element('article','run-group');group.dataset.root=root.id;
    const header=element('div','run-title'), pos=ranked.indexOf(root.id);
    if(!offline&&pos>=0&&ranked.length>1){
      const grip=element('span','grip');grip.append(icon('grip'));grip.title=t('drag');grip.draggable=true;
      grip.addEventListener('dragstart',e=>{dragId=root.id;e.dataTransfer.setData('text/plain',root.id);e.dataTransfer.effectAllowed='move';});
      grip.addEventListener('dragend',()=>{dragId=null;document.querySelectorAll('.drag-over').forEach(n=>n.classList.remove('drag-over'));});
      group.addEventListener('dragover',e=>{if(ranked.includes(dragId)){e.preventDefault();e.dataTransfer.dropEffect='move';group.classList.add('drag-over');}});
      group.addEventListener('dragleave',e=>{if(!group.contains(e.relatedTarget))group.classList.remove('drag-over');});
      group.addEventListener('drop',e=>{e.preventDefault();group.classList.remove('drag-over');if(dragId)reorder(dragId,pos);dragId=null;});
      header.append(grip);
    }
    const original=(root.nodes||[]).find(node=>node.id===root.id);
    header.append(element('h4','',original?.label || t('run')+' '+(index+1)));
    if(ranked.length>1&&pos>=0)header.append(element('span','rank-label',t('rank')+' '+(pos+1)));
    const rootTime=duration(original);
    if(rootTime)header.append(rootTime);
    if(!offline&&pos>=0&&ranked.length>1){
      const controls=element('span','ranker');controls.append(moveButton('orderUp',root.id,pos-1,pos===0),moveButton('orderDown',root.id,pos+1,pos===ranked.length-1));header.append(controls);
    }
    group.append(header);
    const nodes=root.nodes || [], byParent=new Map(), seen=new Set(), nodesById=new Set(nodes.map(n=>n.id));
    for(const node of nodes){
      const parent=nodesById.has(node.parentId)?node.parentId:null;
      if(!byParent.has(parent))byParent.set(parent,[]);byParent.get(parent).push(node);
    }
    function add(node,level) {
      if(seen.has(node.id))return;seen.add(node.id);group.append(nodeRow(node,root,level));
      (byParent.get(node.id)||[]).forEach(child=>add(child,level+1));
    }
    (byParent.get(null)||[]).forEach(node=>add(node,0));
    for(const node of nodes)if(!seen.has(node.id))add(node,0);
    return group;
  }
  function drawPanel() {
    $('catalog').hidden=!!selected;$('detail').hidden=!selected;
    $('selectedMarker').hidden=!selected;$('selectedMarker').textContent=selected||'';
    document.querySelector('[data-view=selected]').disabled=!selected;
    if(!selected)return;
    const name=unitName(detail) || unitName(overview.cases.find(row=>row.id===selected));
    $('unitId').textContent=name || selected;
    const unit=sceneData.units.find(u=>u.id===selected), h=unit?.bounds?unit.bounds[1][1]-unit.bounds[0][1]:null;
    $('unitInfo').textContent=[name?selected:'',Number.isFinite(h)?t('height')+' '+h.toFixed(1)+' m':''].filter(Boolean).join(' · ');
    $('newRun').hidden=!!offline;$('newRun').disabled=preparing;
    $('newRun').querySelector('span').textContent=t(preparing?'preparing':'newRun');
    $('rankHint').hidden=true;$('runCount').textContent='';
    const area=$('history');area.replaceChildren();
    if(!detail) {
      const empty=element('div','empty');
      empty.append(element('p','',t(caseFailure?'historyError':'loadingHistory')));
      if(caseFailure)empty.append(button(t('retry'),()=>loadCase(selected,true),'retry'));
      area.append(empty);return;
    }
    const roots=detail.roots || [], ranked=remainingRoots();
    $('runCount').textContent=runCount(detail.runCount ?? roots.length);
    if(!roots.length){const empty=element('div','empty');empty.append(element('strong','',t('noRuns')),element('p','',t(offline?'emptyOffline':'emptyOnline')));area.append(empty);return;}
    $('rankHint').hidden=ranked.length<2;
    const chronological=roots.map(root=>root.id).sort();
    roots.forEach(root=>area.append(rootCard(root,chronological.indexOf(root.id),ranked)));
  }
  async function loadCase(id,force=false) {
    if(!id)return;
    if(offline){detail=offline.cases[id] || {id,runCount:0,roots:[]};drawPanel();return;}
    if(pendingCase.has(id)&&!force)return;
    const ticket=Symbol(id);pendingCase.set(id,ticket);
    try{
      const item=await request('case/'+encodeURIComponent(id));
      if(pendingCase.get(id)!==ticket || id!==selected)return;
      const changed=caseSignature(item)!==caseSignature(detail);
      detail=item;caseFailure=false;if(changed)drawPanel();
    }catch{
      if(id===selected&&pendingCase.get(id)===ticket){caseFailure=true;if(!detail)drawPanel();else notice('historyError',{label:'retry',fn:()=>loadCase(id,true)});}
    }finally{if(pendingCase.get(id)===ticket)pendingCase.delete(id);}
  }
  function choose(id) {
    if(id && !overview.cases.some(row=>row.id===id))return;
    if(selected===id && detail)return;
    selected=id||null;detail=null;caseFailure=false;opened.clear();
    window.ParcelScene?.select(selected);updateUrl();drawPanel();$('sidebar').scrollTop=0;
    if(selected)loadCase(selected,true);
  }
  async function submitChange(id,revision,delta) {
    const path='case/'+encodeURIComponent(id);
    try { return await request(path,{revision,...delta}); }
    catch(e) {
      if(e.status!==409||!Array.isArray(delta.order))throw e;
      // A completed run can enter the ranking without a manual selection revision.
      const latest=await request(path), eligible=latest.roots.filter(r=>r.rankable).map(r=>r.id);
      const added=eligible.filter(rootId=>!delta.order.includes(rootId));
      if(latest.revision!==revision||!added.length||!delta.order.every(rootId=>eligible.includes(rootId)))throw e;
      return request(path,{revision,order:[...delta.order,...added]});
    }
  }
  async function saveChange(delta,focusRoot) {
    const id=selected;if(!detail||offline||mutations.has(id))return;
    const revision=detail.revision;mutations.add(id);drawPanel();
    try{
      const updated=await submitChange(id,revision,delta);
      if(selected===id){pendingCase.delete(id);detail=updated;caseFailure=false;}
      await refreshOverview();
    } catch(e){
      if(selected===id){notice(e.status===409?'conflict':'changeError');await loadCase(id,true);}
    } finally{
      mutations.delete(id);if(selected===id){drawPanel();if(focusRoot){
        const row=[...document.querySelectorAll('[data-root]')].find(el=>el.dataset.root===focusRoot);
        row?.querySelector('.ranker button:not(:disabled)')?.focus({preventScroll:true});
      }}
    }
  }
  async function launch() {
    if(!selected||offline||preparing)return;
    const id=selected;preparing=true;drawPanel();
    const target=window.open('about:blank','_blank');if(target)target.opener=null;
    try {
      const prepared=await request('prepare/'+encodeURIComponent(id),{locale});
      const address=pageLink(prepared.url);if(!address)throw new Error('invalid target');
      if(target&&!target.closed)target.location.href=address;
      else notice('openPrepared',{label:'newRun',href:address});
    }catch{target?.close();notice('prepareError',{label:'retry',fn:launch});}
    finally{preparing=false;drawPanel();}
  }
  async function updateGeometry() {
    const generation=++geometryRequest, wanted=overview.cases.filter(row=>row.nodeId);
    if(offline){geometry=offline.geometry || {};window.ParcelScene.setModels(geometry);return;}
    if(!$('bimSwitch').checked)return;
    let failed=false;
    const result={}, nextVersions=new Map();
    const queue=[...wanted];
    async function load() {
      while(queue.length&&generation===geometryRequest){
        const row=queue.shift(), key=row.id+'/'+row.nodeId;
        try{
          if(!geometryCache.has(key)){
            const req=request('geometry/'+encodeURIComponent(row.id)+'/'+encodeURIComponent(row.nodeId));
            geometryCache.set(key,req);
            req.catch(()=>{geometryCache.delete(key);});
          }
          const item=await geometryCache.get(key);
          if(item){result[row.id]=item;nextVersions.set(row.id,row.nodeId);}
          else {geometryCache.delete(key);failed=true;}
        } catch {failed=true;}
      }
    }
    await Promise.all(Array.from({length:Math.min(3,queue.length)},load));
    if(generation!==geometryRequest)return;
    const changed=sourceGeneration.size!==nextVersions.size||[...nextVersions].some(([id,version])=>sourceGeneration.get(id)!==version);
    if(changed){sourceGeneration=nextVersions;geometry=result;window.ParcelScene.setModels(geometry);}
    if(failed)notice('geometryError',{label:'retry',fn:()=>{notice('');updateGeometry();}});
  }
  function applyOverview(data) {
    const changed=JSON.stringify(overview)!==JSON.stringify(data);
    overview=data;
    if(changed){drawCatalog();drawSummary();if(ready&&$('bimSwitch').checked)updateGeometry();}
  }
  async function refreshOverview() {if(!offline) applyOverview(await request('overview'));}
  async function poll(){
    if(offline||syncBusy||document.hidden||!ready||mutations.size||dragId)return;
    syncBusy=true;
    try{await refreshOverview();if(selected)await loadCase(selected);}
    catch{notice('loadError',{label:'retry',fn:()=>{notice('');poll();}});}
    finally{syncBusy=false;}
  }
  async function start() {
    document.querySelectorAll('[data-icon]').forEach(drawIcon);
    document.querySelectorAll('[data-lang]').forEach(b=>b.onclick=()=>{locale=b.dataset.lang;updateUrl();textLanguage();});
    $('search').oninput=e=>{filter=e.target.value;drawCatalog();};
    $('back').onclick=()=>choose(null);$('newRun').onclick=launch;$('dismiss').onclick=()=>notice('');
    document.querySelectorAll('[data-view]').forEach(b=>b.onclick=()=>window.ParcelScene.view(b.dataset.view));
    $('bimSwitch').onchange=()=>{const show=$('bimSwitch').checked;window.ParcelScene.showBim(show);drawSummary();if(show)updateGeometry();};
    textLanguage();
    try{
      const data=offline?[offline.overview,offline.scene]:await Promise.all([request('overview'),request('scene')]);
      sceneData=data[1];applyOverview(data[0]);
      if(selected&&!overview.cases.some(row=>row.id===selected))selected=null;
      drawPanel();if(selected)loadCase(selected,true);
      await window.ParcelScene.start(sceneData,{
        select:choose,progress:(done,total)=>{progressCount=[done,total];drawProgress();},
        error:()=>{sceneFailure=true;drawProgress();}
      });
      if(sceneFailure)return;
      ready=true;drawProgress();drawSummary();window.ParcelScene.select(selected);
      window.ParcelScene.showBim($('bimSwitch').checked);
      if($('bimSwitch').checked)updateGeometry();
      if(!offline){
        window.addEventListener('focus',poll);document.addEventListener('visibilitychange',poll);setInterval(poll,10000);setInterval(tickElapsed,1000);
      }
    }catch{sceneFailure=true;drawProgress();}
  }
  start();
})();
