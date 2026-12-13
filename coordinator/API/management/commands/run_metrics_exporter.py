"""Serve Prometheus metrics on a dedicated internal HTTP listener."""
from wsgiref.simple_server import make_server

from django.core.management.base import BaseCommand, CommandError
from django.db import connections

from API.prometheus_metrics import metrics_application


class Command(BaseCommand):
    help = 'Serve read-only Prometheus metrics; never expose this port publicly.'

    def add_arguments(self, parser):
        parser.add_argument('--host', default='127.0.0.1')
        parser.add_argument('--port', type=int, default=9108)

    def handle(self, *args, **options):
        if not 1 <= options['port'] <= 65535:
            raise CommandError('Port must be between 1 and 65535.')
        # Avoid blocking the single scrape listener indefinitely on PostgreSQL.
        database = connections['default']
        if database.vendor == 'postgresql':
            pg_options = database.settings_dict.setdefault('OPTIONS', {})
            pg_options['options'] = (pg_options.get('options', '') + ' -c statement_timeout=5000').strip()
        try:
            with make_server(options['host'], options['port'], metrics_application()) as server:
                self.stdout.write(f"Metrics: http://{options['host']}:{options['port']}/metrics")
                server.serve_forever()
        except KeyboardInterrupt:
            pass
