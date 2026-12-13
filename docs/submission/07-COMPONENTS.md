# Диаграмма компонентов

```mermaid
flowchart LR
    User[Оператор / браузер]
    Source[Источник страниц и HLS]
    subgraph Windows[Windows — координатор]
        Caddy[Caddy HTTPS :8443]
        Web[Django + Uvicorn 127.0.0.1:8001]
        DB[(PostgreSQL :5432)]
        Recovery[recover_leases]
        Automation[run_agent_deployments]
        Backup[backup_state / pg_dump]
        Terminal[Channels / AsyncSSH]
        Keyring[Системный менеджер секретов]
    end
    subgraph WSL[WSL — управление установкой]
        Ansible[Ansible + inventory + Vault]
    end
    subgraph VMs[Три Linux-ВМ — одинаковый состав]
        Agent[systemd les-agent]
        SSH[sshd / les-console / forced-command]
        Media[Локальный HLS-шлюз / FFmpeg / ffprobe]
        Local[(SQLite-журнал / кэш / MP4 / metadata.json)]
    end
    User -->|HTTPS / сессия| Caddy
    Caddy -->|HTTP loopback| Web
    Web --> DB
    Caddy -->|WebSocket loopback| Terminal
    User -->|WSS / администратор| Caddy
    Terminal --> Keyring
    Terminal -->|SSH с проверкой ключа сервера| SSH
    Terminal -->|WorkerAudit| DB
    Recovery --> DB
    Automation --> DB
    Backup --> DB
    Automation -->|wsl.exe| Ansible
    Ansible -->|SSH: установка и перезапуск| Agent
    Agent -->|HTTPS / Bearer / heartbeat / lease| Caddy
    Agent -->|HTTP GET через ограничители| Source
    Agent --> Media
    Agent --> Local
    Media --> Local
```

Стрелки показывают обращения, ответы идут по тем же соединениям.
Координатор не отправляет каждый блок по SSH: рабочие агенты сами опрашивают API.
Видео остаются на ВМ. Порт PostgreSQL и порт 8001 не требуется открывать агентам.

## Дополнительная схема общего хранилища (0.11.0)

```mermaid
flowchart LR
    Browser[Браузер] -->|HTTPS 8443| Coordinator[Caddy / Django]
    Coordinator --> DB[(PostgreSQL: задания и метаданные)]
    A1[Агент 1] -->|NFSv4 2049| Files[(Общие сегменты и MP4)]
    A2[Агент 2] -->|NFSv4 2049| Files
    A3[Агент 3] -->|NFSv4 2049| Files
    subgraph StorageVM[Отдельная ВМ-хранилище]
        Files
        Reader[Видеосервис storage-only]
        Reader --> Files
    end
    Coordinator -->|HTTPS 8098, TLS pinning| Reader
    A1 -->|Heartbeat и аренда| Coordinator
    A2 -->|Heartbeat и аренда| Coordinator
    A3 -->|Heartbeat и аренда| Coordinator
```

Агенты сохраняют SQLite-журналы локально. Блокировка на ID сериализует записи
в общий кэш и MP4. Это альтернативная конфигурация, ещё требующая развёртывания
и проверки на реальном NFS; она не включается обычным обновлением автоматически.
