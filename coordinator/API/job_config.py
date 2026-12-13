"""Shared validation for API and forms; never trust JSONField contents directly."""
from django.core.exceptions import ValidationError


# default, minimum, maximum; 0 disables optional termination conditions.
SETTINGS = {
    'threads': (8, 1, 100),
    'request_timeout_seconds': (20, 1, 300),
    'max_retries': (3, 0, 10),
    'page_rate_rps': (2, 1, 1000),
    'media_rate_rps': (10, 1, 1000),
    'global_rate_rps': (20, 1, 10000),
    'max_downloads': (2, 1, 100),
    'max_connections': (8, 1, 200),
    'max_ids': (0, 0, 2**63 - 2),
    'max_seconds': (0, 0, 31536000),
    'stop_on_consecutive_missing': (0, 0, 1000000),
    'stop_without_workers_seconds': (300, 0, 86400),
}


def validate_options(value):
    if not isinstance(value, dict) or set(value) - set(SETTINGS):
        raise ValidationError('Неизвестные параметры задания.')
    result = {}
    for name, (default, lower, upper) in SETTINGS.items():
        number = value.get(name, default)
        if type(number) is not int or not lower <= number <= upper:
            raise ValidationError(f'{name}: целое число от {lower} до {upper}.')
        result[name] = number
    return result


def display_options(value):
    """Keep damaged jobs inspectable; execution still uses strict validation."""
    try:
        return validate_options(value), ''
    except ValidationError as exc:
        return {name: spec[0] for name, spec in SETTINGS.items()}, ' '.join(exc.messages)


def effective_end(job, options=None):
    from .services import MAX_ID
    end = job.range_end if job.range_end is not None else MAX_ID
    limit = (validate_options(job.options) if options is None else options)['max_ids']
    return min(end, job.range_start + limit - 1) if limit else end
