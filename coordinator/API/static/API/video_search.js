(() => {
  const input = document.getElementById('video-query');
  const list = document.getElementById('video-suggestions');
  if (!input || !list) return;
  let timer, pending, version = 0;
  const clear = () => {
    list.replaceChildren();
    list.hidden = true;
    input.setAttribute('aria-expanded', 'false');
  };
  const dismiss = () => {
    version++;
    clearTimeout(timer);
    pending?.abort();
    clear();
  };
  input.addEventListener('input', () => {
    dismiss();
    const query = input.value.trim();
    if (!query) return;
    const current = version;
    timer = setTimeout(async () => {
      pending = new AbortController();
      try {
        const url = new URL(input.dataset.suggestionsUrl, location.origin);
        url.searchParams.set('q', query);
        const response = await fetch(url, {signal: pending.signal, credentials: 'same-origin'});
        if (!response.ok) return;
        const data = await response.json();
        if (current !== version) return;
        for (const video of data.results) {
          const row = document.createElement('li');
          const button = document.createElement('button');
          button.type = 'button';
          button.className = 'secondary';
          button.textContent = `${video.title} · ID ${video.id}`;
          button.addEventListener('click', () => {
            input.value = video.id;
            dismiss();
            input.form.requestSubmit();
          });
          row.append(button);
          list.append(row);
        }
        list.hidden = !list.children.length;
        input.setAttribute('aria-expanded', String(!list.hidden));
      } catch (_) {
        // A failed suggestion request must not disable the ordinary search form.
      }
    }, 200);
  });
  input.form.addEventListener('keydown', event => {
    if (event.key === 'Escape') { dismiss(); input.focus(); }
    if (!['ArrowDown', 'ArrowUp'].includes(event.key) || list.hidden) return;
    const buttons = [...list.querySelectorAll('button')];
    const index = buttons.indexOf(document.activeElement);
    const next = event.key === 'ArrowDown' ? index + 1 : index < 0 ? buttons.length - 1 : index - 1;
    event.preventDefault();
    if (next < 0) input.focus();
    else buttons[Math.min(next, buttons.length - 1)].focus();
  });
  document.addEventListener('click', event => {
    if (!input.form.contains(event.target)) dismiss();
  });
  input.form.addEventListener('submit', dismiss);
})();
