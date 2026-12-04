// A parcel tab keeps its own building even when another workspace is open.
const requested = new URLSearchParams(location.search).get('unit');
export const caseUnit = /^KB-\d{3}$/.test(requested || '') ? requested : null;
export function caseURL(path) {
  const url = new URL(path, location.origin);
  if (caseUnit && url.origin === location.origin) {
    url.searchParams.set('unit', caseUnit);
    if (url.pathname.startsWith('/api/')) url.searchParams.set('lang', document.documentElement.lang || 'en');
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
  if (caseUnit) document.querySelectorAll('a[href="/"]').forEach(a=>{a.href=caseURL('/').href;});
}
