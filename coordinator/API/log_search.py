"""Validated, bounded searches over durable coordinator/agent events."""
from django import forms
from .models import Event


class LogSearchForm(forms.Form):
    job = forms.IntegerField(label='Номер задания', min_value=1, max_value=2**63-2, required=False)
    worker = forms.IntegerField(label='Номер сервера', min_value=1, max_value=2**63-2, required=False)
    id = forms.IntegerField(label='ID видео', min_value=0, max_value=2**63-2, required=False)
    state = forms.ChoiceField(label='Статус', required=False, choices=[('', 'Все')] + [
        ('created', 'Создано'), ('running', 'Выполняется'), ('pausing', 'Завершение текущих операций'),
        ('paused', 'На паузе'), ('stopping', 'Останавливается'), ('stopped', 'Остановлено'),
        ('started', 'Попытка начата'), ('checking', 'Проверка страницы'), ('found', 'Найдено'),
        ('download_queued', 'В очереди загрузки'), ('downloading', 'Скачивание'),
        ('verifying', 'Проверка файла'), ('rate_limited', 'Ограничение запросов'),
        ('retry_wait', 'Ожидание повтора'), ('completed', 'Завершено'), ('skipped', 'Пропущено'),
        ('not_found', 'Не найдено'), ('forbidden', 'Доступ закрыт'), ('failed', 'Ошибка'),
        ('cancelled', 'Отменено'), ('interrupted', 'Прервано, возможен повтор')])
    action = forms.CharField(label='Код события', max_length=40, required=False)
    error = forms.CharField(label='Код ошибки', max_length=40, required=False)
    since = forms.DateTimeField(label='С (UTC)', required=False,
                               widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}))
    until = forms.DateTimeField(label='По (UTC)', required=False,
                               widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}))

    def clean(self):
        values = super().clean()
        if values.get('since') and values.get('until') and values['since'] > values['until']:
            raise forms.ValidationError('Начало интервала должно быть раньше окончания.')
        return values


def search_events(form, job=None):
    events = Event.objects.select_related('job', 'actor').order_by('-pk')
    if job:
        events = events.filter(job=job)
    if not form.is_valid():
        return events.none()
    values = form.cleaned_data
    for field, lookup in [('job', 'job_id'), ('worker', 'worker_id'),
                          ('id', 'external_id'), ('action', 'action'),
                          ('error', 'details__error_code'), ('since', 'created_at__gte'),
                          ('until', 'created_at__lte')]:
        if values.get(field) is not None and values.get(field) != '':
            events = events.filter(**{lookup: values[field]})
    if values.get('state'):
        events = events.filter(result=values['state'])
    return events


def describe_event(event):
    """Only approved fields enter the journal; never render arbitrary JSON."""
    from .templatetags.les import error_label, state_label
    details = event.details
    error = details.get('error_code', '')
    state = event.result
    message = error_label(error) if error else state_label(state or event.action)
    advice = {
        'DNS_RESOLUTION_FAILED': 'Проверьте DNS и доступ ВМ в Интернет.',
        'TLS_CERTIFICATE_ERROR': 'Проверьте доверенный сертификат и время на ВМ.',
        'STORAGE_FULL': 'Освободите место в хранилище и проверьте резерв диска.',
        'STORAGE_PERMISSION_DENIED': 'Проверьте права пользователя les-agent на каталог хранения.',
        'NETWORK_TIMEOUT': 'Проверьте доступность источника с ВМ и тайм-аут задания.',
        'NETWORK_UNREACHABLE': 'Проверьте сетевой адаптер ВМ и маршрут по умолчанию.',
        'IO_ERROR': 'Точный источник неизвестен: проверьте сеть, свободное место и права на файлы.',
        'MEDIA_TOOL_FAILED': 'На ВМ откройте journalctl -u les-agent: найдите сообщение Media processing failed за время попытки.',
        'HTTP_429': 'Источник ограничил запросы. Дождитесь повтора или уменьшите лимит запросов задания.',
        'DISK_RESERVE': 'Освободите место или проверьте минимальный резерв в настройках сервера.',
        'NETWORK_OR_STORAGE_ERROR': 'Старый общий код: проверьте журнал агента, DNS, свободное место и права на каталог.',
    }.get(error, '')
    return {'event': event, 'worker_id': event.worker_id,
            'external_id': event.external_id, 'attempt': details.get('number', details.get('attempt')),
            'state': state, 'error': error, 'level': event.level,
            'component': 'Агент' if event.component == Event.Component.AGENT else 'Координатор',
            'message': message, 'advice': advice, 'agent_at': details.get('at'),
            'chunk_id': event.chunk_id}
