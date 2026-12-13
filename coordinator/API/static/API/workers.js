(function () {
const statusLine = document.getElementById('workers-refresh');
const bytes = value => value == null ? '—' : (value / 1073741824).toFixed(1) + ' ГБ';
const fileBytes = value => {
  if (value == null) return '—';
  if (value < 1024) return value + ' байт';
  if (value < 1048576) return (value / 1024).toFixed(1) + ' КБ';
  if (value < 1073741824) return (value / 1048576).toFixed(1) + ' МБ';
  return (value / 1073741824).toFixed(2) + ' ГБ';
};
const rate = value => value == null ? '—' : (value / 1048576).toFixed(2) + ' МБ/с';
const memoryUsage = metrics => metrics.ram_total_bytes && metrics.ram_used_bytes != null
  ? 100 * metrics.ram_used_bytes / metrics.ram_total_bytes : null;
function renderDeployment(row, deployment) {
  const panel = row.querySelector('[data-deployment]');
  if (!panel || !deployment) return;
  panel.hidden = false;
  const count = deployment.total ? ` · ${deployment.done}/${deployment.total} задач` : '';
  const step = deployment.step && deployment.status === 'running' ? ` · ${deployment.step}` : '';
  const text = `${deployment.action} · ${deployment.label}${count}${step}`;
  const status = panel.querySelector('[data-field="deployment-status"]');
  if (status.textContent !== text) status.textContent = text;
  const bar = panel.querySelector('progress');
  bar.hidden = !deployment.total;
  bar.max = deployment.total || 1;
  bar.value = deployment.done;
  const output = panel.querySelector('[data-deployment-output]');
  output.hidden = !deployment.output;
  output.querySelector('pre').textContent = deployment.output;
}
window.renderWorkerCards = data => {
  let refreshDelay = 5000;
  for (const worker of data.results) {
    const row = document.querySelector(`article[data-worker="${worker.id}"]`);
    if (!row) continue;
    const set = (key, text) => {
      const field = row.querySelector(`[data-field="${key}"]`);
      if (field) field.textContent = text;
    };
    set('online', !worker.enabled ? 'Отключён' : worker.online ? 'Онлайн' : 'Не в сети');
    row.querySelector('[data-field="online"]').dataset.status = !worker.enabled ? '' : worker.online ? 'online' : 'offline';
    set('version', worker.version || 'Версия неизвестна');
    const m = worker.metrics;
    set('cpu-spec', (m.cpu_count ?? '—') + ' vCPU');
    set('ram-spec', bytes(m.ram_total_bytes) + ' RAM');
    set('disk-spec', bytes(m.disk_total_bytes) + ' диск');
    const diskUsage = worker.free_bytes != null && m.disk_total_bytes > 0
      ? 100 * (m.disk_total_bytes - worker.free_bytes) / m.disk_total_bytes : null;
    for (const [name, value] of [['cpu', m.cpu_percent], ['ram', memoryUsage(m)], ['disk', diskUsage]]) {
      const indicator = row.querySelector(`[data-load="${name}"]`);
      const bar = indicator.querySelector('progress');
      bar.value = Number.isFinite(value) ? Math.min(100, Math.max(0, value)) : 0;
      indicator.lastElementChild.textContent = Number.isFinite(value) ? Math.round(bar.value) + '%' : '—';
    }
    renderDeployment(row, worker.deployment);
    if (['queued', 'running'].includes(worker.deployment?.status)) refreshDelay = 1000;
    set('occupied', diskUsage == null ? '— занято' : bytes(Math.max(0, m.disk_total_bytes - worker.free_bytes)) + ' занято');
    set('disk', `${bytes(worker.free_bytes)} свободно / ${bytes(m.disk_total_bytes)} всего · резерв ${worker.reserve_gib} ГБ`);
    set('capacity', `Настройка ${worker.threads || 'из задания'} · предел агента ${m.max_parallel || '—'}`);
    set('warning', worker.warning || '');
    set('heartbeat', worker.last_heartbeat_at ? new Date(worker.last_heartbeat_at).toLocaleString() : 'Heartbeat ещё не получен');
    const block = worker.current_block;
    set('block', block ? `Задание #${block.job_id}: ${block.range_start}–${block.range_end}` : 'Нет активного блока');
    const materials = row.querySelector('[data-field="materials"]');
    materials?.replaceChildren();
    for (const operation of materials ? worker.current_operations : []) {
      const item = document.createElement('div'); item.className = 'activity-row';
      const heading = document.createElement('strong'); heading.textContent = `ID ${operation.external_id}${operation.title ? ' · ' + operation.title : ''}`;
      const detail = document.createElement('small');
      const sizes = operation.assembled_bytes == null ? `на диске с кэшем: ${fileBytes(operation.bytes)}` : `MP4 собрано: ${fileBytes(operation.assembled_bytes)} · сегменты в кэше: ${fileBytes(operation.cached_bytes)}`;
      detail.textContent = `${operation.status} · ${sizes} · полный размер неизвестен${operation.bytes_per_second == null ? '' : ' · прирост сохранённого объёма: ' + rate(operation.bytes_per_second)}`;
      item.append(heading, document.createElement('br'), detail); materials.append(item);
    }
    set('operations', `Проверок: ${m.active_checks ?? '—'} · загрузок: ${m.active_downloads ?? '—'} · очередь: ${m.download_queue_size ?? '—'} · ожидание: ${m.oldest_download_wait_seconds == null ? '—' : Math.round(m.oldest_download_wait_seconds) + ' с'}`);
    set('http', `HTTP: ${m.http_requests_total ?? '—'} · запросов/с: ${m.http_requests_per_second ?? '—'} · повторы: ${m.retries_total ?? '—'} · ошибки: ${m.final_errors_total ?? '—'} · TCP ВМ: ${m.tcp_established ?? '—'}`);
    set('statuses', Object.entries(m.http_status_counts || {}).map(([code, count]) => `${code}: ${count}`).join(' · ') || 'Нет счётчиков HTTP');
    set('timing', `Проверка ${m.check_average_seconds == null ? '—' : m.check_average_seconds.toFixed(2) + ' с'} · загрузка ${m.download_average_seconds == null ? '—' : m.download_average_seconds.toFixed(2) + ' с'}`);
    set('resources', worker.online ? `Подкачка ${bytes(m.swap_used_bytes)} · load ${m.load_average ?? '—'} · открытых файлов ${m.open_files ?? '—'} · время работы ${m.uptime_seconds == null ? '—' : Math.round(m.uptime_seconds) + ' с'}` : 'Нет свежих метрик');
  }
  return refreshDelay;
};
async function updateWorkers() {
  let refreshDelay = 5000;
  try {
    const response = await fetch('/api/workers?panel=1', {headers: {Accept: 'application/json'}, cache: 'no-store'});
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const data = await response.json();
    window.renderFarmIndicators?.(data.results);
    refreshDelay = window.renderWorkerCards(data);
    statusLine.textContent = 'Обновлено ' + new Date().toLocaleTimeString();
  } catch {
    statusLine.textContent = 'Нет связи с координатором. Показаны последние данные.';
  } finally { setTimeout(updateWorkers, refreshDelay); }
}
if (statusLine) updateWorkers();
for (const opener of document.querySelectorAll('[data-worker-open]')) {
  const card = opener.closest('article');
  const drawer = card.querySelector('dialog');
  card.addEventListener('click', event => {
    const setup = event.target.closest('[data-worker-setup]');
    if (setup) {
      if (!drawer.open) drawer.showModal();
      const panel = drawer.querySelector('[data-worker-setup-panel]');
      const submit = panel.querySelector('[data-worker-setup-submit]');
      submit.form.action = setup.dataset.workerSetup;
      submit.textContent = setup.getAttribute('aria-label');
      panel.open = true;
      panel.querySelector('input[name="host_key"]').focus();
      return;
    }
    const control = event.target.closest('button, a, form, dialog');
    if (!drawer.open && (!control || control === opener)) drawer.showModal();
  });
  drawer.addEventListener('click', event => {
    if (event.target !== drawer) return;
    const rect = drawer.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) drawer.close();
  });
}
})();
