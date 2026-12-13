# Схема базы данных и миграции

Снимок моделей на 30.09.2026, получен из `coordinator/API/models.py`.
PostgreSQL — рабочая БД координатора; SQLite используется для изолированных тестов.
Модели Django auth/session/admin дополняют перечисленные прикладные таблицы.
Имена таблиц по умолчанию имеют префикс `API_`; внешние ключи хранятся как `<поле>_id`.
У моделей без явного первичного ключа Django создаёт `id`. JSONField в PostgreSQL хранится как jsonb.

## Основные связи

```mermaid
erDiagram
    Job ||--o{ Job : retry_of
    Worker }o--o{ Job : workers
    User ||--o{ Job : created_by
    Job ||--o{ RangeChunk : job
    Worker ||--o{ RangeChunk : leased_by
    Job ||--o{ Event : job
    User ||--o{ Event : actor
    Worker ||--o{ Event : worker
    RangeChunk ||--o{ Event : chunk
    Worker ||--o{ Item : worker
    Job ||--o{ Item : job
    RangeChunk ||--o{ Item : chunk
    Job ||--o{ MaterialMetadata : job
    Worker ||--o{ MaterialMetadata : worker
    Item ||--o| ItemRetry : source
    Job ||--o{ ItemRetry : job
    Item ||--o{ DownloadAttempt : item
    Item ||--o| Download : item
    Worker ||--o{ Download : worker
    Download ||--o{ FileRecord : download
    Worker ||--o{ WorkerMetric : worker
    Worker ||--o{ WorkerAudit : worker
    User ||--o{ WorkerAudit : actor
    Worker ||--o{ AgentDeployment : worker
    User ||--o{ AgentDeployment : requested_by
    Worker ||--o{ AttemptReceipt : worker
    Event ||--o| AttemptReceipt : audit_event
```

Схема показывает направления связей; nullable и правила удаления уточняются в таблицах ниже.
Job.workers создаёт промежуточную таблицу `API_job_workers`. Пользователь связан с Job, Event, WorkerAudit и AgentDeployment.

## Поля моделей

В колонке параметров сохранены ограничения и значения по умолчанию из кода.
PROTECT запрещает удаление объекта при наличии ссылок, CASCADE удаляет зависимые строки, SET_NULL сохраняет их без ссылки.
Choices задают прикладные состояния, а Unique/CheckConstraint обеспечиваются БД. Файлы видео в БД не хранятся.

### Worker

| Поле | Тип | Параметры |
|---|---|---|
| playback | JSONField | `default=dict, editable=False`; порт, отпечаток TLS и секрет видеосервиса; не выводится в API оператора |
| agent_version | CharField | `max_length=32, blank=True` |
| agent_protocol | PositiveIntegerField | `null=True, blank=True` |
| metrics | JSONField | `default=dict, blank=True` |
| token_hash | CharField | `max_length=128, blank=True, editable=False` |
| free_bytes | PositiveBigIntegerField | `null=True, blank=True` |
| name | CharField | `max_length=100, unique=True` |
| host | CharField | `max_length=255` |
| ssh_port | PositiveIntegerField | `default=22, validators=[MinValueValidator(1), MaxValueValidator(65535)]` |
| ssh_user | CharField | `max_length=100` |
| storage_path | CharField | `max_length=1024` |
| automation_target | CharField | `max_length=100, blank=True` |
| threads | PositiveIntegerField | `default=8, null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(100)]` |
| min_free_space_gb | PositiveIntegerField | `default=20` |
| enabled | BooleanField | `default=True` |
| last_heartbeat_at | DateTimeField | `null=True, blank=True` |

### Job

