(() => {
  const grid = document.querySelector('[data-gallery-grid]');
  if (grid) {
    const images = [...grid.querySelectorAll('img')];
    Promise.all(images.map(async image => {
      try { await image.decode(); }
      catch {
        image.hidden = true;
        image.parentElement.querySelector('[data-preview-placeholder]').hidden = false;
      }
    })).finally(() => {
      grid.style.visibility = 'visible';
      grid.setAttribute('aria-busy', 'false');
      document.querySelector('[data-gallery-loading]')?.remove();
    });
  }
  const dialog = document.getElementById('gallery-player');
  if (!dialog?.showModal) return;
  const player = dialog.querySelector('video');
  const previous = dialog.querySelector('[data-gallery-prev]');
  const next = dialog.querySelector('[data-gallery-next]');
  const sort = document.getElementById('gallery-sort');
  sort?.addEventListener('change', () => sort.form.requestSubmit());
  const playable = () => [...document.querySelectorAll('.video-tile[data-state="available"]')];
  let current;
  function show(card) {
    const cover = card.querySelector('[data-library-preview]');
    current = card;
    player.src = cover.querySelector('img').dataset.previewSource;
    dialog.querySelector('h2').textContent = card.querySelector('h2').textContent.trim();
    dialog.querySelector('[data-gallery-details]').href = cover.href;
    previous.disabled = playable().indexOf(card) <= 0;
    next.disabled = playable().indexOf(card) >= playable().length - 1;
    if (!dialog.open) dialog.showModal();
  }
  document.querySelectorAll('.video-tile').forEach(card => {
    card.querySelector('[data-library-preview]').addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || card.dataset.state !== 'available') return;
      event.preventDefault();
      show(card);
    });
  });
  function navigate(offset) {
    const list = playable();
    const card = list[list.indexOf(current) + offset];
    if (card) show(card);
  }
  previous.addEventListener('click', () => navigate(-1));
  next.addEventListener('click', () => navigate(1));
  dialog.addEventListener('close', () => {
    player.removeAttribute('src');
    player.load();
  });
})();
