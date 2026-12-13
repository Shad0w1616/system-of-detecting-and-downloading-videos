from .models import Event


def record_interruption(chunk, reason):
    """Preserve observed work before releasing ownership, without terminal results."""
    confirmed = set(chunk.items.values_list('external_id', flat=True))
    operations = [entry for entry in chunk.activity if entry['external_id'] not in confirmed]
    Event.objects.create(job_id=chunk.job_id, action='operations_interrupted', details={
        'chunk_id': chunk.pk, 'lease_attempt': chunk.attempt, 'worker_id': chunk.leased_by_id,
        'reason': reason, 'last_report_at': chunk.activity_at.isoformat() if chunk.activity_at else None,
        'operations': operations})