| Поле | Тип | Параметры |
|---|---|---|
| retry_of | ForeignKey | `'self', null=True, blank=True, on_delete=models.PROTECT, related_name='retry_jobs'` |
| target_count | PositiveBigIntegerField | `null=True, blank=True` |
| unavailable_since | DateTimeField | `null=True, blank=True` |
| stop_reason | CharField | `max_length=40, blank=True` |
| missing_cursor | PositiveBigIntegerField | `null=True, blank=True` |
| missing_streak | PositiveIntegerField | `default=0` |
| next_request_at | DateTimeField | `null=True, blank=True` |
| throttle_until | DateTimeField | `null=True, blank=True` |
| options | JSONField | `default=dict, blank=True` |
| started_at | DateTimeField | `null=True, blank=True` |
| name | CharField | `max_length=200` |
| range_start | PositiveBigIntegerField | `default=0` |
| range_end | PositiveBigIntegerField | `null=True, blank=True` |
| next_id | PositiveBigIntegerField | `default=0` |
| chunk_size | PositiveIntegerField | `default=1000, validators=[MinValueValidator(1), MaxValueValidator(10000)]` |
| status | CharField | `max_length=20, choices=Status.choices, default=Status.CREATED` |
| workers | ManyToManyField | `Worker, blank=True` |
| created_by | ForeignKey | `settings.AUTH_USER_MODEL, on_delete=models.PROTECT` |
| created_at | DateTimeField | `auto_now_add=True` |
| updated_at | DateTimeField | `auto_now=True` |

Ограничения и индексы:

```python
constraints = [models.CheckConstraint(condition=Q(range_end__isnull=True) | Q(range_end__gte=F('range_start')), name='job_valid_range'), models.CheckConstraint(condition=Q(chunk_size__gte=1) & Q(chunk_size__lte=10000), name='job_valid_chunk_size')]
```

### RangeChunk

| Поле | Тип | Параметры |
|---|---|---|
| next_id | PositiveBigIntegerField | `default=0` |
| created_at | DateTimeField | `auto_now_add=True` |
| updated_at | DateTimeField | `auto_now=True` |
| activity | JSONField | `default=list, blank=True` |
| activity_at | DateTimeField | `null=True, blank=True` |
| job | ForeignKey | `Job, on_delete=models.CASCADE, related_name='chunks'` |
| range_start | PositiveBigIntegerField | `` |
| range_end | PositiveBigIntegerField | `` |
| status | CharField | `max_length=20, choices=Status.choices, default=Status.PENDING` |
| leased_by | ForeignKey | `Worker, null=True, blank=True, on_delete=models.PROTECT` |
| leased_at | DateTimeField | `null=True, blank=True` |
| lease_expires_at | DateTimeField | `null=True, blank=True` |
| attempt | PositiveIntegerField | `default=0` |

Ограничения и индексы:

```python
constraints = [models.UniqueConstraint(fields=['job', 'range_start', 'range_end'], name='unique_job_chunk'), models.CheckConstraint(condition=Q(range_end__gte=F('range_start')), name='chunk_valid_range')]
indexes = [models.Index(fields=['job', 'status'])]
```

### Event

| Поле | Тип | Параметры |
|---|---|---|
| job | ForeignKey | `Job, on_delete=models.CASCADE, related_name='events'` |
| actor | ForeignKey | `settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL` |
| action | CharField | `max_length=40` |
| details | JSONField | `default=dict` |
| level | CharField | `max_length=7, choices=Level.choices, default=Level.INFO, db_index=True` |
| component | CharField | `max_length=12, choices=Component.choices, default=Component.COORDINATOR, db_index=True` |
| result | CharField | `max_length=40, blank=True, db_index=True` |
| worker | ForeignKey | `Worker, null=True, blank=True, on_delete=models.PROTECT, related_name='job_events'` |
| chunk | ForeignKey | `RangeChunk, null=True, blank=True, on_delete=models.SET_NULL, related_name='events'` |
| external_id | PositiveBigIntegerField | `null=True, blank=True, db_index=True` |
| created_at | DateTimeField | `auto_now_add=True` |

### Item

| Поле | Тип | Параметры |
|---|---|---|
| source_url | URLField | `max_length=2048, blank=True` |
| discovered_at | DateTimeField | `null=True, blank=True` |
| downloaded_at | DateTimeField | `null=True, blank=True` |
| worker | ForeignKey | `Worker, null=True, blank=True, on_delete=models.PROTECT` |
| file_info | JSONField | `default=dict, blank=True` |
| error_code | CharField | `max_length=40, blank=True` |
| job | ForeignKey | `Job, on_delete=models.CASCADE, related_name='items'` |
| chunk | ForeignKey | `RangeChunk, on_delete=models.CASCADE, related_name='items'` |
| external_id | PositiveBigIntegerField | `` |
| status | CharField | `max_length=20, choices=[(s, s) for s in ('completed', 'not_found', 'forbidden', 'failed', 'skipped', 'cancelled')]` |
| title | CharField | `max_length=1000, blank=True` |
| hls_url | URLField | `max_length=2048, blank=True` |
| created_at | DateTimeField | `auto_now_add=True` |

