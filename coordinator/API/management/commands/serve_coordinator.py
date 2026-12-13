from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Run HTTP and WebSocket coordinator on loopback behind Caddy using Uvicorn.'

    def add_arguments(self, parser):
        parser.add_argument('--port', type=int, default=8001)
        parser.add_argument('--threads', type=int, default=16)

    def handle(self, **options):
        if not 1 <= options['port'] <= 65535 or not 1 <= options['threads'] <= 128:
            raise CommandError('Invalid port or thread count')
        import uvicorn
        from coordinator.asgi import application
        # One process: terminal session limits are process-local. --threads is
        # accepted for old launch scripts; ASGI manages its own thread pool.
        uvicorn.run(application, host='127.0.0.1', port=options['port'], workers=1,
                    proxy_headers=True, forwarded_allow_ips='127.0.0.1',
                    ws_max_size=8192, ws_max_queue=4, limit_concurrency=512,
                    timeout_graceful_shutdown=5)
