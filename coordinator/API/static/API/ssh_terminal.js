(() => {
  window.mountLesDiagnostics = function (root, automatic = false) {
    const connect = root.querySelector('#ssh-connect');
    const disconnect = root.querySelector('#ssh-disconnect');
    const input = root.querySelector('#ssh-command');
    const send = root.querySelector('#ssh-send');
    const output = root.querySelector('#ssh-output');
    const status = root.querySelector('#ssh-status');
    let socket;
    const append = text => {
      output.textContent = (output.textContent + text + '\n').slice(-131072);
      output.scrollTop = output.scrollHeight;
    };
    function open() {
      if (location.protocol !== 'https:') {
        status.textContent = 'Для SSH откройте панель через HTTPS Caddy.';
        return;
      }
      if (connect) connect.disabled = true;
      status.textContent = 'Подключение…';
      socket = new WebSocket('wss://' + location.host + root.dataset.path);
      socket.onmessage = event => {
        const message = JSON.parse(event.data);
        append(message.text || '');
        if (message.exit_code !== undefined) append('Код завершения: ' + message.exit_code);
        if (message.type === 'ready') {
          status.textContent = 'SSH подключён';
          if (disconnect) disconnect.disabled = false;
        }
        input.disabled = send.disabled = message.type === 'closed';
        if (!input.disabled) input.focus();
      };
      socket.onclose = () => {
        status.textContent = 'Соединение закрыто. При ошибке проверьте ключи, роль и журнал серверов.';
        if (connect) connect.disabled = false;
        input.disabled = send.disabled = true;
        if (disconnect) disconnect.disabled = true;
      };
      socket.onerror = () => { status.textContent = 'Не удалось подключить SSH. Проверьте настройку терминала.'; };
    }
    if (connect) connect.onclick = open;
    if (disconnect) disconnect.onclick = () => socket?.close();
    root.querySelector('#ssh-form').onsubmit = event => {
      event.preventDefault();
      if (socket?.readyState !== WebSocket.OPEN) return;
      const command = input.value.trim();
      if (!command) return;
      append('$ ' + command);
      socket.send(JSON.stringify({command}));
      input.value = '';
      input.disabled = send.disabled = true;
    };
    if (automatic) open();
    return () => {
      const connection = socket;

      if (!connection || connection.readyState === WebSocket.CLOSED) return Promise.resolve();
      connection.onmessage = null;
      connection.onclose = null;
      return new Promise(resolve => {
        const fallback = setTimeout(resolve, 750);
        connection.addEventListener('close', () => { clearTimeout(fallback); resolve(); }, {once: true});
        connection.close(1000);
      });
    };
  };
  const root = document.getElementById('ssh-terminal');
  if (root) {
    const dispose = window.mountLesDiagnostics(root);
    if (dispose) window.addEventListener('pagehide', dispose, {once: true});
  }
})();
