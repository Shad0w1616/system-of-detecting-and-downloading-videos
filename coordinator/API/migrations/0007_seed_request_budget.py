from django.db import migrations


def seed(apps, schema_editor):
    apps.get_model('API', 'RequestBudget').objects.get_or_create(name='global')


class Migration(migrations.Migration):
    dependencies = [('API', '0006_requestbudget_job_next_request_at_job_throttle_until')]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
