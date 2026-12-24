(() => {
  const script = document.querySelector('script[data-traffic-token]');
  if (!script) return;
  let total = 0, last = performance.now();
  let visible = !document.hidden;
  function tick() {
    const now = performance.now();
    if (visible) total += Math.min(now-last, 60000);
    last = now;
  }
  function report() {
    const body = new FormData();
    body.set('token', script.dataset.trafficToken);
    body.set('seconds', String(Math.floor(total/1000)));
    body.set('csrfmiddlewaretoken', script.dataset.trafficCsrf);
    if (navigator.sendBeacon && navigator.sendBeacon('/site-analytics/engagement/', body)) return;
    fetch('/site-analytics/engagement/', {method:'POST', body, credentials:'same-origin', keepalive:true}).catch(()=>{});
  }
  const timer = setInterval(() => { tick(); if (visible) report(); }, 15000);
  document.addEventListener('visibilitychange', () => { tick(); visible = !document.hidden; report(); });
  window.addEventListener('pagehide', () => { tick(); report(); clearInterval(timer); });
})();
