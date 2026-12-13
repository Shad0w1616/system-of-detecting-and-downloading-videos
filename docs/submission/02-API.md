# API координатора

## SSH-терминал (06.11.2026)

Страница: GET `/workers/{id}/terminal/`. Канал: WSS
`/ws/workers/{id}/terminal/`. Только активная сессия superuser/administrator,
тот же HTTPS Origin; Bearer-токен агента не подходит. Сообщение клиента:
`{"command":"whoami"}`. Сервер отвечает JSON с `type` (ready, done, error,
closed), `text` и необязательным `exit_code`. Коды закрытия: 4403 — отказ
доступа/небезопасный канал, 4401 — истечение/отзыв доступа, 4400 — неверное
сообщение, 4429 — уже есть терминал этого администратора, 4503 — ошибка SSH.
Секреты не передаются в URL или сообщениях. Ограничения и настройка:
15-SSH-TERMINAL.md.

Для ВМ с включённой Linux-консолью `ready` содержит
`mode: "shell"`. Ввод и вывод PTY передаются двоичными кадрами до 8192 байт.
После отображения каждого кадра браузер отправляет `{"type":"ack"}`.
`{"type":"resize","cols":80,"rows":24}` меняет размер PTY.
Ввод, вывод и команды консоли в журнал координатора не записываются.

Библиотека: GET `/videos/?q=текст&page=2` — часть названия или точный ID;
фильтр применяется после выбора единственного представителя каждого ID.
Подсказки: GET `/videos/suggestions/?q=текст` — до 8 уникальных видео по части
названия либо префиксу ID. Ответ `{"results":[{"id":"123456789","title":"Название"}]}`.
ID передаётся строкой, чтобы избежать потери точности JavaScript. Требуется сессия
и право API.view_job. Пустой запрос возвращает пустой список. Из первых 24
кандидатов остаются только подтверждённые хранилищем файлы: TLS HEAD 200 и
положительный Content-Length. Тайм-аут, недоступность и отсутствие файла
исключают подсказку. Проверка не скачивает тело MP4.

Дополнение 0.11.0: регистрация playback также принимает необязательные storage_id
и storage_only. Последний разрешён только вместе со storage_id. Сервер с
storage_only=true не получает блоки. `POST /api/workers/<id>/publish-check`
принимает chunk_id, attempt, external_id; возвращает allowed=true только для
текущей непросроченной аренды и состояния running/pausing, иначе 409. Эта проверка
сама не продлевает аренду и не заменяет блокировку общего файла.

Дополнение 0.10.0: `POST /api/workers/<id>/playback` принимает от агента
`port` (1024–65535), `fingerprint` (SHA-256 TLS-сертификата, 64 hex-символа)
и `token` (отдельный ключ видеосервиса, 32–128 URL-safe символов). Требуется
обычная Bearer-авторизация агента; данные не возвращаются в API оператора.
`GET /videos/` — постраничная видеотека. `GET/HEAD /jobs/<job>/items/<id>/video/`
— поток MP4 с Range/206; требуется сессия и API.view_job. Ошибки: 404 —
нет результата/файла, 416 — недопустимый диапазон, 503 — видеосервис недоступен.
Подробности: просмотр видео.

Базовый адрес стенда: `https://192.0.2.1:8443`. JSON-маршруты начинаются
с `/api/` и не имеют завершающего `/`. Все ID — целые неотрицательные числа;
ID объектов БД положительные. Даты — ISO 8601 с часовым поясом.
Источники контракта: `API/urls.py`, `job_views.py`, `worker_views.py`, `agent_views.py`.

## Авторизация и ошибки

API оператора использует сессию Django после входа через `/login/`.
Изменяющие запросы требуют CSRF: заголовок `X-CSRFToken` из cookie `csrftoken`.
Права: `API.view_job`, `API.add_job`, `API.change_job`, аналогичные права Worker.
API агента использует `Authorization: Bearer TOKEN`, не требует CSRF и принимает
только POST с `Content-Type: application/json`. Токен соответствует одному Worker.

| Код | Значение |
|---|---|
| 200 | Успех |
| 201 | Создан Job или Worker |
| 400 | Неверные поля, JSON или значения |
| 401 | Нет сессии / неверный токен / выключен Worker |
| 403 | Недостаточно прав или CSRF |
| 404 | Объект координатора не найден |
| 405 | Недопустимый HTTP-метод |
| 409 | Недопустимый переход или недействительная аренда |
| 415 | Требуется application/json |

