from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('API', '0019_structured_event_context')]
    operations = [migrations.AddField(model_name='worker', name='playback',
                                    field=models.JSONField(default=dict, editable=False))]
