import re
from django.core.exceptions import ValidationError
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware


def timestamp(value):
    if not isinstance(value, str) or len(value) > 50:
        raise ValidationError('Дата должна быть строкой ISO 8601 с часовым поясом.')
    try:
        result = parse_datetime(value)
    except ValueError:
        result = None
    if result is None or not is_aware(result):
        raise ValidationError('Некорректная дата.')
    return result


def parse_details(result):
    data = dict(result)
    attempts = data.pop('attempts', [])
    if not isinstance(attempts, list) or len(attempts) > 11:
        raise ValidationError('Не более 11 попыток на результат.')
    rows = []
    for index, entry in enumerate(attempts, 1):
        if not isinstance(entry, dict) or set(entry) != {'number', 'status', 'error_code', 'started_at', 'finished_at'}:
            raise ValidationError('Некорректные сведения о попытке.')
        if type(entry['number']) is not int or entry['number'] != index or entry['status'] not in ('failed', 'completed', 'not_found', 'forbidden', 'skipped'):
            raise ValidationError('Некорректный номер или статус попытки.')
        code = entry['error_code']
        if not isinstance(code, str) or (code and not re.fullmatch('[A-Z0-9_]{1,40}', code)):
            raise ValidationError('Некорректный код ошибки попытки.')
        start, finish = timestamp(entry['started_at']), timestamp(entry['finished_at'])
        if finish < start or (rows and start < rows[-1]['finished_at']):
            raise ValidationError('Некорректная последовательность дат.')
        rows.append({**entry, 'started_at': start, 'finished_at': finish})
    if rows and rows[-1]['status'] != result['status']:
        raise ValidationError('Статус последней попытки не совпадает с результатом.')
    for field in ('discovered_at', 'downloaded_at'):
        if field in data:
            data[field] = timestamp(data[field])
    if data.get('downloaded_at') and data.get('discovered_at') and data['downloaded_at'] < data['discovered_at']:
        raise ValidationError('Дата загрузки раньше обнаружения.')
    return data, rows
