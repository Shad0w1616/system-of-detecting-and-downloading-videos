import secrets
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from API.models import Worker
from API.worker_services import rotate_token


class Command(BaseCommand):
    help = 'Issue or rotate an agent token. The plaintext is printed once.'

    def add_arguments(self, parser):
        parser.add_argument('worker_id', type=int)

    def handle(self, worker_id, **options):
        try:
            token = rotate_token(worker_id, source='cli')
        except Worker.DoesNotExist:
            raise CommandError('Worker not found')
        self.stdout.write(token)
