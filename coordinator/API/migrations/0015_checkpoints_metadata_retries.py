from django.db import migrations, models
import django.db.models.deletion
from django.utils import timezone


def populate(apps, schema_editor):
    Chunk = apps.get_model('API', 'RangeChunk')
    Item = apps.get_model('API', 'Item')
    alias = schema_editor.connection.alias
    for chunk in Chunk.objects.using(alias).select_related('job').iterator():
        cursor = chunk.range_start
        for identifier in Item.objects.using(alias).filter(chunk_id=chunk.pk).order_by('external_id').values_list('external_id', flat=True):
            if identifier != cursor:
                break
            cursor += 1
        # Historic creation time was not recorded: use the parent job's time.
        Chunk.objects.using(alias).filter(pk=chunk.pk).update(next_id=cursor, created_at=chunk.job.created_at)
    for item in Item.objects.using(alias).only('pk', 'external_id').iterator():
        Item.objects.using(alias).filter(pk=item.pk).update(source_url=f'https://kinescope.io/{item.external_id}')


class Migration(migrations.Migration):
    dependencies = [('API', '0014_alter_item_status')]
    operations = [
        migrations.AddField('job', 'retry_of', models.ForeignKey(null=True, blank=True, on_delete=django.db.models.deletion.PROTECT, related_name='retry_jobs', to='API.job')),
        migrations.AddField('job', 'target_count', models.PositiveBigIntegerField(null=True, blank=True)),
        migrations.AddField('rangechunk', 'next_id', models.PositiveBigIntegerField(default=0)),
        migrations.AddField('rangechunk', 'created_at', models.DateTimeField(auto_now_add=True, default=timezone.now), preserve_default=False),
        migrations.AddField('rangechunk', 'updated_at', models.DateTimeField(auto_now=True)),
        migrations.AddField('item', 'source_url', models.URLField(max_length=2048, blank=True)),
        migrations.CreateModel(name='MaterialMetadata', fields=[
            ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('external_id', models.PositiveBigIntegerField()),
            ('title', models.CharField(max_length=1000, blank=True)),
            ('source_url', models.URLField(max_length=2048)),
            ('hls_url', models.URLField(max_length=2048)),
            ('discovered_at', models.DateTimeField()),
            ('lease_attempt', models.PositiveIntegerField()),
            ('number', models.PositiveIntegerField()),
            ('updated_at', models.DateTimeField(auto_now=True)),
            ('job', models.ForeignKey(to='API.job', on_delete=django.db.models.deletion.CASCADE, related_name='materials')),
            ('worker', models.ForeignKey(to='API.worker', on_delete=django.db.models.deletion.PROTECT)),
        ], options={'constraints': [models.UniqueConstraint(fields=['job', 'external_id'], name='unique_job_material')]}),
        migrations.CreateModel(name='ItemRetry', fields=[
            ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('source', models.OneToOneField(to='API.item', on_delete=django.db.models.deletion.PROTECT, related_name='retry')),
            ('job', models.ForeignKey(to='API.job', on_delete=django.db.models.deletion.CASCADE, related_name='retry_sources')),
        ]),
        migrations.RunPython(populate, migrations.RunPython.noop),
    ]
