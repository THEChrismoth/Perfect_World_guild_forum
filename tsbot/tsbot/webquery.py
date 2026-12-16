"""Подключение к HTTP API TeamSpeak 3."""

import http.client
import json
import time
from urllib.parse import urlencode

from .query import COMMAND_DELAY, QueryError, ServerQuery


class WebQuery(ServerQuery):
    def __init__(self, config):
        connection = http.client.HTTPSConnection if config.get('tls', True) else http.client.HTTPConnection
        self.http = connection(config['host'], config['port'], timeout=15)
        self.headers = {'x-api-key': config['api_key'], 'Content-Type': 'application/json'}
        self.prefix = ''
        if 'sid' in config:
            self.prefix = f"/{int(config['sid'])}"
        elif 'voice_port' in config:
            self.prefix = f"/byport/{int(config['voice_port'])}"

    def close(self):
        self.http.close()

    def command(self, cmd, *flags, items=None, **params):
        """Передать параметры в теле POST, флаги в URL и проверить статус TS3."""
        if cmd != 'serverlist' and not self.prefix:
            raise ConnectionError('Выберите виртуальный сервер WebQuery')
        path = f'{self.prefix}/{cmd}'
        if flags:
            path += '?' + urlencode(dict.fromkeys(flags, ''))
        body = [{**params, **item} for item in items] if items else params
        time.sleep(COMMAND_DELAY)
        try:
            self.http.request('POST', path, json.dumps(body), self.headers)
            response = self.http.getresponse()
            raw = response.read()
            if response.status != 200:
                raise ConnectionError(f'WebQuery {cmd}: HTTP {response.status}')
            data = json.loads(raw)
            code = int(data['status']['code'])
            if code:
                raise QueryError(code, f"{cmd}: {data['status'].get('message', 'ошибка')}")
            if cmd in ('clientlist', 'serverinfo', 'channellist') and not data.get('body'):
                raise ConnectionError(f'Пустой ответ WebQuery на {cmd}')
            return [{k: str(v) for k, v in row.items()} for row in data.get('body') or []]
        except (http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
            raise ConnectionError(f'Некорректный ответ WebQuery на {cmd}') from None
        finally:
            self.close()
