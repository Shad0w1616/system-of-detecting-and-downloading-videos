const config = document.getElementById('job-config');
const refreshStatus = document.getElementById('refresh-status');
const originalStatus = refreshStatus.innerHTML;
async function refresh() {
  try {
    const response = await fetch(config.dataset.url, {headers: {'Accept': 'application/json'}});
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const job = await response.json();
    const activity = document.getElementById('activity-list');
    const labels = {checking: 'Проверка страницы', found: 'Найдено', rate_limited: 'Ограничение запросов', download_queued: 'Ожидание загрузки', downloading: 'Скачивание', verifying: 'Проверка файла', retry_wait: 'Ожидание повтора'};
    activity.replaceChildren();
    for (const entry of job.activity || []) {
      const row = document.createElement('p');
      const speed = entry.bytes_per_second == null ? 'прирост сохранённого объёма —' : `прирост сохранённого объёма: ${(entry.bytes_per_second / 1048576).toFixed(2)} МБ/с`;
      const sizes = entry.assembled_bytes == null ? `на диске с кэшем: ${(entry.bytes / 1048576).toFixed(1)} МБ` : `MP4 собрано: ${(entry.assembled_bytes / 1048576).toFixed(1)} МБ · сегменты в кэше: ${(entry.cached_bytes / 1048576).toFixed(1)} МБ`;
      row.textContent = `ID ${entry.external_id} · сервер #${entry.worker_id} · ${labels[entry.status] || entry.status} · ${sizes} · ${speed} · попытка ${entry.attempt}`;
      row.title = 'После сбоя MP4 собирается заново. Кэш и MP4 не суммируются как прогресс. Сегменты без подтверждения версии источника могут скачиваться повторно. Нулевой прирост кэша не означает остановку записи MP4.';
      activity.appendChild(row);
    }
    if (!activity.childNodes.length) activity.textContent = 'Нет свежих отчётов об активных операциях.';
    refreshStatus.innerHTML = originalStatus;
    if (document.getElementById('job-status').dataset.status !== job.status) { location.reload(); return; }
    document.getElementById('bytes-total').textContent = (job.downloaded_bytes / 1048576).toFixed(1) + ' МБ';
    document.getElementById('ids-speed').textContent = job.average_ids_per_second;
    document.getElementById('active-count').textContent = job.active_operations;
    document.getElementById('live-summary').textContent = `Последняя минута: ${job.current_ids_per_second} ID/с · прирост сохранённого объёма: ${(job.current_download_bytes_per_second / 1048576).toFixed(2)} МБ/с · средняя загрузка: ${(job.average_bytes_per_second / 1048576).toFixed(2)} МБ/с · проверок: ${job.active_checks} · загрузок: ${job.active_downloads} · доступных серверов: ${job.available_workers} · найдено в сохранённых результатах: ${job.found_materials}`;
    document.getElementById('eta').textContent = job.eta_seconds === null ? '—' : Math.ceil(job.eta_seconds / 60) + ' мин';
    const warnings = document.getElementById('job-warnings');
    warnings.replaceChildren();
    for (const warning of job.warnings) {
      const notice = document.createElement('p');
      notice.className = 'notice warning';
      notice.textContent = warning;
      warnings.appendChild(notice);
    }
    document.getElementById('processed').textContent = job.processed_ids;
    document.getElementById('downloaded').textContent = job.completed_downloads;
    document.getElementById('failed').textContent = job.failed_ids;
    const progress = document.getElementById('progress');
    if (progress) progress.value = job.processed_ids;
  } catch (error) {
    document.getElementById('refresh-status').textContent = 'Не удалось обновить данные. Повтор через 5 секунд.';
  } finally { setTimeout(refresh, 5000); }
}
refresh();
