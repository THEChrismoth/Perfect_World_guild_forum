"""Подключать автономного клиента TS3 через закрытые каналы процесса."""

import json
import subprocess
from pathlib import Path

from .clientquery import ClientQuery
from .query import QueryError, build_command


class VoiceQuery(ClientQuery):
    def __init__(self, config):
        self.process = subprocess.Popen(
            ['node', str(Path(__file__).resolve().parents[1] / 'voice' / 'client.mjs')],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding='utf-8',
        )
        try:
            self.info = self.exchange(config)
            self.identity = self.info.get('virtualserver_unique_identifier')
        except Exception:
            self.close()
            raise

    def close(self):
        try:
            self.process.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process.stdout.close()

    def exchange(self, data):
        self.process.stdin.write(json.dumps(data) + '\n')
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line:
            raise ConnectionError('Автономный клиент TS3 отключился')
        response = json.loads(line)
        if 'error' in response:
            code = response['error']
            if code == 521:
                raise QueryError(code, 'Ник уже занят. Дождитесь выхода прежнего клиента TS3')
            if code == 1028:
                raise QueryError(code, 'Неверный пароль сервера TS3')
            raise QueryError(code, f"TS3: ошибка команды {data.get('cmd', 'подключения')}")
        return response['result']

    def command(self, cmd, *flags, items=None, **params):
        rows = self.exchange(dict(cmd=cmd, line=build_command(cmd, flags, items, **params),
                                  cid=params.get('cid'), params=params))
        if cmd == 'channelinfo' and not rows:
            raise QueryError(768, 'Канал не найден')
        if cmd in ('clientgetdbidfromuid', 'servergroupsbyclientid') and not rows:
            raise QueryError(-1, 'Не получены данные игрока')
        return rows

    def variables(self, kind, ids, properties):
        if kind != 'channel':
            raise ValueError('Ожидались свойства каналов')
        return iter(self.exchange(dict(cmd='channelvariable', ids=list(ids))))

    def check_server(self):
        if self.command('serverinfo')[0]['virtualserver_unique_identifier'] != self.identity:
            raise ConnectionError('Изменился голосовой сервер')

    def online_clients(self):
        me = self.command('whoami')[0]['clid']
        clients = [c for c in self.command('clientlist') if c['clid'] != me and c['client_type'] == '0']
        if any(not c.get('client_unique_identifier') for c in clients):
            raise ConnectionError('Не удалось определить UID игрока')
        return clients

    def check_capabilities(self, config):
        if config['manage']:
            db_id = self.command('clientgetdbidfromuid', cluid=self.info['uid'])[0]['cldbid']
            self.command('servergroupsbyclientid', cldbid=db_id)