Ошибка обычно имеет вид `{"error":"описание"}` или `{"errors":["описание"]}`;
валидация Worker может возвращать словарь ошибок полей. CSRF/405 и ошибки
прокси не обязаны быть JSON. HTTP_404 в результате ID — ответ источника,
а не ошибка маршрута API координатора.

## API оператора

| Метод | Путь | Вход / ответ |
|---|---|---|
| GET | `/api/dashboard` | `q`, `status`; сводка заданий и метрик |
| GET | `/api/jobs` | `offset` от 0; `{count, results}`, до 100 записей по убыванию ID |
| POST | `/api/jobs` | Создание, пример ниже; возвращает Job |
| GET | `/api/jobs/{id}` | Job, обработанные ID, ошибки, активность, скорости, ETA |
| PATCH | `/api/jobs/{id}` | `name`, `worker_ids`, `options`; границы и chunk_size менять нельзя |
| POST | `/api/jobs/{id}/start` | created → running |
| POST | `/api/jobs/{id}/pause` | running → pausing/paused |
| POST | `/api/jobs/{id}/resume` | paused/pausing → running |
| POST | `/api/jobs/{id}/stop` | Запрос остановки; тело не требуется |
| GET | `/api/jobs/{id}/events` | `{results}`, последние 100 событий |
| GET | `/api/jobs/{id}/items` | `offset`; `{count, results}`, до 100 результатов по external_id |
| GET | `/api/workers` | `{results}`, до 500 серверов |
| POST | `/api/workers` | Создать Worker |
| GET | `/api/workers/{id}` | Состояние Worker, версия, протокол, метрики, блок, операции |
| PATCH | `/api/workers/{id}` | Изменить поля Worker |
| GET | `/api/workers/{id}/metrics` | `{worker, samples}`, последние 120 замеров |

Создание Job:

```json
{"name":"Проверка одного видео","range":"[123456789,123456789]","chunk_size":1,"worker_ids":[2],"options":{"threads":2,"max_downloads":1}}
```

`range`: `A` = 0..A, `[A,B]` = A..B включительно, `[A,]` = от A без конца,
пустая строка = от 0 без конца. MAX_ID = 9223372036854775806.
`chunk_size` 1..10000, по умолчанию 1000. API допускает пустой worker_ids при
создании, но start требует включённого сервера. Неизвестные поля отклоняются.

В ответе Job: `id`, `name`, `status`, `range_start`, `range_end` (null = открытый),
`total_ids`, `chunk_size`, `worker_ids`, `options`, `retry_of`, `stop_reason`,
`unavailable_since`, `configuration_error`, `created_at`, `updated_at`.
GET детали добавляет `processed_ids`, `completed_downloads`, `failed_ids`,
`activity`, сводные показатели и `eta_seconds` (null, если оценка невозможна).

| options | По умолчанию | Допустимо |
|---|---:|---|
| threads | 8 | 1..100 |
| request_timeout_seconds | 20 | 1..300 |
| max_retries | 3 | 0..10 |
| page_rate_rps | 2 | 1..1000 |
| media_rate_rps | 10 | 1..1000 |
| global_rate_rps | 20 | 1..10000 |
| max_downloads | 2 | 1..100 |
| max_connections | 8 | 1..200 |
| max_ids | 0 | 0..MAX_ID |
| max_seconds | 0 | 0..31536000 |
| stop_on_consecutive_missing | 0 | 0..1000000 |
| stop_without_workers_seconds | 300 | 0..86400 |

Нулевые условия завершения отключены. Значения — целые числа, не строки и не bool.
Системный `LES_GLOBAL_RATE_RPS` дополнительно ограничивает общий поток запросов.

Поля создания/изменения Worker: `name`, `host`, `ssh_port`, `ssh_user`,
`storage_path`, `automation_target`, `threads`, `min_free_space_gb`, `enabled`.
Token через этот API не выдаётся: используйте панель или management command.

## API агента (Worker ID = w)

