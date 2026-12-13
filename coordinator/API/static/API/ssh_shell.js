(() => {
  window.mountLesShell = function (root, automatic = false) {
    const screen = root.querySelector('#shell-screen');
    const connect = root.querySelector('#shell-connect');
    const disconnect = root.querySelector('#shell-disconnect');
    const status = root.querySelector('#shell-status');
    if (!window.Terminal || !window.FitAddon) {
      status.textContent = 'Не загрузились файлы терминала. Обновите страницу.';
      if (connect) connect.disabled = true;
      return;
    }
    const terminal = new window.Terminal({fontSize: 14, scrollback: 1000,
      cursorBlink: true, disableStdin: true, theme: {background: '#0c141c'}});
    const fit = new window.FitAddon.FitAddon();
    const encoder = new TextEncoder();
    let socket, ready = false;
    terminal.loadAddon(fit);
    terminal.open(screen);
    // Remote terminal output must not trigger clipboard access.
    terminal.parser.registerOscHandler(52, () => true);
    const resize = () => {
      if (ready && socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({
        type: 'resize', cols: Math.min(500, terminal.cols), rows: Math.min(200, terminal.rows),
      }));
    };
    const observer = new ResizeObserver(() => fit.fit());
    observer.observe(screen);
    terminal.onResize(resize);
    function sendBytes(bytes) {
      if (!ready || socket?.readyState !== WebSocket.OPEN) return;
      if (socket.bufferedAmount + bytes.length > 65536) {
        status.textContent = 'Слишком много данных во входном буфере. Повторите ввод небольшими частями.';
        return;
      }
      for (let i = 0; i < bytes.length; i += 8192) socket.send(bytes.subarray(i, i + 8192));
    }
    terminal.onData(input => sendBytes(encoder.encode(input)));
    terminal.onBinary(input => sendBytes(Uint8Array.from(input, char => char.charCodeAt(0))));
    function open() {
      if (location.protocol !== 'https:') { status.textContent = 'Откройте панель по HTTPS.'; return; }
      if (connect) connect.disabled = true;
      if (disconnect) disconnect.disabled = false;
      status.textContent = 'Подключение…';
      terminal.reset();
      const connection = new WebSocket('wss://' + location.host + root.dataset.path);
      socket = connection;
      connection.binaryType = 'arraybuffer';
      let reason;
      connection.onmessage = event => {
        if (typeof event.data !== 'string') {
          terminal.write(new Uint8Array(event.data), () => {
            if (connection.readyState === WebSocket.OPEN) connection.send('{"type":"ack"}');
          });
          return;
        }
        const message = JSON.parse(event.data);
        if (message.type === 'ready' && message.mode === 'shell') {
          ready = true;
          terminal.options.disableStdin = false;
          fit.fit();
          resize();
          terminal.focus();
          status.textContent = 'Linux-консоль подключена';
        } else if (message.type === 'closed') reason = message.text;
        else {
          reason = 'Режим Linux-консоли не активирован на координаторе.';
          connection.close();
        }
      };
      connection.onclose = event => {
        ready = false;
        terminal.options.disableStdin = true;
        if (connect) connect.disabled = false;
        if (disconnect) disconnect.disabled = true;
        status.textContent = reason || (event.code === 1000 ? 'Соединение закрыто.' :
          'Не удалось открыть или удержать консоль. Проверьте ключи, настройку ВМ и журнал серверов.');
      };
    }
    if (connect) connect.onclick = open;
    if (disconnect) disconnect.onclick = () => socket?.close(1000);
    if (automatic) open();
    return () => {
      const connection = socket;
      observer.disconnect();
      terminal.dispose();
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
  const root = document.getElementById('ssh-shell');
  if (root) {
    const dispose = window.mountLesShell(root);
    if (dispose) window.addEventListener('pagehide', dispose, {once: true});
  }
})();
