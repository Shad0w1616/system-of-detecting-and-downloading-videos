import time
import logging
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction, close_old_connections, OperationalError, connection
from API.agent_services import recover
from API.models import Job


class Command(BaseCommand):
    help = 'Recover expired leases once, or run continuously with --loop.'

    def add_arguments(self, parser):
        parser.add_argument('--loop', action='store_true')
        parser.add_argument('--interval', type=int, default=10)

    def handle(self, **options):
        if not 1 <= options['interval'] <= 60:
            raise CommandError('interval must be between 1 and 60 seconds')
        try:
            while True:
                # Embedded calls may run inside a transaction. Closing its
                # connection would abort that transaction on PostgreSQL.
                if not connection.in_atomic_block:
                    close_old_connections()
                try:
                    self.recover_once()
                except OperationalError:
                    if not options['loop']:
                        raise
                    logging.getLogger(__name__).warning('Database unavailable; recovery will retry.')
                if not options['loop']:
                    break
                time.sleep(options['interval'])
        except KeyboardInterrupt:
            self.stdout.write('Recovery stopped.')

    def recover_once(self):
        for pk in Job.objects.filter(status__in=['running', 'pausing', 'stopping']).values_list('pk', flat=True):
            with transaction.atomic():
                recover(Job.objects.select_for_update().get(pk=pk))
