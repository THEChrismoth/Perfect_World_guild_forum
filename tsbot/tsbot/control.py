"""Применять настройки сайта в цикле бота и сообщать результат проверки."""

import os
import time

from .classes import ClassSync
from .external import inspect_server, server_info
from .query import QueryError
from .tree import channel_paths, find_channel


def selectable_groups(query, default):
    """Исключить шаблоны, гостевую группу и штатную административную группу."""
    return {
        row['sgid']: row['name'] for row in query.command('servergrouplist')
        if row.get('type') == '1' and row['sgid'] != default
        and row['name'].casefold() != 'server admin'
    }


class Controller:
    def __init__(self, bot):
        self.bot = bot
        self.classes = ClassSync()
        self.force_sync = False
        self.refresh_at = 0
        self.revision = None
        self.active = None
        self.blocked = False

    def inspect(self, options, action, report):
        """Проверить канал, группу и доступ к TS3 до смены параметров обработки."""
        bot = self.bot
        query = bot.query
        config = dict(bot.defaults)
        external = 'server_uid' in config
        protocol = config.get('protocol', 'raw') if external else 'builtin'
        client = protocol in ('voice', 'client')
        report.update(protocol=protocol, nickname=config.get('nickname') or config.get('login')
                      or os.getenv('BOT_NICKNAME', 'Бот гильдии'))
        info = server_info(query, config)
        if info['virtualserver_unique_identifier'] != bot.default_guild['server_uid']:
            raise ConnectionError('Изменился сервер TeamSpeak')
        rows = query.command('channellist')
        channels = channel_paths(rows)
        report['channels'] = {cid: ' / '.join(path) for cid, path in channels.items()}
        defaults = {
            'manage': config.get('manage', not external),
            'rooms': config.get('rooms', config.get('manage', not external)),
            'channels': config.get('channels', []) if external else [],
            'sgid': bot.default_guild.get('sgid', ''),
            'parent': config.get('parent') or find_channel(
                rows, config.get('rooms_parent', 'Гильдия / Комнаты членов гильдии')
            ) or '',
        }
        report['defaults'] = defaults
        chosen = {**defaults, **options}
        try:
            groups = {} if info.get('read_only') else selectable_groups(
                query, info['virtualserver_default_server_group']
            )
        except QueryError as error:
            groups = {}
            report['warning'] = str(error)
        report['groups'] = groups
        if client:
            if protocol == 'voice':
                if action in ('subscribe', 'reconnect', 'refresh') or chosen.get('attendance', True):
                    query.command('subscribe')
            else:
                me = query.command('whoami')[0]['clid']
                report['nickname'] = next(query.variables('client', [me], 'client_nickname'))['client_nickname']
            subscriptions = query.variables('channel', channels, 'channel_flag_are_subscribed')
            report['missing'] = [r['cid'] for r in subscriptions if r.get('channel_flag_are_subscribed') != '1']
        if chosen.get('guild_icon') and protocol == 'client':
            raise ValueError('ClientQuery не поддерживает загрузку иконок')
        if not info.get('read_only') and (chosen['manage'] or chosen['rooms'] or chosen.get('guild_icon')):
            if chosen['sgid'] not in groups:
                raise ValueError('Выберите доступную группу участников без административных прав')
        config.update(chosen)
        if not config.get('channels') or not chosen.get('attendance', True):
            config.pop('channels', None)
        if not config.get('manage') and not config.get('rooms'):
            config.pop('sgid', None)
        result = inspect_server(query, config, info=info)
        if result.get('warning'):
            report['warning'] = result['warning']
        if protocol == 'voice':
            warning = query.apply_home(chosen.get('home_channel', ''), channels, retry=action == 'save')
            if warning:
                report['home_warning'] = warning
        report['rights'] = result.get('rights', {})
        if client:
            report['note'] = 'Команды и чтение проверены. Права записи проверяются при выполнении задач.'
        if 'guild_power' in result:
            config['guild_power'] = result['guild_power']
        bot.config = config
        bot.guild = {**bot.default_guild, 'sgid': chosen['sgid']}
        bot.set_handlers()

    def poll(self):
        """Применить новую ревизию, повторить проверку после сбоя и обновлять дерево раз в минуту."""
        data = self.bot.api.control()
        revision = data['revision']
        if self.revision == revision and time.monotonic() < self.refresh_at:
            return
        action = data['action']
        report = {}
        if action == 'reconnect' and revision != self.revision:
            self.bot.reconnect()
        try:
            self.inspect(data['options'], action, report)
        except (QueryError, ValueError, KeyError, IndexError, ConnectionError) as error:
            report['error'] = str(error)
            if self.active is None and data['applied'] != data['options']:
                try:
                    self.inspect(data['applied'], '', {})
                    self.active = data['applied']
                except (QueryError, ValueError, KeyError, IndexError, ConnectionError):
                    pass
        else:
            self.active = data['options']
        self.blocked = self.active is None
        if not self.bot.api.report(revision, report)['accepted']:
            self.blocked = True
            self.refresh_at = 0
            return
        self.force_sync = not report.get('error') and self.revision != revision
        self.revision = revision
        self.refresh_at = time.monotonic() + (15 if report.get('error') else 60)
