"""Import terminal-only keys into the current OS user's credential manager."""
import getpass
import json
from pathlib import Path

import asyncssh
from django.core.management.base import BaseCommand, CommandError
from API.models import Worker
from API.ssh_terminal import SERVICE, SHELL_SERVICE, secret_backend


class Command(BaseCommand):
    help = 'Import or delete SSH terminal credentials in the OS keyring. Never prints keys.'

    def add_arguments(self, parser):
        parser.add_argument('--worker', type=int, required=True)
        parser.add_argument('--key', help='Local private Ed25519 key file')
        parser.add_argument('--host-key', help='Verified public SSH host key obtained from VM console')
        parser.add_argument('--delete', action='store_true')
        parser.add_argument('--shell', action='store_true', help='Use the separate interactive les-shell account')

    def handle(self, **options):
        try:
            worker = Worker.objects.get(pk=options['worker'])
            backend = secret_backend()
            service = SHELL_SERVICE if options['shell'] else SERVICE
            if options['delete']:
                backend.delete_password(service, str(worker.pk))
            else:
                if not options['key'] or not options['host_key']:
                    raise ValueError()
                private_key = Path(options['key']).read_text(encoding='utf-8').strip()
                public_key = Path(options['host_key']).read_text(encoding='utf-8').strip()
                passphrase = ''
                try:
                    asyncssh.import_private_key(private_key)
                except asyncssh.KeyImportError:
                    passphrase = getpass.getpass('SSH private key passphrase (hidden): ')
                    asyncssh.import_private_key(private_key, passphrase)
                asyncssh.import_public_key(public_key)
                record = {'host': worker.host, 'port': worker.ssh_port,
                          'username': 'les-shell' if options['shell'] else 'les-console',
                          'private_key': private_key, 'host_key': public_key, 'passphrase': passphrase}
                backend.set_password(service, str(worker.pk), json.dumps(record))
        except Exception:
            raise CommandError('SSH credential operation failed. Check worker, verified key files and OS keyring. No secrets logged.') from None
        self.stdout.write('SSH credentials deleted.' if options['delete'] else 'SSH credentials stored in OS keyring.')
