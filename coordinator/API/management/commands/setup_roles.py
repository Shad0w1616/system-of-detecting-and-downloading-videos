from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Create coordinator roles and synchronize their permissions.'

    def handle(self, **options):
        roles = {
            'viewer': ['view_job', 'view_worker', 'view_item', 'view_event', 'view_rangechunk'],
            'operator': ['view_job', 'view_worker', 'view_item', 'view_event', 'view_rangechunk', 'add_job', 'change_job'],
            'administrator': ['view_job', 'view_worker', 'view_item', 'view_event', 'view_rangechunk', 'add_job', 'change_job', 'add_worker', 'change_worker', 'view_workeraudit'],
        }
        for name, codes in roles.items():
            group, _ = Group.objects.get_or_create(name=name)
            group.permissions.set(Permission.objects.filter(content_type__app_label='API', codename__in=codes))
        self.stdout.write(self.style.SUCCESS('Roles configured: viewer, operator, administrator'))
