"""Читать явку через плагин ClientQuery отдельного клиента TS3."""

from .query import ServerQuery


class ClientQuery(ServerQuery):
    def __init__(self, config):
        if config['manage'] or config.get('rooms'):
            raise ValueError('ClientQuery поддерживает только явку и привязку TS3 ID')
        super().__init__(config['host'], config['port'], delay=0)
        try:
            self.command('auth', apikey=config['api_key'])
            self.identity = self.server_identity()
        except Exception:
            self.close()
            raise

    def server_identity(self):
        """Определить сервер по адресу, порту и времени создания из текущей вкладки."""
        address = self.command('serverconnectinfo')[0]
        server = self.command('servervariable', 'virtualserver_created')[0]
        if not address.get('ip') or not address.get('port') or not server.get('virtualserver_created'):
            raise ConnectionError('Подключите клиент TS3 к серверу')
        return f"client:{address['ip']}:{address['port']}:{server['virtualserver_created']}"

    def check_server(self):
        if self.server_identity() != self.identity:
            raise ConnectionError('В клиенте TS3 сменился сервер')

    def check_subscriptions(self, channels):
        """Проверить подписку на каждый канал явки, включая вложенные."""
        for row in self.variables('channel', channels, 'channel_flag_are_subscribed'):
            if row.get('channel_flag_are_subscribed') != '1':
                raise ConnectionError(f"Подпишитесь в TS3 на канал {row['cid']}")

    def variables(self, kind, ids, properties):
        """Прочитать свойства объектов порциями и исключить неполные ответы."""
        field = 'cid' if kind == 'channel' else 'clid'
        ids = list(ids)
        for start in range(0, len(ids), 32):
            batch = ids[start:start + 32]
            if not all(value.isdecimal() for value in batch):
                raise ConnectionError('Неверный ID ClientQuery')
            args = '|'.join(f'{field}={value} {properties}' for value in batch)
            rows = self.command(kind + 'variable', args)
            if {row.get(field) for row in rows} != set(batch):
                raise ConnectionError('Неполный ответ ClientQuery')
            yield from rows

    def online_clients(self):
        """Получить UID видимых игроков и исключить самого бота."""
        me = self.command('whoami')[0]['clid']
        clients = {c['clid']: c for c in self.command('clientlist')}
        if me not in clients or me == '0':
            raise ConnectionError('Клиент TS3 отключён')
        del clients[me]
        missing = [i for i, c in clients.items() if not c.get('client_unique_identifier')]
        for row in self.variables('client', missing, 'client_unique_identifier client_type'):
            clients[row['clid']].update(row)
        self.check_server()
        players = [c for c in clients.values() if c.get('client_type', '0') == '0']
        if any(not c.get('client_unique_identifier') or not c.get('cid') for c in players):
            raise ConnectionError('ClientQuery не вернул UID или канал игрока')
        return players
