"""Управлять сервером через плагин ClientQuery отдельного клиента TS3."""

import secrets
import time

from .query import QueryError, ServerQuery, parse_item


# Некоторые версии плагина присылают результат отдельно от подтверждения команды.
EVENTS = {
    'servergrouplist': 'notifyservergrouplist',
    'servergrouppermlist': 'notifyservergrouppermlist',
    'clientgetdbidfromuid': 'notifyclientdbidfromuid',
    'servergroupsbyclientid': 'notifyservergroupsbyclientid',
    'channelgrouplist': 'notifychannelgrouplist',
    'channelgroupclientlist': 'notifychannelgroupclientlist',
    'channelpermlist': 'notifychannelpermlist',
}
WRITES = {'servergroupaddclient', 'servergroupdelclient', 'channelcreate', 'channeldelete',
          'channeladdperm', 'setclientchannelgroup', 'channeledit'}


class SubscriptionError(ConnectionError):
    """Сообщить об отсутствии подписки на канал явки."""

    def __init__(self, missing):
        self.missing = missing
        super().__init__('Нет подписки на каналы TS3: ' + ', '.join(missing))


class ClientQuery(ServerQuery):
    def __init__(self, config):
        self.event = None
        super().__init__(config['host'], config['port'], delay=0)
        try:
            self.command('auth', apikey=config['api_key'])
            self.nickname = config.get('bot_nickname')
            if self.nickname:
                self.select_bot(config['server_uid'])
            self.identity = self.server_identity()
        except Exception:
            self.close()
            raise

    def select_bot(self, identity):
        """Выбрать подключение бота независимо от активной вкладки пользователя."""
        for handler in self.command('serverconnectionhandlerlist'):
            self.command('use', schandlerid=handler['schandlerid'])
            try:
                if self.server_identity() == identity and self.is_bot():
                    return
            except (QueryError, IndexError, KeyError):
                continue
        raise ConnectionError('Не найдена вкладка клиента бота на заданном сервере')

    def is_bot(self):
        me = self.command('whoami')[0]['clid']
        return next(self.variables('client', [me], 'client_nickname'))['client_nickname'] == self.nickname

    def _read_line(self):
        line = super()._read_line()
        if self.event and line.startswith(self.event + ' '):
            self.events.extend(parse_item(item) for item in line.split(' ', 1)[1].split('|'))
        return line

    def request_rows(self, cmd, *flags, **params):
        """Получить прямой ответ либо дождаться соответствующего события плагина."""
        super().command('clientnotifyregister', schandlerid=0, event='any')
        self.events = []
        self.event = EVENTS[cmd]
        try:
            rows = super().command(cmd, *flags, **params)
            for _ in range(10):
                if rows or self.events:
                    break
                time.sleep(0.2)
                super().command('whoami')
        finally:
            super().command('clientnotifyunregister')
            self.event = None
        self.check_server()
        rows = rows or self.events
        if not rows:
            raise QueryError(-1, f'ClientQuery не подтвердил {cmd}. Проверьте права клиента')
        for row in rows:
            for field in ('cluid', 'cldbid', 'sgid', 'cid'):
                if field in params and field in row and row[field] != str(params[field]):
                    raise QueryError(-1, f'Ответ {cmd} относится к другому объекту')
            if cmd == 'clientgetdbidfromuid' and not row.get('cldbid', '').isdecimal():
                raise QueryError(-1, 'Клиент не вернул ID игрока')
        if cmd == 'clientgetdbidfromuid':
            uid = rows[0].get('cluid') or rows[0].get('client_unique_identifier')
            if (uid or rows is self.events) and uid != params['cluid']:
                raise QueryError(-1, 'Не подтверждён UID игрока')
        if cmd == 'clientgetdbidfromuid' and len(rows) != 1:
            raise QueryError(-1, 'Неоднозначный ID игрока')
        return rows

    def command(self, cmd, *flags, items=None, **params):
        if cmd == 'serverinfo':
            self.check_server()
            info = super().command('servervariable', 'virtualserver_default_server_group')[0]
            return [dict(info, virtualserver_unique_identifier=self.identity)]
        if cmd == 'channelinfo':
            self.check_server()
            matches = [c for c in self.command('channellist') if c['cid'] == str(params['cid'])]
            if not matches:
                raise QueryError(768, 'Канал не найден')
            return matches
        if cmd in EVENTS:
            return self.request_rows(cmd, *flags, **params)
        if cmd in WRITES:
            self.check_server()
        return super().command(cmd, *flags, items=items, **params)

    def check_capabilities(self, config):
        """Проверить доступность команд без пробных изменений на сервере."""
        commands = {'clientgetdbidfromuid'}
        if config['manage']:
            me = self.command('whoami')[0]['clid']
            account = next(self.variables('client', [me], 'client_database_id client_unique_identifier'))
            db_id = self.command('clientgetdbidfromuid', cluid=account['client_unique_identifier'])[0]['cldbid']
            if db_id != account['client_database_id']:
                raise ValueError('Не удалось подтвердить ID клиента бота')
            self.command('servergroupsbyclientid', cldbid=db_id)
            commands.update(('servergroupaddclient', 'servergroupdelclient', 'servergroupsbyclientid'))
        if config.get('rooms'):
            commands.update(('channelcreate', 'channeldelete', 'channeledit', 'channeladdperm',
                             'channelpermlist', 'setclientchannelgroup', 'channelgroupclientlist'))
        for cmd in sorted(commands):
            self.command('help', cmd)

    def wait_for(self, read, action):
        """Дождаться подтверждения операции со стороны сервера."""
        for _ in range(5):
            time.sleep(0.3)
            self.check_server()
            result = read()
            if result:
                return result
        raise QueryError(-1, f'Сервер не подтвердил действие «{action}». Проверьте права бота')

    def set_membership(self, sgid, db_id, grant):
        def matches():
            groups = self.command('servergroupsbyclientid', cldbid=db_id)
            if any('sgid' not in g for g in groups):
                raise QueryError(-1, 'Не удалось прочитать группы игрока')
            return any(g['sgid'] == sgid for g in groups) == grant

        if not matches():
            action = 'servergroupaddclient' if grant else 'servergroupdelclient'
            self.command(action, sgid=sgid, cldbid=db_id)
            self.wait_for(matches, action)

    def create_private(self, parent, name, permissions):
        """Закрыть комнату паролем до подтверждения всех прав доступа."""
        password = secrets.token_hex(12)
        marker = secrets.token_hex(12)
        rows = self.command('channelcreate', cpid=parent, channel_name=name, channel_topic=marker,
                            channel_password=password, channel_flag_permanent=1)

        def created():
            for c in self.command('channellist'):
                if c['pid'] == parent and c['channel_name'] == name:
                    if rows and rows[0].get('cid') != c['cid']:
                        raise QueryError(-1, 'ID новой комнаты не совпадает')
                    if next(self.variables('channel', [c['cid']], 'channel_topic')).get('channel_topic') == marker:
                        return c['cid']

        cid = self.wait_for(created, 'создание комнаты')

        def protected():
            assigned = self.command('channelpermlist', '-permsid', cid=cid)
            values = {p.get('permsid'): p.get('permvalue') for p in assigned}
            return all(values.get(p['permsid']) == str(p['permvalue']) for p in permissions)

        try:
            self.command('channeladdperm', cid=cid, items=permissions)
            self.wait_for(protected, 'права комнаты')
        except QueryError:
            # Удалять только пустую комнату, созданную этим запросом.
            if created() == cid:
                self.command('channeldelete', cid=cid, force=0)
            raise
        self.command('channeledit', cid=cid, channel_password='', channel_topic='')
        self.wait_for(lambda: next(self.variables('channel', [cid], 'channel_flag_password'))
                      .get('channel_flag_password') == '0', 'открытие комнаты')
        return cid

    def server_identity(self):
        """Определить сервер по адресу, порту и времени создания из текущей вкладки."""
        address = self.command('serverconnectinfo')[0]
        server = self.command('servervariable', 'virtualserver_created')[0]
        if not address.get('ip') or not address.get('port') or not server.get('virtualserver_created'):
            raise ConnectionError('Подключите клиент TS3 к серверу')
        return f"client:{address['ip']}:{address['port']}:{server['virtualserver_created']}"

    def check_server(self):
        if self.server_identity() != self.identity or (self.nickname and not self.is_bot()):
            raise ConnectionError('В клиенте TS3 сменился сервер')

    def check_subscriptions(self, channels):
        """Проверить подписку на каждый канал явки, включая вложенные."""
        rows = self.variables('channel', channels, 'channel_flag_are_subscribed')
        subscribed = {row['cid'] for row in rows if row.get('channel_flag_are_subscribed') == '1'}
        missing = sorted(set(channels) - subscribed)
        if missing:
            raise SubscriptionError(missing)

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
