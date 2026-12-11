// A parcel tab keeps its own building even when another workspace is open.
const params = new URLSearchParams(location.search);
const requested = params.get('unit');
export const caseUnit = /^KB-\d{3}$/.test(requested || '') ? requested : null;
export const readOnlyCase = !!caseUnit && params.get('readonly')==='1';
export function caseURL(path) {
  const url = new URL(path, location.origin);
  if (caseUnit && url.origin === location.origin) {
    url.searchParams.set('unit', caseUnit);
    if (url.pathname.startsWith('/api/')) url.searchParams.set('lang', document.documentElement.lang || 'en');
    if (readOnlyCase && ['/static/run.html','/static/viewer.html'].includes(url.pathname))
      url.searchParams.set('readonly','1');
  }
  return url;
}
export function caseNavigation(locale) {
  const district = document.querySelector('[data-parcel-link]');
  if (district && caseUnit) {
    const target = caseURL('/static/building.html');
    district.dataset.t = 'buildingRuns';
    target.searchParams.set('lang', locale);
    district.href = target.href;
    district.hidden = false;
  }
  const homeLinks = readOnlyCase ? 'a.brand,a[data-t="inputs"]' : 'a[href="/"]';
  if (caseUnit) document.querySelectorAll(homeLinks).forEach(a=>{
    if (readOnlyCase && a.dataset.t==='inputs') a.hidden=true;
    a.href=readOnlyCase ? '/parcel?lang='+locale : caseURL('/').href;
  });
}
