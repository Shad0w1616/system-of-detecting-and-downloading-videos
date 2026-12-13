"""Run one panel deployment against one pinned SSH endpoint."""
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import tempfile
import time

import asyncssh
from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import AgentDeployment, Worker

DEPLOYMENT_SERVICE = 'LES Ansible installation'
TASK_DONE = 'LES_TASK_COMPLETED '
PLAYBOOK = '/app/ansible/install-agent.yml'


def connection_diagnostic(line):
    line = line.casefold()
    if any(fragment in line for fragment in ('network is unreachable', 'no route to host',
                                             'connection timed out', 'connection refused', 'vm relay refused')):
        return 'Координатор не может подключиться к SSH на ВМ. Проверьте сеть и мост Docker.'
    if any(fragment in line for fragment in ('missing sudo password', 'incorrect sudo password',
                                             'sudo: a password is required')):
        return 'Ansible не получил права sudo на ВМ. Проверьте сохранённый пароль sudo.'
    if 'host key verification failed' in line or 'remote host identification has changed' in line:
        return 'Ключ SSH-сервера отличается от сохранённого. Сверьте ключ в консоли ВМ.'
    if 'permission denied (publickey' in line or 'invalid/incorrect password' in line:
        return 'SSH-сервер отклонил сохранённый доступ.'
    if 'mount.nfs' in line or 'mount.nfs4' in line:
        return 'Не удалось подключить NFS. Проверьте доступ VM к серверу хранилища.'
    return ''


def update_progress(deployment, done, total, current=''):
    AgentDeployment.objects.filter(pk=deployment.pk).update(
        steps_done=done, steps_total=total, current_step=current[:160])


def run_playbook(deployment, root, env, inventory, planned):
    raise RuntimeError("Unavailable in the public portfolio edition.")


def enabled():
    return os.environ.get('LES_PANEL_ANSIBLE') == '1'


def cipher():
    key = hashlib.sha256(b'les-panel-ansible-v1\0' + settings.SECRET_KEY.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def endpoint():
    return json.loads(Path('/run/les/endpoint.json').read_text())


def has_saved_access(worker):
    from cryptography.fernet import InvalidToken
    from .compose_credentials import credential_store
    store = credential_store()
    if not store or not worker.enabled:
        return False
    try:
        record = json.loads(store.get_password(DEPLOYMENT_SERVICE, worker.pk) or '{}')
        return record.get('target') == target(worker)
    except (ValidationError, InvalidToken, OSError, ValueError):
        return False


def target(worker):
    try:
        address = ipaddress.IPv4Address(worker.host)
    except ValueError:
        raise ValidationError('Укажите IPv4-адрес удалённой ВМ.') from None
    if (address.is_loopback or address.is_unspecified or address.is_multicast
            or address.is_link_local or address.is_reserved or str(address) in endpoint()['local']):
        raise ValidationError('Для агента нужна отдельная ВМ с собственным IP.')
    if not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', worker.ssh_user):
        raise ValidationError('Проверьте SSH-логин в настройках сервера.')
    if not re.fullmatch(r'/srv/les/(?:[\w-]+/)*[\w-]+', worker.storage_path, re.ASCII):
        raise ValidationError('Укажите каталог внутри /srv/les, например /srv/les/videos.')
    return [str(address), worker.ssh_port, worker.ssh_user, worker.storage_path]


def seal(worker, action, password, host_key, private_key=b'', remember=False):
    from .compose_credentials import credential_store
    store = credential_store()
    binding = target(worker)
    if store and not (password or host_key or private_key):
        record = json.loads(store.get_password(DEPLOYMENT_SERVICE, worker.pk) or '{}')
        if record.get('target') != binding:
            raise ValidationError('Укажите SSH-доступ для этого сервера один раз.')
        return cipher().encrypt(json.dumps(dict(record, worker=worker.pk, action=action,
                                                token=secrets.token_urlsafe(32))).encode())
    if password and not host_key and not private_key:
        record = prepare_access(worker, password)
        return cipher().encrypt(json.dumps(dict(record, worker=worker.pk, action=action,
                                                token=secrets.token_urlsafe(32))).encode())
    if (not password and not private_key) or len(password) > 1024 or '\x00' in password:
        raise ValidationError('Введите пароль пользователя ВМ или выберите закрытый SSH-ключ.')
    if private_key:
        try:
            if len(private_key) > 32768:
                raise ValueError()
            private_key = asyncssh.import_private_key(private_key).export_private_key().decode()
        except (ValueError, asyncssh.KeyImportError):
            raise ValidationError('Нужен отдельный закрытый ключ OpenSSH без парольной фразы.') from None
    try:
        key = asyncssh.import_public_key(host_key.strip()).export_public_key().decode().split()
        if key[0] != 'ssh-ed25519':
            raise ValueError()
    except (ValueError, asyncssh.KeyImportError):
        raise ValidationError('Вставьте открытый ключ Ed25519 сервера из консоли ВМ.') from None
    record = dict(target=binding, password=password, private_key=private_key or '', key=' '.join(key[:2]))
    if remember and store:
        store.set_password(DEPLOYMENT_SERVICE, worker.pk, json.dumps(record))
    return cipher().encrypt(json.dumps(dict(record, worker=worker.pk, action=action,
                                            token=secrets.token_urlsafe(32))).encode())


def prepare_access(worker, password):
    """Store bootstrap access without doing network work in an HTTP request."""
    from .compose_credentials import credential_store
    store = credential_store()
    if not store:
        raise ValidationError('Хранилище SSH-доступа не настроено на координаторе.')
    if not password or len(password) > 1024 or '\x00' in password:
        raise ValidationError('Введите пароль пользователя ВМ, совпадающий с паролем sudo.')
    binding = target(worker)
    previous = json.loads(store.get_password(DEPLOYMENT_SERVICE, worker.pk) or '{}')
    # Preserve the pin when replacing a password on an already trusted endpoint.
    same = previous.get('target', [])[:3] == binding[:3]
    record = dict(target=binding, password=password,
                  private_key=previous.get('private_key') if same else '',
                  key=previous.get('key', '') if same else '', bootstrap=True)
    if not record['private_key']:
        record['private_key'] = asyncssh.generate_private_key('ssh-ed25519').export_private_key().decode()
    store.set_password(DEPLOYMENT_SERVICE, worker.pk, json.dumps(record))
    return record


async def bootstrap_access(access, worker):
    raise RuntimeError("Unavailable in the public portfolio edition.")


def execute(deployment):
    raise RuntimeError("Unavailable in the public portfolio edition.")
