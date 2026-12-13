from django import template

register = template.Library()


@register.filter
def state_label(value):
    return {'created': 'Создано', 'running': 'Выполняется', 'pausing': 'Завершение текущих операций',
            'paused': 'На паузе', 'stopping': 'Останавливается', 'stopped': 'Остановлено',
            'completed': 'Завершено', 'failed': 'Ошибка', 'not_found': 'Не найдено', 'forbidden': 'Доступ закрыт',
            'pending': 'В очереди', 'leased': 'Выдано агенту', 'cancelled': 'Отменено',
            'started': 'Попытка начата', 'checking': 'Проверка страницы', 'found': 'Найдено',
            'skipped': 'Пропущено', 'rate_limited': 'Ограничение запросов',
            'download_queued': 'В очереди загрузки', 'downloading': 'Скачивание',
            'verifying': 'Проверка файла', 'retry_wait': 'Ожидание повтора',
            'interrupted': 'Прервано, возможен повтор'}.get(value, value)


@register.filter
def error_label(value):
    return {'MEDIA_TOOL_FAILED': 'FFmpeg/ffprobe: ошибка обработки медиа',
            'DNS_RESOLUTION_FAILED': 'DNS: агент не смог определить IP-адрес источника',
            'NETWORK_TIMEOUT': 'Истекло время ожидания сетевого соединения или ответа',
            'NETWORK_UNREACHABLE': 'Сеть недоступна: проверьте подключение и шлюз ВМ',
            'CONNECTION_REFUSED': 'Источник отклонил соединение',
            'CONNECTION_INTERRUPTED': 'Соединение прервано во время передачи',
            'TLS_CERTIFICATE_ERROR': 'Не удалось проверить сертификат источника',
            'TLS_CONNECTION_ERROR': 'Ошибка защищённого соединения с источником',
            'STORAGE_FULL': 'Нет свободного места или исчерпана квота диска',
            'STORAGE_PERMISSION_DENIED': 'Агенту запрещён доступ к файлу или каталогу',
            'STORAGE_READ_ONLY': 'Файловая система доступна только для чтения',
            'NETWORK_ERROR': 'Сетевая ошибка при обращении к источнику',
            'IO_ERROR': 'Ошибка ввода-вывода при обработке данных',
            'ALREADY_DOWNLOADED': 'Файл уже скачан, SHA-256 проверен',
            'USER_STOP': 'Задание остановлено', 'DISK_RESERVE': 'Достигнут резерв диска',
            'LEASE_EXPIRED': 'Истекла аренда блока', 'LEASE_REJECTED': 'Аренда отклонена координатором',
            'AGENT_SHUTDOWN': 'Агент остановлен', 'AGENT_RESTART': 'Агент перезапущен',
            'MEDIA_ACCESS_DENIED': 'Источник закрыл доступ к медиа',
            'INVALID_MEDIA_OR_PAGE': 'Не найдены данные HLS или файл не прошёл проверку',
            'NETWORK_OR_STORAGE_ERROR': 'Ошибка сети или файловой системы',
            'DOWNLOAD_FAILED': 'Попытки загрузки исчерпаны',
            'HTTP_404': 'Страница не найдена (404)', 'HTTP_403': 'Доступ запрещён (403)',
            'HTTP_429': 'Источник ограничил запросы (429)'}.get(value, value)
