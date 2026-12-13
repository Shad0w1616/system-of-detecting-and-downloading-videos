"""Administrator-only SSH diagnostics and opt-in interactive PTY sessions."""
import asyncio
import contextlib
import json
import os
import time
from importlib import import_module
from urllib.parse import urlsplit

import asyncssh
import keyring
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.conf import settings
from django.contrib.auth import get_user
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_safe

from .models import Worker, WorkerAudit

COMMANDS = {
    'hostname': '/usr/bin/hostname',
    'whoami': '/usr/bin/whoami',
    'uptime': '/usr/bin/uptime',
    'df -h': '/usr/bin/df -h -l',
    'free -m': '/usr/bin/free -m',
    'agent status': '/usr/bin/systemctl show les-agent --property=ActiveState,SubState,MainPID --no-pager',
}
SERVICE = 'LES SSH terminal'
SHELL_SERVICE = 'LES SSH interactive terminal'
SHELL_INPUT_LIMIT = 8192
IDLE_SECONDS = 120
SESSION_SECONDS = 600
COMMAND_SECONDS = 30
OUTPUT_LIMIT = 65536
_active_users = set()  # Single ASGI worker; one terminal per administrator.


def administrator(user):
    return bool(user.is_authenticated and user.is_active and (
        user.is_superuser or user.groups.filter(name='administrator').exists()))


def secret_backend():
    from .compose_credentials import credential_store
    store = credential_store()
    if store is not None:
        return store
    backend = keyring.get_keyring()
    # Refuse plaintext files, fallback chains and third-party backends.
    if type(backend).__module__ not in {
        'keyring.backends.Windows', 'keyring.backends.macOS', 'keyring.backends.SecretService'
    }:
        raise ValueError('Secure operating system credential store required')
    return backend


def shell_enabled(worker_id):
    return str(worker_id) in settings.LES_SSH_SHELL_WORKERS


def credentials(worker):
    shell = shell_enabled(worker.pk)
    record = json.loads(secret_backend().get_password(SHELL_SERVICE if shell else SERVICE, str(worker.pk)) or '{}')
    if record.get('host') != worker.host or record.get('port') != worker.ssh_port:
        raise ValueError('SSH credentials are not bound to this endpoint')
    if record.get('username') != ('les-shell' if shell else 'les-console'):
        raise ValueError('Dedicated restricted account required')
    return record


@require_safe
def terminal_page(request, pk):
    if not administrator(request.user):
        raise PermissionDenied
    response = render(request, 'API/ssh_terminal.html', {
        'worker': get_object_or_404(Worker, pk=pk), 'commands': list(COMMANDS),
        'ssh_enabled': settings.LES_SSH_ENABLED,
        'ssh_shell': shell_enabled(pk),
    })
    response['Cache-Control'] = 'no-store'
    return response


def same_secure_origin(scope):
    headers = dict(scope.get('headers', []))
    try:
        origin = urlsplit(headers.get(b'origin', b'').decode('ascii'))
        host = headers.get(b'host', b'').decode('ascii')
        return (scope.get('scheme') == 'wss' and origin.scheme == 'https'
                and origin.netloc == host and not origin.path and not origin.query
                and not origin.fragment and not origin.username)
    except (ValueError, UnicodeError):
        return False


@database_sync_to_async
def authorize(scope, worker_id):
    # Reload both the session and role: logout/revocation invalidates an open socket.
    request = HttpRequest()
    request.session = import_module(settings.SESSION_ENGINE).SessionStore(
        session_key=scope['session'].session_key)
    user = get_user(request)
    if not administrator(user):
        raise PermissionDenied
    worker = Worker.objects.get(pk=worker_id, enabled=True)
    return user.pk, worker


@database_sync_to_async
def audit(worker_id, user_id, action, details):
    WorkerAudit.objects.create(worker_id=worker_id, actor_id=user_id,
                               action=action, source='ssh', details=details)


class TerminalConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        await self.close(code=1013)

    async def guard(self):
        try:
            while True:
                await asyncio.sleep(1)
                now = time.monotonic()
                if not self.connection or self.connection.is_closed():
                    break
                if now - self.started >= SESSION_SECONDS or now - self.last_input >= IDLE_SECONDS:
                    await self.send_json({'type': 'closed', 'text': 'Истёк срок сессии или тайм-аут бездействия.'})
                    break
                user_id, worker = await authorize(self.scope, self.worker_id)
                if user_id != self.user_id or (worker.host, worker.ssh_port) != self.endpoint:
                    break
        except asyncio.CancelledError:
            return
        except Exception:
            pass
        await self.cleanup()
        await self.close(code=4401)

    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        if self.shell:
            await self.receive_shell(text_data, bytes_data)
            return
        if not text_data or len(text_data) > 512:
            await self.close(code=4400)
            return
        try:
            content = json.loads(text_data)
        except (ValueError, TypeError):
            await self.close(code=4400)
            return
        if not isinstance(content, dict) or not isinstance(content.get('command'), str):
            await self.close(code=4400)
            return
        command = content['command'].strip()
        try:
            user_id, worker = await authorize(self.scope, self.worker_id)
            if user_id != self.user_id or (worker.host, worker.ssh_port) != self.endpoint:
                raise PermissionDenied
        except Exception:
            await self.cleanup()
            await self.close(code=4403)
            return
        if self.command_task and not self.command_task.done():
            await self.send_json({'type': 'error', 'text': 'Дождитесь завершения команды.'})
            return
        self.last_input = time.monotonic()
        if command == 'help':
            await audit(self.worker_id, self.user_id, 'ssh_command', {'command': 'help'})
            await self.send_json({'type': 'done', 'text': '\n'.join(COMMANDS)})
            return
        if command not in COMMANDS:
            # Never persist untrusted input: it could contain a pasted password.
            await audit(self.worker_id, self.user_id, 'ssh_denied', {'reason': 'command_policy'})
            await self.send_json({'type': 'error', 'text': 'Команда запрещена. help — доступные команды.'})
            return
        await audit(self.worker_id, self.user_id, 'ssh_command', {'command': command})
        self.command_task = asyncio.create_task(self.execute(command))

    async def receive_shell(self, text_data, bytes_data):
        process = self.shell_process
        if not process:
            await self.close(code=4400)
            return
        if bytes_data is not None and 0 < len(bytes_data) <= SHELL_INPUT_LIMIT:
            self.last_input = time.monotonic()
            try:
                process.stdin.write(bytes_data)
                await asyncio.wait_for(process.stdin.drain(), 5)
            except (OSError, asyncssh.Error, asyncio.TimeoutError):
                await self.close(code=4503)
            return
        if text_data and len(text_data) <= 128:
            try:
                message = json.loads(text_data)
            except ValueError:
                message = None
            if isinstance(message, dict):
                if message == {'type': 'ack'}:
                    self.shell_ack.set()
                    return
                cols, rows = message.get('cols'), message.get('rows')
                if (message.get('type') == 'resize' and type(cols) is int and type(rows) is int
                        and 2 <= cols <= 500 and 1 <= rows <= 200):
                    process.change_terminal_size(cols, rows)
                    return
        await self.close(code=4400)

    async def stream_shell(self):
        try:
            while True:
                chunk = await self.shell_process.stdout.read(8192)
                if not chunk:
                    break
                self.shell_ack.clear()
                await self.send(bytes_data=chunk)
                # Do not queue unlimited output in a browser which stopped rendering.
                await asyncio.wait_for(self.shell_ack.wait(), 15)
            await self.shell_process.wait_closed()
            await self.send_json({'type': 'closed', 'text': 'Оболочка завершилась.'})
            await self.close()
        except asyncio.CancelledError:
            raise
        except (OSError, asyncssh.Error, asyncio.TimeoutError):
            await self.close(code=4503)
        finally:
            if self.connection:
                self.connection.close()

    async def execute(self, command):
        raise RuntimeError("Unavailable in the public portfolio edition.")

    async def cleanup(self):
        current = asyncio.current_task()
        for task in (self.watchdog, self.command_task, self.shell_task):
            if task and task is not current and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        if self.connection:
            self.connection.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.connection.wait_closed(), 3)
            self.connection = None
        if self.owns_slot:
            self.owns_slot = False
            _active_users.discard(self.user_id)
            with contextlib.suppress(Exception):
                await audit(self.worker_id, self.user_id, 'ssh_closed', {'mode': 'shell'} if self.shell else {})

    async def disconnect(self, code):
        await self.cleanup()
