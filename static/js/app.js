// Back/forward must rebuild the whole shell when there is no history snapshot.
htmx.config.refreshOnHistoryMiss = true;

window.loadCharts = (() => {
  const url = document.currentScript.dataset.chartUrl;
  let loading;
  function load() {
    if (window.Chart) return Promise.resolve();
    if (!loading) {
      loading = new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = url;
        script.onload = resolve;
        script.onerror = () => {
          script.remove();
          loading = null;
          reject(new Error('Could not load charts'));
        };
        document.head.append(script);
      });
    }
    return loading;
  }

  // Warm only the static chart library, never user data or authenticated pages.
  let timer;
  function anticipate(event) {
    const link = event.target.closest('#sidebar-nav a[href="/"], #sidebar-nav a[href="/reports"]');
    if (!link || window.Chart || loading || navigator.connection?.saveData) return;
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (link.isConnected && link.matches(':hover, :focus-visible') && !document.hidden) {
        load().catch(() => {}); // A real visit retries.
      }
    }, 150);
  }
  document.addEventListener('pointerover', anticipate);
  document.addEventListener('focusin', anticipate);
  return load;
})();

document.addEventListener('htmx:configRequest', (event) => {
  const token = document.querySelector('meta[name="csrf-token"]').content;
  event.detail.headers['X-CSRF-Token'] = token;
});
