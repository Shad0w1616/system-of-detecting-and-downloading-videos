(() => {
  const menu = document.querySelector('.panel-menu');
  menu?.addEventListener('click', () => {
    menu.setAttribute('aria-expanded', String(document.body.classList.toggle('nav-open')));
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && document.body.classList.contains('nav-open')) {
      document.body.classList.remove('nav-open');
      menu.setAttribute('aria-expanded', 'false');
      menu.focus();
    }
  });
  const clock = document.querySelector('[data-clock]');
  document.querySelectorAll('[data-form-modal]').forEach(link => {
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      const dialog = document.createElement('dialog');
      dialog.className = 'form-modal';
      dialog.setAttribute('aria-label', 'Настройки сервера');
      const close = document.createElement('button');
      close.type = 'button'; close.className = 'secondary modal-close';
      close.textContent = '×'; close.setAttribute('aria-label', 'Закрыть');
      const frame = document.createElement('iframe');
      frame.title = 'Настройки сервера';
      const url = new URL(link.href); url.searchParams.set('modal', '1');
      frame.src = url.href;
      dialog.append(close, frame); document.body.append(dialog);
      bindFormDialog(dialog);
      dialog.addEventListener('close', () => dialog.remove(), {once: true});
      dialog.showModal();
    });
  });
  document.querySelectorAll('[data-modal-open]').forEach(button => {
    const dialog = document.getElementById(button.dataset.modalOpen);
    if (!dialog) return;
    button.addEventListener('click', () => dialog.showModal());
    bindFormDialog(dialog);
  });
  function bindFormDialog(dialog) {
    if (dialog.dataset.bound) return;
    dialog.dataset.bound = '1';
    dialog.querySelector('.modal-close')?.addEventListener('click', () => dialog.close());
    const frame = dialog.querySelector('iframe');
    if (frame) {
      const initialPath = new URL(frame.src, location.href).pathname;
      frame.addEventListener('load', () => {
        try {
          const current = new URL(frame.contentWindow.location.href);
          if (current.origin === location.origin && current.pathname !== initialPath) {
            dialog.close();
            location.reload();
          }
        } catch { /* Keep the modal open while its form is being validated. */ }
      });
    }
    dialog.addEventListener('click', event => {
      if (event.target !== dialog) return;
      const bounds = dialog.getBoundingClientRect();
      if (event.clientX < bounds.left || event.clientX > bounds.right ||
          event.clientY < bounds.top || event.clientY > bounds.bottom) dialog.close();
    });
  }
  function tick() {
    clock.textContent = new Date().toLocaleTimeString('ru-RU');
  }
  if (clock) {
    tick();
    setInterval(tick, 1000);
  }
  window.renderFarmIndicators = workers => {
    const agents = document.querySelector('[data-top-agents]');
    if (!agents) return;
    const active = workers.filter(worker => worker.online);
    const rx = active.map(w => w.metrics.network_rx_bytes_per_second).filter(Number.isFinite);
    agents.textContent = `Агенты ${active.length}/${workers.filter(w => w.enabled).length}`;
    document.querySelector('[data-top-network]').textContent = rx.length
      ? `↓ ${(rx.reduce((a, b) => a + b, 0) / 1048576).toFixed(2)} МБ/с` : '↓ —';
    const counter = document.querySelector('[data-nav-workers]');
    counter.textContent = workers.filter(w => w.enabled).length;
    counter.hidden = false;
  };
  if (document.querySelector('[data-top-agents]') && !document.querySelector('#farm-overview, #farm-monitor, #workers-refresh')) {
    async function refresh() {
      try {
        const response = await fetch('/api/workers', {cache: 'no-store'});
        if (response.ok) window.renderFarmIndicators((await response.json()).results);
      } catch {
        // Keep the last reading displayed while the coordinator reconnects.
      } finally {
        setTimeout(refresh, 10000);
      }
    }
    refresh();
  }
})();
