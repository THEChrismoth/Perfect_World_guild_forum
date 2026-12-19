"""Подключение к ServerQuery через системный клиент OpenSSH."""

import base64
import hashlib
import os
import socket
import subprocess
import tempfile
from pathlib import Path

from .query import COMMAND_DELAY, ServerQuery


def scan_key(host, port):
    """Получить ключ для сверки с отпечатком от администратора."""
    if not host or host.startswith('-') or any(c.isspace() for c in host):
        raise ValueError('Некорректный хост SSH')
    # TS3 может ждать приветствия клиента раньше своего, поэтому используем
    # обычный обмен OpenSSH. До сверки ключа не отправляем данные для входа.
    with tempfile.TemporaryDirectory() as directory:
        capture = Path(directory, 'capture')
        capture.write_text(
            '#!/bin/sh\nif [ "$1" = HOSTNAME ]; then printf "%s %s\\n" "$2" "$3" > public_key; fi\n',
            encoding='ascii',
        )
        capture.chmod(0o700)
        subprocess.run(
            ['ssh', '-F', '/dev/null', '-T', '-o', 'ConnectTimeout=12',
             '-o', 'BatchMode=yes', '-o', 'PreferredAuthentications=none',
             '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile=/dev/null',
             '-o', 'GlobalKnownHostsFile=/dev/null',
             '-o', f'KnownHostsCommand={capture} %I %t %K',
             '-p', str(port), '--', host],
            cwd=directory, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
        )
        public = Path(directory, 'public_key')
        if not public.is_file():
            raise ConnectionError('Не удалось получить ключ SSH. Проверьте адрес и порт ServerQuery.')
        kind, encoded = public.read_text(encoding='ascii').split()
        digest = hashlib.sha256(base64.b64decode(encoded, validate=True)).digest()
        return {
            'key': f'{kind} {encoded}',
            'fingerprint': 'SHA256:' + base64.b64encode(digest).decode().rstrip('='),
        }


class SSHQuery(ServerQuery):
    def __init__(self, config):
        self.delay = COMMAND_DELAY
        self.buffer = b''
        self.process = None
        self.sock, peer = socket.socketpair()
        self.sock.settimeout(25)
        try:
            with peer, tempfile.TemporaryDirectory() as directory:
                known = Path(directory, 'known_hosts')
                known.write_text('ts-query ' + config['ssh_key'] + '\n', encoding='ascii')
                ask = Path(directory, 'askpass')
                ask.write_text('#!/bin/sh\nprintf "%s\\n" "$QUERY_PASSWORD"\n', encoding='ascii')
                ask.chmod(0o700)
                self.process = subprocess.Popen(
                    [
                        'ssh', '-F', '/dev/null', '-T', '-o', 'ConnectTimeout=12',
                        '-o', 'HostKeyAlias=ts-query', '-o', 'StrictHostKeyChecking=yes',
                        '-o', f'UserKnownHostsFile={known}', '-o', 'GlobalKnownHostsFile=/dev/null',
                        '-o', 'PreferredAuthentications=password', '-o', 'NumberOfPasswordPrompts=1',
                        '-p', str(config['port']), '-l', config['login'], '--', config['host'],
                    ],
                    stdin=peer, stdout=peer,
                    env={'PATH': os.environ['PATH'], 'SSH_ASKPASS': str(ask),
                         'SSH_ASKPASS_REQUIRE': 'force', 'QUERY_PASSWORD': config['password']},
                )
                peer.close()
                # Дождаться аутентификации до удаления файлов. Приветствие может отличаться.
                self.command('whoami')
        except Exception:
            self.close()
            raise

    def close(self):
        super().close()
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