| POST-путь | Тело / назначение |
|---|---|
| `/api/workers/{w}/register` | `storage_path`, `agent_info` |
| `/api/workers/register` | То же плюс `worker_id`; совместимый вариант |
| `/api/workers/{w}/lease` | `{}`; получить блок |
| `/api/workers/{w}/heartbeat` | `free_bytes`, `agent_info`; с блоком также `chunk_id`, `attempt`, `activity`, `results`, `drained` |
| `/api/workers/{w}/progress` | `chunk_id`, `attempt` обязательны; `activity`, `free_bytes`, `agent_info`, `drained` |
| `/api/workers/{w}/complete` | Аренда и `result` или непустой `results`; completed/skipped |
| `/api/workers/{w}/fail` | Аренда и `result` или непустой `results`; failed/not_found/forbidden |
| `/api/workers/{w}/permit` | `chunk_id`, `attempt`, необязательный `limited_seconds` 1..86400 |
| `/api/workers/{w}/attempt-events` | `events`: до 100 отложенных событий |

Регистрация заранее созданного сервера (путь обязан совпадать с панелью):

```json
{"storage_path":"/srv/les/videos","agent_info":{"version":"0.11.3","protocol":3,"max_parallel":2}}
```

Ответ: `{"registered":true,"protocol":3}`. Heartbeat обновляет время связи;
версия/протокол и дополнительные показатели передаются в `agent_info`.
Поля метрик и их границы валидирует `API/telemetry.py`.

Lease возвращает `{"chunk":null}`, если работы нет. При неверном протоколе также
`upgrade_required:true, required_protocol:3`. При выдаче:

```json
{"chunk":{"id":104,"job_id":42,"range_start":123456789,"range_end":123456789,"attempt":1,"next_id":123456789,"leased_at":"2026-01-01T10:41:23Z","lease_expires_at":"2026-01-01T10:42:23Z","confirmed_ids":[]},"config":{"threads":2,"storage_path":"/srv/les/videos","min_free_space_gb":1,"heartbeat_seconds":15}}
```

Пример сокращён: фактический config включает options и флаги согласования
`attempt_reports`, `request_permits`, `activity_reports`, `result_details`,
`drain_supported`, `telemetry_supported`, `attempt_events`, `extended_metrics`,
`extended_states`, `material_metadata`, `worker_name`.

Отчёт об отсутствующем ID:

```json
{"chunk_id":104,"attempt":1,"results":[{"external_id":123456789,"status":"not_found","error_code":"HTTP_404"}]}
```

До 1000 результатов за heartbeat. Для готового файла передают `file_info`:
`local_path`, `size`, `sha256`, `mime_type`; абсолютный путь должен находиться
в storage_path Worker. Также поддерживаются `title`, `hls_url`, `source_url`,
`discovered_at`, `downloaded_at`, `attempts` (до 11 упорядоченных попыток).
Повтор результата идемпотентен и не заменяет сохранённый результат.

Ответ heartbeat: `command` (idle, continue, drain, done, stop), при активной
аренде также срок и threads; stop может содержать reason. 409 означает, что
старую аренду продолжать нельзя. `attempt` аренды не равен номеру попытки скачивания.

Activity содержит external_id, status, bytes, attempt и поддерживаемые метрики
операции. При `config.progress_details=true` агент 0.11.3 дополнительно передаёт
`assembled_bytes` (текущий MP4) и `cached_bytes` (кэш медиа). Поле `bytes` остаётся
совместимой оценкой сохранённого объёма: максимум MP4 и кэша, не их сумма.
Изменение этого значения не равно сетевой скорости.
Событие attempt-events содержит `event_id` UUID, `at`, `chunk_id`,
`lease_attempt`, `external_id`, `number`, `state`, `error_code`; необязательно
`metadata`. Ответ `{accepted: N}` включает также уже известные повторные события.
Дедупликация — по Worker + event_id.

Состояния событий: started, checking, found, download_queued, downloading,
verifying, retry_wait, rate_limited, interrupted, failed, completed, not_found,
forbidden, skipped, cancelled. Терминальные Item: completed, not_found,
forbidden, failed, skipped, cancelled; cancelled формируется логикой остановки.

Permit возвращает `{allowed: true, wait_seconds: 0}` либо отказ с длительностью
ожидания. `limited_seconds` распространяет cooldown источника на задание.

## Действия только через веб-панель

Повтор ошибок: POST `/jobs/{id}/retry/`; CSV: GET `/jobs/{id}/export.csv`.
Выдать токен: POST `/workers/{id}/token/`.
Установка/перезапуск: POST `/workers/{id}/agent/{operation}/` через кнопки панели.
Это HTML-маршруты с сессией и CSRF, не Bearer API. Не добавляйте несуществующие
REST endpoints для этих функций.