Ограничения и индексы:

```python
constraints = [models.UniqueConstraint(fields=['job', 'external_id'], name='unique_job_item')]
```

### MaterialMetadata

| Поле | Тип | Параметры |
|---|---|---|
| job | ForeignKey | `Job, on_delete=models.CASCADE, related_name='materials'` |
| external_id | PositiveBigIntegerField | `` |
| worker | ForeignKey | `Worker, on_delete=models.PROTECT` |
| title | CharField | `max_length=1000, blank=True` |
| source_url | URLField | `max_length=2048` |
| hls_url | URLField | `max_length=2048` |
| discovered_at | DateTimeField | `` |
| lease_attempt | PositiveIntegerField | `` |
| number | PositiveIntegerField | `` |
| updated_at | DateTimeField | `auto_now=True` |

Ограничения и индексы:

```python
constraints = [models.UniqueConstraint(fields=['job', 'external_id'], name='unique_job_material')]
```

### ItemRetry

| Поле | Тип | Параметры |
|---|---|---|
| source | OneToOneField | `Item, on_delete=models.PROTECT, related_name='retry'` |
| job | ForeignKey | `Job, on_delete=models.CASCADE, related_name='retry_sources'` |

### RequestBudget

| Поле | Тип | Параметры |
|---|---|---|
| name | CharField | `max_length=20, primary_key=True` |
| next_request_at | DateTimeField | `null=True, blank=True` |

### DownloadAttempt

| Поле | Тип | Параметры |
|---|---|---|
| item | ForeignKey | `Item, on_delete=models.CASCADE, related_name='attempts'` |
| number | PositiveIntegerField | `` |
| status | CharField | `max_length=20` |
| error_code | CharField | `max_length=40, blank=True` |
| started_at | DateTimeField | `` |
| finished_at | DateTimeField | `` |

Ограничения и индексы:

```python
constraints = [models.UniqueConstraint(fields=['item', 'number'], name='unique_item_attempt')]
ordering = ['number']
```

### Download

| Поле | Тип | Параметры |
|---|---|---|
| item | OneToOneField | `Item, on_delete=models.CASCADE, related_name='download'` |
| worker | ForeignKey | `Worker, on_delete=models.PROTECT, related_name='downloads'` |
| status | CharField | `max_length=20` |
| started_at | DateTimeField | `null=True, blank=True` |
| finished_at | DateTimeField | `null=True, blank=True` |
| created_at | DateTimeField | `auto_now_add=True` |

### FileRecord

| Поле | Тип | Параметры |
|---|---|---|
| download | ForeignKey | `Download, on_delete=models.CASCADE, related_name='files'` |
| storage_path | CharField | `max_length=2048` |
| size | PositiveBigIntegerField | `` |
| mime_type | CharField | `max_length=100` |
| sha256 | CharField | `max_length=64` |
| created_at | DateTimeField | `auto_now_add=True` |

Ограничения и индексы:

```python
constraints = [models.UniqueConstraint(fields=['download', 'storage_path'], name='unique_download_file')]
```

### WorkerMetric

| Поле | Тип | Параметры |
|---|---|---|
| worker | ForeignKey | `Worker, on_delete=models.CASCADE, related_name='metric_samples'` |
| created_at | DateTimeField | `auto_now_add=True` |
| values | JSONField | `default=dict` |

Ограничения и индексы:

```python
indexes = [models.Index(fields=['worker', 'created_at'])]
```

### WorkerAudit

| Поле | Тип | Параметры |
|---|---|---|
| worker | ForeignKey | `Worker, on_delete=models.PROTECT, related_name='audit_events'` |
| actor | ForeignKey | `settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL` |
| action | CharField | `max_length=32` |
| source | CharField | `max_length=16` |
| details | JSONField | `default=dict` |
| created_at | DateTimeField | `auto_now_add=True` |

Ограничения и индексы:

```python
ordering = ['-pk']
default_permissions = ('view',)
```

### AgentDeployment

