from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('API', '0021_deployment_access')]
    operations = [
        migrations.AddField(model_name='agentdeployment', name='steps_done',
                            field=models.PositiveIntegerField(default=0)),
        migrations.AddField(model_name='agentdeployment', name='steps_total',
                            field=models.PositiveIntegerField(default=0)),
        migrations.AddField(model_name='agentdeployment', name='current_step',
                            field=models.CharField(blank=True, max_length=160)),
    ]
