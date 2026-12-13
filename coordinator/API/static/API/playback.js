(() => {
  const rows = [...document.querySelectorAll('[data-video-check]')];
  const toggle = document.getElementById('show-unavailable-videos');
  const summary = document.getElementById('video-check-summary');
  async function createPreview(player) {
    if (player.dataset.previewStarted) return;
    player.dataset.previewStarted = '1';
    const image = player.tagName === 'IMG';
    let complete;
    const completion = new Promise(resolve => { complete = resolve; });
    // A separate decoder must never seek, reload or replace the playable video.
    const decoder = document.createElement('video');
    decoder.muted = true;
    decoder.playsInline = true;
    decoder.preload = 'metadata';
    let finished = false;
    const retryCount = Number(player.dataset.previewRetries || 0);
    const release = (retryable = false) => {
      if (finished) return;
      finished = true;
      clearTimeout(timeout);
      decoder.removeAttribute('src');
      decoder.load();
      if (image) {
        const placeholder = player.parentElement.querySelector('[data-preview-placeholder]');
        if (placeholder) {
          placeholder.hidden = !!player.getAttribute('src');
          if (!placeholder.hidden) placeholder.textContent = 'Превью недоступно';
        }
      }
      complete();
      if (image && retryable && retryCount < 1) {
        player.dataset.previewRetries = String(retryCount + 1);
        player.dataset.previewQueued = '';
        const container = player.parentElement;
        setTimeout(() => enqueuePreview(container), 1200);
      }
    };
    // Storage may be on another VM or a shared disk. Give the first range
    // request enough time, while keeping failures bounded.
    const timeout = setTimeout(() => release(true), 15000);
    decoder.addEventListener('error', () => release(true), {once: true});
    decoder.addEventListener('loadedmetadata', () => {
      if (finished) return;
      if (!Number.isFinite(decoder.duration) || decoder.duration <= 0) { release(); return; }
      if (image) {
        const label = player.parentElement.querySelector('[data-duration]');
        if (label) {
          const duration = Math.floor(decoder.duration);
          label.textContent = Math.floor(duration / 60) + ':' + String(duration % 60).padStart(2, '0');
          label.hidden = false;
        }
      }
      decoder.currentTime = Math.min(0.5, decoder.duration / 2);
    }, {once: true});
    decoder.addEventListener('seeked', () => {
      try {
        if (finished || !decoder.videoWidth || (!image && (!player.paused || player.currentTime > 0))) return;
        const canvas = document.createElement('canvas');
        canvas.width = Math.min(decoder.videoWidth, image ? 320 : 960);
        canvas.height = Math.round(canvas.width * decoder.videoHeight / decoder.videoWidth);
        canvas.getContext('2d').drawImage(decoder, 0, 0, canvas.width, canvas.height);
        const frame = canvas.toDataURL('image/jpeg', 0.8);
        if (image) { player.src = frame; player.hidden = false; }
        else player.poster = frame;
      } catch (_) { /* Playback remains available when a preview cannot be decoded. */ }
      finally { release(); }
    }, {once: true});
    decoder.src = player.dataset.previewSource;
    decoder.load();
    if (!image) player.addEventListener('play', release, {once: true});
    window.addEventListener('pagehide', () => release(), {once: true});
    return completion;
  }
  const previewQueue = [];
  // The agent playback service accepts four concurrent streams. Reserve two
  // slots for availability checks and keep two for thumbnail decoders.
  const previewLimit = 2;
  let previewsRunning = 0;
  function drainPreviews() {
    while (previewsRunning < previewLimit && previewQueue.length) {
      previewsRunning++;
      createPreview(previewQueue.shift()).finally(() => {
        previewsRunning--;
        drainPreviews();
      });
    }
  }
  function enqueuePreview(container) {
    const image = container.querySelector('img');
    if (image.dataset.previewQueued) return;
    image.dataset.previewQueued = '1';
    const placeholder = container.querySelector('[data-preview-placeholder]');
    if (placeholder) placeholder.textContent = 'Загружаем превью…';
    previewQueue.push(image);
    drainPreviews();
  }
  function refresh() {
    const count = state => rows.filter(row => row.dataset.state === state).length;
    const pending = rows.filter(row => !row.dataset.state).length;
    const unverified = count('unconfigured') + count('unreachable');
    rows.forEach(row => {
      const state = row.dataset.state;
      // Keep unchecked rows visible during the first storage check so the
      // gallery never appears empty while slow VMs are being queried.
      row.hidden = !!state && state !== 'available' && !(toggle?.checked);
    });
    if (summary) {
      summary.textContent = `Доступно ${count('available')} · отсутствует ${count('missing')} · не удалось проверить ${unverified} · проверяется ${pending}`;
    }
  }
  if (toggle) toggle.addEventListener('change', refresh);
  const queue = [...rows];
  async function run() {
    while (queue.length) {
      const row = queue.shift();
      let result;
      try {
        const response = await fetch(row.dataset.videoCheck, {credentials: 'same-origin', cache: 'no-store'});
        if (!response.ok || response.redirected) throw new Error('Unavailable');
        result = await response.json();
      } catch (_) {
        result = {state: 'unreachable', message: 'Не удалось проверить файл. Проверьте соединение и вход в панель, затем обновите страницу.'};
      }
      row.dataset.state = result.state;
      row.querySelector('[data-video-message]').textContent = result.message;
      row.querySelectorAll('[data-watch-link], video, [data-player-control]').forEach(element => { element.hidden = result.state !== 'available'; });
      const preview = row.querySelector('video[data-preview-source]');
      if (preview && result.state === 'available') createPreview(preview);
      const thumbnail = row.querySelector('[data-library-preview]');
      if (thumbnail && result.state === 'available') {
        enqueuePreview(thumbnail);
      }
      refresh();
    }
  }
  // Bound concurrency: an unavailable VM must not occupy all coordinator threads.
  // Leave capacity on the agent for the two thumbnail streams below.
  for (let index = 0; index < Math.min(2, rows.length); index++) run();
  refresh();
  const player = document.getElementById('downloaded-video');
  if (player) player.addEventListener('error', () => {
    document.getElementById('player-message').textContent = 'Ошибка воспроизведения: файл мог стать недоступным или браузер не поддерживает кодек. Обновите страницу для проверки либо скачайте файл для внешнего плеера.';
  });
})();
