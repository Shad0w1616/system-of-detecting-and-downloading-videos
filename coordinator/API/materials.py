from django.core.exceptions import ValidationError
from .models import MaterialMetadata
from .result_details import timestamp


def remember(chunk, worker_id, entry):
    data = entry['metadata']
    if not isinstance(data, dict) or set(data) != {'title', 'source_url', 'hls_url', 'discovered_at'}:
        raise ValidationError('Некорректные метаданные обнаруженного материала.')
    if any(not isinstance(data[key], str) for key in data):
        raise ValidationError('Поля метаданных должны быть строками.')
    material = MaterialMetadata(job_id=chunk.job_id, external_id=entry['external_id'],
        worker_id=worker_id, lease_attempt=entry['lease_attempt'], number=entry['number'],
        **{**data, 'discovered_at': timestamp(data['discovered_at'])})
    material.full_clean(validate_unique=False, validate_constraints=False)
    prior = MaterialMetadata.objects.filter(job_id=chunk.job_id, external_id=entry['external_id']).first()
    if prior and (prior.lease_attempt, prior.number) >= (material.lease_attempt, material.number):
        return
    if prior:
        material.pk = prior.pk
        material.discovered_at = min(material.discovered_at, prior.discovered_at)
    material.save()
    # A delayed durable discovery can arrive after a failure/cancellation report.
    chunk.items.filter(external_id=entry['external_id'], discovered_at__isnull=True).update(
        title=material.title, source_url=material.source_url, hls_url=material.hls_url,
        discovered_at=material.discovered_at)


def complete_metadata(job, identifier, fields):
    material = job.materials.filter(external_id=identifier).first()
    if material:
        for name in ('title', 'source_url', 'hls_url', 'discovered_at'):
            if not fields.get(name):
                fields[name] = getattr(material, name)
    fields.setdefault('source_url', f'https://kinescope.io/{identifier}')
    return fields
