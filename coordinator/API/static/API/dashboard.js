(() => {
  const list = document.getElementById('dashboard-jobs');
  const status = document.getElementById('dashboard-refresh');
  if (!list) return;
  const url = new URL(location.href);
  url.searchParams.set('fragment', '1');
  async function refresh() {
    try {
      if (list.contains(document.activeElement) || document.hidden) return;
      const response = await fetch(url, {cache: 'no-store'});
      if (!response.ok || response.redirected) throw new Error('Refresh failed');
      const html = await response.text();
      if (!list.contains(document.activeElement) && list.innerHTML.trim() !== html.trim()) list.innerHTML = html;
      status.textContent = 'Обновлено ' + new Date().toLocaleTimeString('ru-RU');
    } catch {
      status.textContent = 'Не удалось обновить задачи.';
    } finally { setTimeout(refresh, 5000); }
  }
  setTimeout(refresh, 5000);
})();