| Поле | Тип | Параметры |
|---|---|---|
| worker | ForeignKey | `Worker, on_delete=models.PROTECT, related_name='deployments'` |
| requested_by | ForeignKey | `settings.AUTH_USER_MODEL, on_delete=models.PROTECT` |
| action | CharField | `max_length=20, choices=Action.choices` |
| status | CharField | `max_length=12, choices=Status.choices, default=Status.QUEUED` |
| requested_at | DateTimeField | `auto_now_add=True` |
| started_at | DateTimeField | `null=True, blank=True` |
| finished_at | DateTimeField | `null=True, blank=True` |
| return_code | IntegerField | `null=True, blank=True` |
| output | TextField | `blank=True` |

Ограничения и индексы:

```python
ordering = ['-pk']
```

### AttemptReceipt

| Поле | Тип | Параметры |
|---|---|---|
| worker | ForeignKey | `Worker, on_delete=models.PROTECT` |
| event_id | UUIDField | `` |
| audit_event | OneToOneField | `Event, on_delete=models.CASCADE` |

Ограничения и индексы:

```python
constraints = [models.UniqueConstraint(fields=['worker', 'event_id'], name='unique_worker_attempt_event')]
```

## Миграции

Исходники миграций находятся в [coordinator/API/migrations](../../coordinator/API/migrations/).
Не копируйте и не переименовывайте их при развёртывании. Новая БД создаётся всей цепочкой, существующая обновляется только неприменёнными миграциями.

| Миграция | Операции |
|---|---|
| [0001_initial](../../coordinator/API/migrations/0001_initial.py) | CreateModel 'Worker'; CreateModel 'Job'; CreateModel 'Event'; CreateModel 'RangeChunk'; AddConstraint 'job'; AddConstraint 'job' |
| [0002_worker_free_bytes_worker_token_hash_item](../../coordinator/API/migrations/0002_worker_free_bytes_worker_token_hash_item.py) | AddField 'worker' 'free_bytes'; AddField 'worker' 'token_hash'; CreateModel 'Item' |
| [0003_item_error_code_item_file_info_item_worker](../../coordinator/API/migrations/0003_item_error_code_item_file_info_item_worker.py) | AddField 'item' 'error_code'; AddField 'item' 'file_info'; AddField 'item' 'worker' |
| [0004_rangechunk_activity_rangechunk_activity_at](../../coordinator/API/migrations/0004_rangechunk_activity_rangechunk_activity_at.py) | AddField 'rangechunk' 'activity'; AddField 'rangechunk' 'activity_at' |
| [0005_job_options_job_started_at_alter_worker_threads](../../coordinator/API/migrations/0005_job_options_job_started_at_alter_worker_threads.py) | AddField 'job' 'options'; AddField 'job' 'started_at'; AlterField 'worker' 'threads' |
| [0006_requestbudget_job_next_request_at_job_throttle_until](../../coordinator/API/migrations/0006_requestbudget_job_next_request_at_job_throttle_until.py) | CreateModel 'RequestBudget'; AddField 'job' 'next_request_at'; AddField 'job' 'throttle_until' |
| [0007_seed_request_budget](../../coordinator/API/migrations/0007_seed_request_budget.py) | RunPython  seed, migrations.RunPython.noop |
| [0008_item_discovered_at_item_downloaded_at_and_more](../../coordinator/API/migrations/0008_item_discovered_at_item_downloaded_at_and_more.py) | AddField 'item' 'discovered_at'; AddField 'item' 'downloaded_at'; CreateModel 'DownloadAttempt' |
| [0009_job_missing_cursor_job_missing_streak](../../coordinator/API/migrations/0009_job_missing_cursor_job_missing_streak.py) | AddField 'job' 'missing_cursor'; AddField 'job' 'missing_streak' |
| [0010_worker_agent_protocol_worker_agent_version_and_more](../../coordinator/API/migrations/0010_worker_agent_protocol_worker_agent_version_and_more.py) | AddField 'worker' 'agent_protocol'; AddField 'worker' 'agent_version'; AddField 'worker' 'metrics'; CreateModel 'WorkerMetric' |
| [0011_workeraudit](../../coordinator/API/migrations/0011_workeraudit.py) | CreateModel 'WorkerAudit' |
| [0012_attemptreceipt](../../coordinator/API/migrations/0012_attemptreceipt.py) | CreateModel 'AttemptReceipt' |
| [0013_job_stop_reason_job_unavailable_since](../../coordinator/API/migrations/0013_job_stop_reason_job_unavailable_since.py) | AddField 'job' 'stop_reason'; AddField 'job' 'unavailable_since' |
| [0014_alter_item_status](../../coordinator/API/migrations/0014_alter_item_status.py) | AlterField 'item' 'status' |
| [0015_checkpoints_metadata_retries](../../coordinator/API/migrations/0015_checkpoints_metadata_retries.py) | AddField  'job', 'retry_of', models.ForeignKey(null=True, blank=True, on_delete=django.db.models.deletion.PROTECT, related_name='retry_jobs', to='API.job'); AddField  'job', 'target_count', models.PositiveBigIntegerField(null=True, blank=True); AddField  'rangechunk', 'next_id', models.PositiveBigIntegerField(default=0); AddField  'rangechunk', 'created_at', models.DateTimeField(auto_now_add=True, default=timezone.now); AddField  'rangechunk', 'updated_at', models.DateTimeField(auto_now=True); AddField  'item', 'source_url', models.URLField(max_length=2048, blank=True); CreateModel 'MaterialMetadata'; CreateModel 'ItemRetry'; RunPython  populate, migrations.RunPython.noop |
| [0016_rangechunk_leased_at_download_filerecord](../../coordinator/API/migrations/0016_rangechunk_leased_at_download_filerecord.py) | AddField 'rangechunk' 'leased_at'; CreateModel 'Download'; CreateModel 'FileRecord'; RunPython  populate_records, migrations.RunPython.noop |
| [0017_worker_automation_target_agentdeployment](../../coordinator/API/migrations/0017_worker_automation_target_agentdeployment.py) | AddField 'worker' 'automation_target'; CreateModel 'AgentDeployment' |
| [0018_alter_agentdeployment_action_and_more](../../coordinator/API/migrations/0018_alter_agentdeployment_action_and_more.py) | AlterField 'agentdeployment' 'action'; AlterField 'agentdeployment' 'status' |
| [0019_structured_event_context](../../coordinator/API/migrations/0019_structured_event_context.py) | AddField 'event' 'chunk'; AddField 'event' 'component'; AddField 'event' 'external_id'; AddField 'event' 'level'; AddField 'event' 'result'; AddField 'event' 'worker'; RunPython  backfill_event_context, migrations.RunPython.noop |
| [0020_worker_playback](../../coordinator/API/migrations/0020_worker_playback.py) | Поле Worker.playback: параметры защищённого видеосервиса агента |

