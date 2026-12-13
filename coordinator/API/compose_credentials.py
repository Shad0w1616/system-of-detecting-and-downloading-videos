"""Encrypted SSH records for the coordinator's private Compose volume."""
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .panel_ansible import cipher


def credential_store():
    path = os.environ.get('LES_SSH_CREDENTIAL_DIR')
    return ComposeCredentials(Path(path)) if path else None


class ComposeCredentials:
    def __init__(self, directory):
        self.directory = directory

    def path(self, service, account):
        service = {'LES SSH terminal': 'console', 'LES SSH interactive terminal': 'shell',
                   'LES Ansible installation': 'deployment'}[service]
        return self.directory / f'{service}-{int(account)}.sealed'

    def get_password(self, service, account):
        path = self.path(service, account)
        return cipher().decrypt(path.read_bytes()).decode() if path.exists() else None

    def set_password(self, service, account, value):
        path = self.path(service, account)
        with NamedTemporaryFile(dir=self.directory, delete=False) as temporary:
            temporary.write(cipher().encrypt(value.encode()))
        try:
            Path(temporary.name).replace(path)
        finally:
            Path(temporary.name).unlink(missing_ok=True)

    def delete_password(self, service, account):
        self.path(service, account).unlink(missing_ok=True)
