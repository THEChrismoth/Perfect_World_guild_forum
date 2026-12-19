"""Подключение к HTTP API TeamSpeak 3."""

import http.client
import json
import time
from urllib.parse import urlencode

from .query import COMMAND_DELAY, FLOOD_ERROR, FLOOD_RETRIES, QueryError, ServerQuery

OUT_OF_SCOPE = 5120
READ_NOTICE = (
    'WebQuery ограничен чтением. Доступна явка игроков с подтверждённым TS3 ID. '
    'Для привязки новых игроков, групп и комнат нужен ключ manage.'
)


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
        for attempt in range(FLOOD_RETRIES + 1):
            try:
                return self._post(cmd, path, body)
            except QueryError as error:
                if error.error_id != FLOOD_ERROR or attempt == FLOOD_RETRIES:
                    raise
                time.sleep(3.5)

    def _post(self, cmd, path, body):
        """Отправить один запрос без повторов при потере ответа."""
        time.sleep(COMMAND_DELAY)
        try:
            self.http.request('POST', path, json.dumps(body), self.headers)
            response = self.http.getresponse()
            raw = response.read()
            if response.status in (401, 403):
                try:
                    status = json.loads(raw)['status']
                    if int(status['code']) == OUT_OF_SCOPE:
                        raise QueryError(OUT_OF_SCOPE, f'WebQuery {cmd}: {READ_NOTICE}')
                except (KeyError, ValueError, TypeError):
                    pass
                raise ConnectionError(
                    f'WebQuery {cmd}: HTTP {response.status}. Проверьте API-ключ и его права.'
                )
            if response.status != 200:
                raise ConnectionError(f'WebQuery {cmd}: HTTP {response.status}')
            data = json.loads(raw)
            code = int(data['status']['code'])
            if code:
                raise QueryError(code, f"{cmd}: {data['status'].get('message', 'ошибка')}")
            if cmd in ('clientlist', 'serverinfo', 'channellist', 'whoami') and not data.get('body'):
                raise ConnectionError(f'Пустой ответ WebQuery на {cmd}')
            return [{k: str(v) for k, v in row.items()} for row in data.get('body') or []]
        except (http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
            raise ConnectionError(f'Некорректный ответ WebQuery на {cmd}') from None
        finally:
            self.close()