Есть миграции данных: начальный бюджет запросов, заполнение нормализованных загрузок/файлов и контекста событий. Не заменяйте их ручным CREATE TABLE.

## Применение и контроль

PowerShell, корень проекта:

```powershell
.\.venv\Scripts\python.exe coordinator\manage.py showmigrations API
.\.venv\Scripts\python.exe coordinator\manage.py migrate --plan
.\.venv\Scripts\python.exe coordinator\manage.py migrate
.\.venv\Scripts\python.exe coordinator\manage.py makemigrations --check --dry-run
```

Перед migrate рабочей БД сделайте backup_state и остановите запись по инструкции обновления. Для просмотра SQL конкретной миграции используйте `sqlmigrate API 0019` (миграции Python-данных не сводятся к одному SQL).

При текущей модели ожидаются применённые 0001–0020 и отсутствие новых незаписанных изменений моделей.
Миграция `0020_worker_playback` добавляет поле Worker.playback для защищённого просмотра видео.
Команда migrate создаёт также стандартные таблицы Django. Сами миграции — исполняемый источник физической схемы, эта таблица — её справочное описание.

## Локальные данные агента

У агента отдельные SQLite-журналы результата и событий outbox. В локальном режиме
они находятся в каталоге хранения; при общем NFS-хранилище используется отдельный
локальный `agent_state_path`, по инструкции `/var/lib/les-agent`.
Они не входят в миграции Django и резервную копию PostgreSQL. Не удаляйте `.worker-*.sqlite3` и блокировки во время работы.
Переход центральной БД на PostgreSQL не устраняет потребность в локальной записи на диске агента.
