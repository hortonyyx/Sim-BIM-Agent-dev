(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const offline = window.ParcelOffline;
  const query = new URLSearchParams(location.search);
  let locale = (query.get('lang') || offline?.locale) === 'zh-CN' ? 'zh-CN' : 'en';
  const t = key => window.ParcelText(locale,key);
  const app = window.ParcelScene, cameraKey = 'sim-bim:kowloon-camera:1';
  let cases = [], matches = [], selected = query.get('unit'), refreshing = false, ready = false;
  let noticeKey, retry, progressCount, sceneFailure = false, generation = 0;
  const geometryCache = new Map();
  const icons = {
    download:'<path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/>',
    x:'<path d="m5 5 14 14M19 5 5 19"/>', plus:'<path d="M12 4v16M4 12h16"/>',
    minus:'<path d="M4 12h16"/>',
    north:'<path d="M12 2 4 21l8-4 8 4Z"/><path fill="currentColor" d="m12 2-8 19 8-4Z"/>',
    overview:'<path d="m3 8 9-5 9 5-9 5-9-5Zm0 0v9l9 5 9-5V8m-9 5v9"/>',
    focus:'<path d="M8 4H4v4m12-4h4v4M4 16v4h4m12-4v4h-4"/><circle cx="12" cy="12" r="3.5"/>',
    search:'<circle cx="10" cy="10" r="6.5"/><path d="m15 15 6 6"/>',
    back:'<path d="m14.5 5-7 7 7 7"/>'
  };
  function element(tag,text){
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    return el;
  }
  function action(text,fn) {
    const b = element('button',text); b.type='button'; b.onclick=fn; return b;
  }
  function notice(key,callback) {
    noticeKey=key; retry=callback;
    $('notice').hidden=!key;
    $('noticeText').replaceChildren(key ? t(key) : '');
    if (callback) {
      const b=action(t('retry'),()=>{notice();callback();});
      b.className='retry'; $('noticeText').append(b);
    }
  }
  function progress(done,total) {
    if (done!==undefined) progressCount = [done,total];
    $('loading').hidden = ready;
    $('progress').hidden = sceneFailure;
    if (sceneFailure) {
      $('loadText').replaceChildren(t('loadError'),' ',action(t('retry'),()=>location.reload()));
      return;
    }
    $('loadText').textContent=t('loading')+(progressCount ? ' '+progressCount.join(' / ') : '');
    if(progressCount) { $('progress').max=progressCount[1]||1; $('progress').value=progressCount[0]; }
  }
  function translate(){
    document.documentElement.lang=locale; document.title=t('title')+' · Sim-BIM';
    for(const [suffix,attribute] of [['t','textContent'],['aria','aria-label'],['title','title'],['placeholder','placeholder']]){
      document.querySelectorAll('[data-'+suffix+']').forEach(el=>{
        const label=t(el.dataset[suffix]);
        if(attribute==='textContent') el.textContent=label; else el.setAttribute(attribute,label);
      });
    }
    document.querySelectorAll('[data-lang]').forEach(el=>el.setAttribute('aria-pressed',String(el.dataset.lang===locale)));
    $('viewport').querySelector('canvas')?.setAttribute('aria-label',t('viewportHelp'));
    if(offline) { $('home').removeAttribute('href'); $('exportLink').hidden=true; $('offlineLabel').hidden=false; }
    else { $('home').href='/?lang='+locale; $('exportLink').href='/api/parcel/export?lang='+locale; }
    notice(noticeKey,retry); progress();
    if(!$('matches').hidden) search();
    if(offline) offlineDetails();
    if(ready) app.draw();
  }
  function updateUrl(){
    const url = new URL(location.href);
    url.searchParams.set('lang',locale);
    if (selected) url.searchParams.set('unit',selected); else url.searchParams.delete('unit');
    try {history.replaceState(history.state,'',url);} catch { /* file: URLs may disallow rewriting */ }
  }
  const unitName = row => row?.names?.[locale] || row?.names?.en || row?.id;
  const find = id => cases.find(row=>row.id===id);

  // A file: snapshot has no workbench server. Open its embedded, read-only record page.
  function offlineDetails(){
    const id=location.hash.slice(1);
    const detail=offline.cases[id];
    $('offlineCase').hidden=!detail; $('viewport').hidden=!!detail;
    if(!detail)return;
    $('unitId').textContent=unitName(detail);
    $('history').replaceChildren();
    for(const root of detail.roots){
      root.nodes.forEach((node,index)=>{
        const row=element('article');
        const date=typeof node.startedAt==='number'?new Date(node.startedAt*1000):new Date(node.startedAt);
        const stamp=Number.isFinite(date.getTime())?date.toLocaleString(locale):'';
        const label=index ? t('edit')+' '+index : t('firstRun');
        row.append(element('strong',[stamp,node.config?.coordinator?.model,label].filter(Boolean).join(' · ')));
        if(node.status==='failed') row.append(element('span',node.messageTranslations?.[locale]||node.message||t('failed')));
        for(const [key,url] of [['model',node.modelUrl],['trace',node.traceUrl]]) {
          if(!url || !/^runs\/[\w-]+\/[\w-]+\/(model|trace)\.html$/.test(url))continue;
          const a=element('a',t(key)); a.href=url+'?lang='+locale;row.append(a);
        }
        $('history').append(row);
      });
    }
    if(!detail.roots.length) $('history').append(element('p',t('noRuns')));
  }
  function openBuilding(id){
    if(!id || !find(id))return;
    if(offline){location.hash=id;return;}
    try {sessionStorage.setItem(cameraKey, JSON.stringify({id,view:app.saveView()}));} catch { /* optional */ }
    location.assign('/static/building.html?'+new URLSearchParams({unit:id,lang:locale}));
  }
  function restoreView(){
    if (!offline) {
      try {
        const item=JSON.parse(sessionStorage.getItem(cameraKey));
        sessionStorage.removeItem(cameraKey);
        if(item && (!selected||item.id===selected) && app.restoreView(item.view))return;
      }catch { /* fall through to the selected building */ }
    }
    if(selected && find(selected)) focus(selected);
  }
  function hover(id,x,y){
    const label=$('hoverLabel');
    label.hidden=!id;
    if(!id)return;
    label.textContent=unitName(find(id))||id;
    label.style.left=Math.max(4,Math.min(x+15,$('viewport').clientWidth-label.offsetWidth-8))+'px';
    label.style.top=Math.max(4,Math.min(y-40,$('viewport').clientHeight-label.offsetHeight-8))+'px';
  }
  function focus(id){
    selected=id;
    $('matches').hidden=true;
    $('search').value=unitName(find(id));
    app.select(id); app.view('selected'); updateUrl();
  }
  function search(){
    const needle=$('search').value.trim().toLowerCase();
    matches=needle ? cases.filter(row=>[row.id,...Object.values(row.names||{})]
      .some(text=>text.toLowerCase().includes(needle))) : [];
    $('matches').hidden=!needle;
    $('matches').replaceChildren();
    if(!needle)return;
    if(!matches.length)$('matches').append(element('p',t('noResults')));
    for(const row of matches){
      const b=action(unitName(row),()=>focus(row.id));
      if(unitName(row)!==row.id)b.append(element('small',row.id));
      $('matches').append(b);
    }
  }
  async function request(path){
    const response=await fetch('/api/parcel/'+path+'?lang='+locale,{cache:'no-store'});
    if(!response.ok)throw Error('HTTP '+response.status);
    return response.json();
  }
  async function models(){
    const ticket=++generation;
    if(offline){app.setModels(offline.geometry);return;}
    if(!$('bimSwitch').checked)return;
    const wanted=cases.filter(row=>row.nodeId);
    const next={};let failed=false;
    async function load(){
      while(wanted.length && ticket===generation){
        const row=wanted.shift(), key=encodeURIComponent(row.id)+'/'+encodeURIComponent(row.nodeId);
        try{
          if(!geometryCache.has(key)) geometryCache.set(key,request('geometry/'+key));
          const data=await geometryCache.get(key);
          if(!data)throw Error('Missing geometry');
          next[row.id]=data;
        } catch {geometryCache.delete(key);failed=true;}
      }
    }
    await Promise.all(Array.from({length:Math.min(3,wanted.length)},load));
    if(ticket!==generation)return;
    app.setModels(next);
    if(failed)notice('geometryError',models);
    else if(noticeKey==='geometryError')notice();
  }
  async function refresh(){
    if(offline || refreshing || !ready || document.hidden)return;
    refreshing=true;
    try{
      const data=await request('overview');
      const changed=JSON.stringify(data.cases)!==JSON.stringify(cases);
      cases=data.cases;
      if(changed)await models();
      if(noticeKey==='loadError')notice();
    }catch{notice('loadError',refresh);}
    finally{refreshing=false;}
  }
  async function start(){
    document.querySelectorAll('[data-icon]').forEach(i=>{
      i.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true">'+icons[i.dataset.icon]+'</svg>';
    });
    document.querySelectorAll('[data-lang]').forEach(b=>b.onclick=()=>{locale=b.dataset.lang;updateUrl();translate();});
    $('search').oninput=search;
    $('search').onfocus=search;
    $('find').onsubmit=e=>{e.preventDefault();search();if(matches.length)focus(matches[0].id);else $('search').focus();};
    document.addEventListener('pointerdown',e=>{if(!e.target.closest('.search-wrap'))$('matches').hidden=true;});
    document.addEventListener('keydown',e=>{if(e.key==='Escape')$('matches').hidden=true;});
    $('dismiss').onclick=()=>notice();
    $('back').onclick=()=>{location.hash='';};
    if(offline)window.addEventListener('hashchange',offlineDetails);
    document.querySelectorAll('[data-view]').forEach(b=>b.onclick=()=>{
      if(b.dataset.view==='all'||b.dataset.view==='top'){
        selected=null; app.select(null); $('search').value=''; updateUrl();
      }
      app.view(b.dataset.view);
    });
    $('bimSwitch').checked=true;
    $('bimSwitch').onchange=()=>{app.showBim($('bimSwitch').checked);models();};
    translate();
    try{
      const [overview,scene]=offline?[offline.overview,offline.scene]:await Promise.all([request('overview'),request('scene')]);
      cases=overview.cases;
      const buildingModels=models();
      await app.start(scene,{select:openBuilding,hover,progress});
      await buildingModels;
      app.showBim($('bimSwitch').checked);restoreView();
      ready=true; progress();
      if(!offline){
        window.addEventListener('pageshow',refresh); window.addEventListener('focus',refresh);
        document.addEventListener('visibilitychange',refresh);setInterval(refresh,15000);
      }
    }catch(err){console.error(err);sceneFailure=true;progress();}
  }
  start();
})();
