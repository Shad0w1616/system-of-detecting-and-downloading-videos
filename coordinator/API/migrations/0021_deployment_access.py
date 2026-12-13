from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('API', '0020_worker_playback')]
    operations = [
        migrations.AddField(model_name='agentdeployment', name='sealed_access',
                            field=models.BinaryField(default=bytes, editable=False)),
    ]
