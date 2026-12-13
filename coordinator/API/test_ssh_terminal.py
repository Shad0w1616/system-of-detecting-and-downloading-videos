import asyncio
import json
from unittest.mock import patch

import asyncssh
from asgiref.sync import async_to_sync
from asgiref.testing import ApplicationCommunicator
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TransactionTestCase, override_settings

from .models import Worker, WorkerAudit
from .ssh_terminal import COMMANDS, same_secure_origin, credentials, secret_backend


@override_settings(LES_SSH_ENABLED=True, LES_SSH_SHELL_WORKERS=frozenset(),
                   ALLOWED_HOSTS=['localhost', 'testserver', '127.0.0.1'],
                   PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class TerminalTests(TransactionTestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser('ssh-admin', password='test')
        self.worker = Worker.objects.create(name='VM', host='127.0.0.1', ssh_user='paul', storage_path='/data')
        self.client.force_login(self.admin)
        self.cookie = self.client.cookies['sessionid'].value

    def scope(self, **changes):
        scope = {'type': 'websocket', 'path': f'/ws/workers/{self.worker.pk}/terminal/',
                 'scheme': 'wss', 'query_string': b'', 'subprotocols': [],
                 'headers': [(b'host', b'localhost'), (b'origin', b'https://localhost'),
                             (b'cookie', ('sessionid=' + self.cookie).encode())]}
        scope.update(changes)
        return scope

    async def socket(self, **changes):
        from coordinator.asgi import application
        socket = ApplicationCommunicator(application, self.scope(**changes))
        await socket.send_input({'type': 'websocket.connect'})
        return socket

    async def finish(self, socket):
        await socket.send_input({'type': 'websocket.disconnect', 'code': 1000})
        await socket.wait(timeout=5)

    async def message(self, socket, command):
        await socket.send_input({'type': 'websocket.receive', 'text': json.dumps({'command': command})})
        return json.loads((await socket.receive_output(timeout=5))['text'])

    def test_http_roles(self):
        url = f'/workers/{self.worker.pk}/terminal/'
        self.assertEqual(self.client.get(url).status_code, 200)
        self.admin.is_superuser = False
        self.admin.save()
        self.assertEqual(self.client.get(url).status_code, 403)
        self.admin.groups.add(Group.objects.create(name='administrator'))
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_origin_requires_same_host_and_tls(self):
        self.assertTrue(same_secure_origin(self.scope()))
        self.assertFalse(same_secure_origin(self.scope(scheme='ws')))
        for origin in (b'https://evil.test', b'http://localhost', b'null', b'https://localhost:123'):
            self.assertFalse(same_secure_origin(self.scope(headers=[(b'host', b'localhost'), (b'origin', origin)])))

    def test_credential_store_rejects_plaintext_and_endpoint_changes(self):
        with patch('API.ssh_terminal.keyring.get_keyring', return_value=object()):
            with self.assertRaises(ValueError):
                secret_backend()
        with patch('API.ssh_terminal.secret_backend') as backend:
            backend.return_value.get_password.return_value = json.dumps({'host': 'other', 'port': 22})
            with self.assertRaises(ValueError):
                credentials(self.worker)

    def test_websocket_rejects_missing_session_insecure_origin_and_disabled(self):
        async def run():
            for changes in ({'scheme': 'ws'}, {'headers': [(b'host', b'localhost'), (b'origin', b'https://evil.test')]},
                            {'headers': [(b'host', b'localhost'), (b'origin', b'https://localhost')]}):
                socket = await self.socket(**changes)
                self.assertEqual((await socket.receive_output())['type'], 'websocket.close')
                await self.finish(socket)
            with override_settings(LES_SSH_ENABLED=False):
                socket = await self.socket()
                self.assertEqual((await socket.receive_output())['type'], 'websocket.close')
                await self.finish(socket)
        async_to_sync(run)()

    async def real_server(self, body, shell=False):
        client_key = asyncssh.generate_private_key('ssh-ed25519')
        host_key = asyncssh.generate_private_key('ssh-ed25519')
        calls = []
        username = 'les-shell' if shell else 'les-console'
        class Server(asyncssh.SSHServer):
            def begin_auth(self, username):
                return True
            def public_key_auth_supported(self):
                return True
            def validate_public_key(self, username, key):
                return username == expected_user and key == client_key.convert_to_public()
        expected_user = username
        async def command(process):
            if shell:
                calls.append((process.command, process.term_type, process.term_size[:2]))
                process.stdout.write(b'prompt$ ')
                while True:
                    try:
                        data = await process.stdin.read(1024)
                    except asyncssh.TerminalSizeChanged as resize:
                        calls.append((resize.width, resize.height))
                        continue
                    if not data:
                        break
                    process.stdout.write(data)
                return
            calls.append(process.command)
            if process.command == COMMANDS['uptime']:
                await asyncio.sleep(0.2)
            if process.channel.is_closing():
                return
            process.stdout.write('diagnostic result\n')
            process.exit(0)
        server = await asyncssh.create_server(Server, '127.0.0.1', 0,
                                              server_host_keys=[host_key], process_factory=command,
                                              encoding=None if shell else 'utf-8')
        from channels.db import database_sync_to_async
        self.worker.ssh_port = server.get_port()
        await database_sync_to_async(self.worker.save)()
        record = {'username': username, 'private_key': client_key.export_private_key().decode(),
                  'host_key': host_key.export_public_key().decode()}
        try:
            with patch('API.ssh_terminal.credentials', return_value=record):
                await body(record, calls)
        finally:
            server.close()
            await server.wait_closed()

    def test_interactive_pty_transfers_bytes_resizes_and_does_not_log_input(self):
        async def body(record, calls):
            socket = await self.socket()
            self.assertEqual((await socket.receive_output(timeout=5))['type'], 'websocket.accept')
            self.assertEqual(json.loads((await socket.receive_output(timeout=5))['text'])['mode'], 'shell')
            self.assertEqual((await socket.receive_output(timeout=5))['bytes'], b'prompt$ ')
            await socket.send_input({'type': 'websocket.receive', 'text': '{"type":"ack"}'})
            await socket.send_input({'type': 'websocket.receive', 'text': '{"type":"resize","cols":111,"rows":35}'})
            for keys in (b'cd /tmp\r', b'\t\x03', 'проверка\r'.encode()):
                await socket.send_input({'type': 'websocket.receive', 'bytes': keys})
                self.assertEqual((await socket.receive_output(timeout=5))['bytes'], keys)
                await socket.send_input({'type': 'websocket.receive', 'text': '{"type":"ack"}'})
            self.assertEqual(calls, [(None, 'xterm-256color', (80, 24)), (111, 35)])
            from channels.db import database_sync_to_async
            await database_sync_to_async(self.client.logout)()
            self.assertEqual((await socket.receive_output(timeout=4))['code'], 4401)
            await self.finish(socket)
        with override_settings(LES_SSH_SHELL_WORKERS={str(self.worker.pk)}):
            self.assertContains(self.client.get(f'/workers/{self.worker.pk}/terminal/'), 'id="shell-screen"')
            async_to_sync(self.real_server)(body, True)
        self.assertTrue(WorkerAudit.objects.filter(action='ssh_closed', details={'mode': 'shell'}).exists())
        self.assertFalse(WorkerAudit.objects.filter(action='ssh_command').exists())

    def test_real_ssh_command_policy_audit_and_close(self):
        async def body(record, calls):
            socket = await self.socket()
            self.assertEqual((await socket.receive_output(timeout=5))['type'], 'websocket.accept')
            self.assertEqual(json.loads((await socket.receive_output())['text'])['type'], 'ready')
            self.assertEqual((await self.message(socket, 'whoami'))['exit_code'], 0)
            for denied in ('sudo reboot', 'hostname; echo PASSWORD', 'cat /etc/les-agent/agent.env'):
                self.assertEqual((await self.message(socket, denied))['type'], 'error')
            self.assertEqual(calls, [COMMANDS['whoami']])
            second = await self.socket()
            self.assertEqual((await second.receive_output())['code'], 4429)
            await self.finish(second)
            await self.finish(socket)
        async_to_sync(self.real_server)(body)
        self.assertTrue(WorkerAudit.objects.filter(action='ssh_closed').exists())
        self.assertEqual(WorkerAudit.objects.filter(action='ssh_denied').count(), 3)
        self.assertNotIn('PASSWORD', str(list(WorkerAudit.objects.values('details'))))

    def test_wrong_host_key_never_executes(self):
        async def body(record, calls):
            record['host_key'] = asyncssh.generate_private_key('ssh-ed25519').export_public_key().decode()
            socket = await self.socket()
            self.assertEqual((await socket.receive_output(timeout=5))['code'], 4503)
            self.assertEqual(calls, [])
            await self.finish(socket)
        async_to_sync(self.real_server)(body)

    def test_idle_session_expires_and_closes_ssh(self):
        async def body(record, calls):
            with patch('API.ssh_terminal.IDLE_SECONDS', 0.05):
                socket = await self.socket()
                self.assertEqual((await socket.receive_output(timeout=5))['type'], 'websocket.accept')
                await socket.receive_output()
                self.assertEqual(json.loads((await socket.receive_output(timeout=3))['text'])['type'], 'closed')
                self.assertEqual((await socket.receive_output(timeout=3))['type'], 'websocket.close')
                await self.finish(socket)
        async_to_sync(self.real_server)(body)

    def test_logout_revokes_existing_socket(self):
        async def body(record, calls):
            socket = await self.socket()
            self.assertEqual((await socket.receive_output(timeout=5))['type'], 'websocket.accept')
            await socket.receive_output()
            from channels.db import database_sync_to_async
            await database_sync_to_async(self.client.logout)()
            await socket.send_input({'type': 'websocket.receive', 'text': json.dumps({'command': 'uptime'})})
            self.assertEqual((await socket.receive_output(timeout=5))['type'], 'websocket.close')
            self.assertEqual(calls, [])
            await self.finish(socket)
        async_to_sync(self.real_server)(body)

    def test_output_limit_and_command_timeout(self):
        async def body(record, calls):
            socket = await self.socket()
            self.assertEqual((await socket.receive_output(timeout=5))['type'], 'websocket.accept')
            await socket.receive_output()
            with patch('API.ssh_terminal.OUTPUT_LIMIT', 5):
                self.assertEqual((await self.message(socket, 'whoami'))['type'], 'error')
            with patch('API.ssh_terminal.COMMAND_SECONDS', 0.02):
                self.assertEqual((await self.message(socket, 'uptime'))['type'], 'error')
            await asyncio.sleep(0.25)
            self.assertEqual((await self.message(socket, 'whoami'))['type'], 'done')
            await self.finish(socket)
        async_to_sync(self.real_server)(body)

    def test_absolute_session_expiry(self):
        async def body(record, calls):
            with patch('API.ssh_terminal.SESSION_SECONDS', 0.05):
                socket = await self.socket()
                self.assertEqual((await socket.receive_output(timeout=5))['type'], 'websocket.accept')
                await socket.receive_output()
                self.assertEqual(json.loads((await socket.receive_output(timeout=3))['text'])['type'], 'closed')
                self.assertEqual((await socket.receive_output(timeout=3))['type'], 'websocket.close')
                await self.finish(socket)
        async_to_sync(self.real_server)(body)

    def test_real_https_websocket_through_uvicorn(self):
        import datetime
        import ipaddress
        import socket
        import ssl
        import tempfile
        from pathlib import Path
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        import uvicorn
        from websockets.asyncio.client import connect
        from coordinator.asgi import application

        async def body(record, calls):
            with tempfile.TemporaryDirectory() as directory:
                private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
                name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, '127.0.0.1')])
                now = datetime.datetime.now(datetime.timezone.utc)
                cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                        .public_key(private.public_key()).serial_number(x509.random_serial_number())
                        .not_valid_before(now - datetime.timedelta(minutes=1))
                        .not_valid_after(now + datetime.timedelta(hours=1))
                        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), False)
                        .sign(private, hashes.SHA256()))
                cert_path, key_path = Path(directory) / 'cert.pem', Path(directory) / 'key.pem'
                cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
                key_path.write_bytes(private.private_bytes(serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
                listener = socket.socket()
                listener.bind(('127.0.0.1', 0))
                port = listener.getsockname()[1]
                server = uvicorn.Server(uvicorn.Config(application, host='127.0.0.1',
                    ssl_certfile=str(cert_path), ssl_keyfile=str(key_path), log_level='error',
                    access_log=False, lifespan='off', ws='websockets-sansio'))
                task = asyncio.create_task(server.serve(sockets=[listener]))
                try:
                    for _ in range(200):
                        if server.started:
                            break
                        await asyncio.sleep(0.01)
                    context = ssl.create_default_context(cafile=str(cert_path))
                    async with connect(f'wss://127.0.0.1:{port}/ws/workers/{self.worker.pk}/terminal/',
                        ssl=context, origin=f'https://127.0.0.1:{port}',
                        additional_headers={'Cookie': 'sessionid=' + self.cookie}) as ws:
                        self.assertEqual(json.loads(await ws.recv())['type'], 'ready')
                        await ws.send(json.dumps({'command': 'whoami'}))
                        self.assertEqual(json.loads(await ws.recv())['exit_code'], 0)
                finally:
                    server.should_exit = True
                    await asyncio.wait_for(task, 5)
                    listener.close()
        async_to_sync(self.real_server)(body)
