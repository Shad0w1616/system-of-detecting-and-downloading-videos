(() => {
  const root = document.querySelector('#farm-overview, #farm-monitor');
  if (!root) return;
  const overview = root.id === 'farm-overview';
  const selectWindow = root.querySelector('[data-monitor-window]');
  const pause = root.querySelector('[data-monitor-pause]');
  const status = root.querySelector('[data-farm-status]');
  const buttons = [...root.querySelectorAll('[data-monitor-worker]')];
  const terminal = root.querySelector('[data-terminal-worker]');
  const units = 1048576;
  const ratio = (used, total) => Number.isFinite(used) && total > 0 ? 100 * used / total : null;
  const disk = m => Number.isFinite(m.disk_read_bytes_per_second) && Number.isFinite(m.disk_write_bytes_per_second)
    ? (m.disk_read_bytes_per_second + m.disk_write_bytes_per_second) / units : null;
  const asRate = value => Number.isFinite(value) ? value / units : null;
  const charts = {
    cpu: {series: [m => m.cpu_percent], colors: ['#22d3ee'], max: 100, unit: '%'},
    memory: {series: [m => ratio(m.ram_used_bytes, m.ram_total_bytes)], colors: ['#a78bfa'], max: 100, unit: '%'},
    disk: {series: [disk], colors: ['#fbbf24'], unit: ' МБ/с'},
    network: {series: [m => asRate(m.network_rx_bytes_per_second), m => asRate(m.network_tx_bytes_per_second)],
      colors: ['#34d399', '#f472b6'], unit: ' МБ/с'},
  };
  let selected = buttons.some(b => b.dataset.monitorWorker === new URLSearchParams(location.search).get('worker'))
    ? new URLSearchParams(location.search).get('worker') : '';
  let frozen = false;
  let latest;
  let lastEvent;
  let audio;
  let sound = false;
  function choose(id) {
    selected = id;
    buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.monitorWorker === id)));
    if (terminal && id) {
      const option = [...terminal.options].find(option => option.dataset.worker === id);
      if (option) terminal.value = option.value;
    }
    if (latest) renderWorkers(latest);
  }
  buttons.forEach(button => button.addEventListener('click', () => choose(button.dataset.monitorWorker)));
  choose(selected);
  pause?.addEventListener('click', () => {
    frozen = !frozen;
    pause.setAttribute('aria-pressed', String(frozen));
    pause.textContent = frozen ? 'Продолжить' : 'Пауза';
    status.textContent = frozen ? 'Графики на паузе.' : '';
    if (!frozen) refresh();
  });
  const terminalButton = root.querySelector('[data-terminal-open]');
  const terminalHost = root.querySelector('[data-terminal-host]');
  let disposeTerminal;
  async function openTerminal() {
    if (!terminal.value) { terminal.focus(); return; }
    const option = terminal.selectedOptions[0];
    terminalButton.disabled = true;
    try {
      await disposeTerminal?.();
      const shell = option.dataset.shell === '1';
      const template = root.querySelector(shell ? '[data-terminal-shell]' : '[data-terminal-diagnostics]');
      const pane = template.content.firstElementChild.cloneNode(true);
      pane.dataset.path = option.value;
      terminalHost.replaceChildren(pane);
      const mount = shell ? window.mountLesShell : window.mountLesDiagnostics;
      disposeTerminal = mount(pane, true);
    } finally {
      terminalButton.disabled = false;
    }
  }
  terminalButton?.addEventListener('click', openTerminal);
  if (terminalButton && terminal.value && new URLSearchParams(location.search).get('terminal') === '1') openTerminal();
  window.addEventListener('pagehide', () => { disposeTerminal?.(); disposeTerminal = null; });
  const soundButton = document.querySelector('[data-overview-sound]');
  soundButton?.addEventListener('click', async () => {
    if (sound) sound = false;
    else if (window.AudioContext) {
      audio ??= new AudioContext();
      await audio.resume();
      sound = true;
    }
    soundButton.setAttribute('aria-pressed', String(sound));
  });
  function beep() {
    const oscillator = audio.createOscillator(), gain = audio.createGain();
    oscillator.frequency.value = 620;
    gain.gain.setValueAtTime(.08, audio.currentTime);
    gain.gain.exponentialRampToValueAtTime(.001, audio.currentTime + .17);
    oscillator.connect(gain).connect(audio.destination);
    oscillator.start();
    oscillator.stop(audio.currentTime + .18);
  }
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  const time = stamp => new Date(stamp).toLocaleTimeString('ru-RU');
  const number = value => value.toLocaleString('ru-RU', {maximumFractionDigits: 2});
  const bytes = value => value >= 1073741824 ? number(value / 1073741824) + ' ГБ' : number(value / units) + ' МБ';
  function renderOverview(data) {
    for (const key of ['files', 'bytes', 'running']) {
      root.querySelector(`[data-stat="${key}"]`).textContent = key === 'bytes' ? bytes(data[key]) : number(data[key]);
    }
    if (sound && lastEvent != null && data.events.some(e => e.id > lastEvent && ['WARNING', 'ERROR'].includes(e.level))) beep();
    if (data.events.length) lastEvent = data.events[0].id;
    const items = data.events.map(event => {
      const entry = el('a', null, 'farm-event');
      entry.href = `/jobs/${event.job_id}/history/`;
      entry.dataset.level = event.level;
      entry.append(el('i'), el('span', `${event.job} · ${event.message}`), el('time', time(event.at)));
      return entry;
    });
    root.querySelector('[data-event-feed]').replaceChildren(...(items.length ? items : [el('p', 'Событий пока нет.', 'muted')]));
  }
  function timeline(workers, extract, average) {
    const buckets = new Map();
    for (const worker of workers) {
      const series = new Map();
      for (const sample of worker.history) {
        const stamp = Math.floor(Date.parse(sample.at) / 5000) * 5000;
        const value = extract(sample.metrics);
        if (Number.isFinite(value)) series.set(stamp, value);
      }
      for (const [stamp, value] of series) {
        const entry = buckets.get(stamp) || {sum: 0, count: 0};
        entry.sum += value;
        entry.count += 1;
        buckets.set(stamp, entry);
      }
    }
    return [...buckets].sort((a, b) => a[0] - b[0])
      .map(([stamp, value]) => [stamp, average ? value.sum / value.count : value.sum]);
  }
  function draw(canvas, series, config, now, seconds, spark = false) {
    const dpr = devicePixelRatio || 1;
    const width = canvas.clientWidth, height = canvas.clientHeight;
    if (!width || !height) return;
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);
    const left = spark ? 2 : 43, right = width - 5, top = 7, bottom = height - (spark ? 4 : 20);
    const max = config.max || Math.max(1, ...series.flatMap(points => points.map(point => point[1])));
    if (!spark) {
      ctx.font = '10px monospace';
      ctx.strokeStyle = '#24334f';
      ctx.fillStyle = '#8f9ab8';
      for (let line = 0; line < 5; line++) {
        const y = top + (bottom - top) * line / 4;
        ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(right, y); ctx.stroke();
        ctx.fillText(number(max * (1 - line / 4)), 0, y + 3, 39);
      }
      ctx.fillText(time(now - seconds * 1000), left, height - 3);
      ctx.textAlign = 'right';
      ctx.fillText(time(now), right, height - 3);
    }
    const plotted = [];
    series.forEach((points, index) => {
      ctx.strokeStyle = config.colors[index];
      ctx.fillStyle = config.colors[index];
      ctx.lineWidth = 2;
      let previous;
      ctx.beginPath();
      for (const [stamp, value] of points) {
        const age = now - stamp;
        if (age < 0 || age > seconds * 1000) continue;
        const x = right - age / (seconds * 1000) * (right - left);
        const y = bottom - Math.min(1, value / max) * (bottom - top);
        if (previous != null && stamp - previous <= 20000) ctx.lineTo(x, y);
        else ctx.moveTo(x, y);
        plotted.push({x, y, stamp, value, label: config.max ? '%' : config.unit.trim(), color: config.colors[index]});
        previous = stamp;
      }
      ctx.stroke();
    });
    for (const point of plotted) {
      ctx.fillStyle = point.color;
      ctx.beginPath();
      ctx.arc(point.x, point.y, 3, 0, Math.PI * 2);
      ctx.fill();
    }
    canvas._plottedPoints = plotted;
    if (!spark && !canvas._tooltipBound) {
      canvas._tooltipBound = true;
      canvas.addEventListener('pointermove', event => {
        const bounds = canvas.getBoundingClientRect();
        const x = (event.clientX - bounds.left) * canvas.width / bounds.width / dpr;
        const y = (event.clientY - bounds.top) * canvas.height / bounds.height / dpr;
        let nearest = null, distance = 9;
        for (const point of canvas._plottedPoints || []) {
          const current = Math.hypot(point.x - x, point.y - y);
          if (current < distance) { distance = current; nearest = point; }
        }
        let tooltip = canvas.parentElement.querySelector('.chart-point-tooltip');
        if (!tooltip) {
          tooltip = document.createElement('span');
          tooltip.className = 'chart-point-tooltip';
          tooltip.setAttribute('role', 'status');
          canvas.parentElement.append(tooltip);
        }
        if (!nearest) { tooltip.hidden = true; return; }
        tooltip.hidden = false;
        tooltip.textContent = [time(nearest.stamp), number(nearest.value), nearest.label].join(' · ');
        tooltip.style.left = Math.max(4, Math.min(bounds.width - 210, event.clientX - bounds.left + 10)) + 'px';
        tooltip.style.top = Math.max(4, event.clientY - bounds.top - 30) + 'px';
        tooltip.style.setProperty('--point-color', nearest.color);
      });
      canvas.addEventListener('pointerleave', () => {
        const tooltip = canvas.parentElement.querySelector('.chart-point-tooltip');
        if (tooltip) tooltip.hidden = true;
      });
    }
  }
  function renderWorkers(data) {
    const all = data.results.filter(worker => worker.enabled);
    const visible = selected ? all.filter(worker => String(worker.id) === selected) : all;
    window.renderFarmIndicators?.(data.results);
    const seconds = Number(selectWindow?.value || 300);
    const now = Date.parse(data.sampled_at);
    for (const node of root.querySelectorAll('[data-chart], [data-spark]')) {
      const key = node.dataset.chart || node.dataset.spark;
      const config = charts[key];
      const series = config.series.map(extract => timeline(visible, extract, Boolean(config.max)));
      draw(node, series, config, now, seconds, Boolean(node.dataset.spark));
      const current = root.querySelector(`[data-current="${key}"]`);
      const note = root.querySelector(`[data-chart-note="${key}"]`);
      if (current) {
        const values = visible.filter(w => w.online).map(w => config.series[0](w.metrics)).filter(Number.isFinite);
        current.textContent = values.length ? number(values.reduce((a, b) => a + b, 0) / (config.max ? values.length : 1)) + config.unit : '—';
      }
      if (note) note.textContent = series.some(points => points.some(([stamp]) => now - stamp <= seconds * 1000))
        ? (config.max ? '%' : 'МБ/с') : 'Нет измерений за этот период.';
    }
    const pool = root.querySelector('[data-agent-pool]');
    if (pool) {
      root.querySelector('[data-stat="agents"]').textContent = `${all.filter(w => w.online).length} / ${all.length}`;
      window.renderWorkerCards?.(data);
    }
    const jobs = root.querySelector('[data-monitor-jobs]');
    if (jobs) {
      const active = new Map();
      for (const worker of visible) {
        if (worker.current_block) {
          const id = worker.current_block.job_id;
          active.set(id, [...(active.get(id) || []), worker.name]);
        }
      }
      const links = [...active].map(([id, names]) => {
        const link = el('a', `Задача #${id} · ${names.join(', ')}`, 'farm-event');
        link.href = `/jobs/${id}/`;
        return link;
      });
      jobs.replaceChildren(...(links.length ? links : [el('p', 'Нет активных блоков.', 'muted')]));
    }
  }
  async function get(url) {
    const response = await fetch(url, {cache: 'no-store'});
    if (!response.ok) throw new Error('HTTP ' + response.status);
    return response.json();
  }
  let fetching = false;
  async function refresh() {
    if (frozen || fetching) return;
    fetching = true;
    try {
      const workerUrl = root.dataset.workersUrl;
      const [summary, workers] = await Promise.all([
        root.dataset.url ? get(root.dataset.url) : null,
        workerUrl ? get(workerUrl + '&window=' + (selectWindow?.value || '300')) : null,
      ]);
      if (frozen) return;
      if (summary) renderOverview(summary);
      if (workers) { latest = workers; renderWorkers(workers); }
      status.textContent = 'Обновлено ' + time(Date.now());
    } catch {
      if (!frozen) status.textContent = 'Не удалось обновить данные.';
    } finally { fetching = false; }
  }
  selectWindow?.addEventListener('change', () => { if (latest) renderWorkers(latest); refresh(); });
  window.addEventListener('resize', () => { if (latest) renderWorkers(latest); });
  refresh();
  setInterval(refresh, 5000);
})();
