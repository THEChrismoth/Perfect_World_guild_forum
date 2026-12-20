"""Проверка внешнего сервера без изменения групп и каналов."""

import json
import os
import subprocess
import sys
from contextlib import closing

from .clientquery import ClientQuery, SubscriptionError
from .query import QueryError, connect
from .ssh import SSHQuery, scan_key
from .tree import attendance_channels, channel_paths
from .voice import VoiceQuery
from .webquery import OUT_OF_SCOPE, READ_NOTICE, WebQuery


def server_info(query, config):
    """Получить UID через whoami, если область ключа WebQuery исключает serverinfo."""
    try:
        return query.command('serverinfo')[0]
    except QueryError as error:
        if config.get('protocol') != 'web' or error.error_id != OUT_OF_SCOPE:
            raise
    return dict(query.command('whoami')[0], read_only=True)


def inspect_server(query, config, *, info=None):
    """Проверить сервер, выбранные каналы и права без записи на сервер."""
    client = config.get('protocol') in ('client', 'voice')
    if client:
        uid = query.identity
    else:
        if info is None:
            info = server_info(query, config)
        uid = info.get('virtualserver_unique_identifier')
    if not uid or config.get('server_uid', uid) != uid:
        raise ValueError('Изменился виртуальный сервер TeamSpeak')
    rows = query.command('channellist')
    channels = channel_paths(rows)
    result = {'server_uid': uid, 'paths': channels}
    if not client and info.get('read_only'):
        if any(config.get(key) for key in ('manage', 'rooms', 'classes', 'guild_icon')):
            raise ValueError(READ_NOTICE)
        result['warning'] = READ_NOTICE
    if 'channels' in config and (
        not config['channels'] or not set(config['channels']).issubset(channels)
    ):
        raise ValueError('Канал явки не найден')
    if client:
        if config.get('protocol') == 'voice':
            result['bot_uid'] = query.info['uid']
        query.online_clients()
        if 'channels' in config:
            try:
                query.check_subscriptions(attendance_channels(rows, config['channels']))
            except SubscriptionError as error:
                error.paths = channels
                raise
        if not config['manage'] and not config.get('rooms'):
            return result
        info = query.command('serverinfo')[0]
    else:
        query.command('clientlist', '-uid')
        if info.get('read_only'):
            return result
        message = query.command('permget', permsid='i_client_private_textmessage_power')
        if not message or int(message[0]['permvalue']) <= 0:
            raise ValueError('Для подтверждения TS3 ID требуется i_client_private_textmessage_power выше 0')
        result['rights'] = {'i_client_private_textmessage_power': int(message[0]['permvalue'])}
    rooms = config.get('rooms', config['manage'])
    if not config['manage'] and not rooms:
        return result

    default = info['virtualserver_default_server_group']
    groups = {
        g['sgid']: g['name'] for g in query.command('servergrouplist')
        if g.get('type') == '1' and g['sgid'] != default
    }
    result['groups'] = groups
    if 'sgid' not in config:
        return result
    if config['sgid'] not in groups or (rooms and config.get('parent') not in channels):
        raise ValueError('Недоступна группа или раздел личных комнат')

    def permissions(sgid):
        rows = query.list('servergrouppermlist', '-permsid', sgid=sgid)
        if client and any('permsid' not in p for p in rows):
            raise ValueError('Плагин не вернул имена прав группы. Отключите личные комнаты.')
        return {p['permsid']: int(p['permvalue']) for p in rows}

    if client:
        query.check_capabilities(config)
    group = permissions(config['sgid']) if rooms or not client else {}
    required = {}
    if rooms:
        power = group.get('i_channel_join_power', 0)
        if power <= permissions(default).get('i_channel_join_power', 0):
            raise ValueError('Сила входа группы должна быть выше гостевой')
        result['guild_power'] = power
        required.update({
            'b_channel_create_permanent': 1,
            'b_channel_create_child': 1,
            'b_channel_delete_permanent': 1,
            'i_channel_modify_power': 1,
            'i_permission_modify_power': 1,
        })
        query.command('channelinfo', cid=config['parent'])
        query.command('channelgrouplist')
    if config['manage']:
        for action in ('add', 'remove'):
            required[f'i_group_member_{action}_power'] = max(
                1, group.get(f'i_group_needed_member_{action}_power', 0)
            )
    if client:
        return result  # ClientQuery не предоставляет permget для действующих прав.
    rights = query.command('permget', items=[{'permsid': name} for name in required])
    actual = {r['permsid']: int(r['permvalue']) for r in rights}
    result['rights'].update(actual)
    missing = [
        f"{name} (есть {actual.get(name, 0)}, нужно {minimum})"
        for name, minimum in required.items() if actual.get(name, 0) < minimum
    ]
    if missing:
        raise ValueError('Недостаточно прав: ' + ', '.join(missing))
    return result


def login(config):
    """Открыть сессию выбранного виртуального сервера."""
    protocol = config.get('protocol', 'raw')
    if protocol == 'web':
        return WebQuery(config)
    if protocol == 'voice':
        return VoiceQuery(config)
    if protocol == 'client':
        return ClientQuery(config)
    if protocol == 'ssh':
        query = SSHQuery(config)
    elif protocol == 'raw':
        query = connect(config['host'], config['port'], config['password'], None,
                        login=config['login'], sid=None, wait_seconds=0)
    else:
        raise ValueError('Неизвестный протокол TS3')
    try:
        if 'sid' in config:
            query.command('use', sid=config['sid'])
        elif 'voice_port' in config:
            query.command('use', port=config['voice_port'])
        return query
    except Exception:
        query.close()
        raise


def list_servers(query):
    """Получить запущенные серверы или предложить выбор по голосовому порту."""
    try:
        rows = query.list('serverlist')
    except QueryError as error:
        if error.error_id != 2568 and not (
            isinstance(query, WebQuery) and error.error_id == OUT_OF_SCOPE
        ):
            raise
        return []
    return [
        {
            'id': int(row['virtualserver_id']),
            'name': row.get('virtualserver_name', ''),
            'port': int(row['virtualserver_port']),
            'online': row.get('virtualserver_clientsonline', '?'),
            'limit': row.get('virtualserver_maxclients', '?'),
        }
        for row in rows if row.get('virtualserver_status', 'online') == 'online'
    ]


def open_external(config):
    """Повторить проверку при каждом подключении."""
    query = login(config)
    try:
        result = inspect_server(query, config)
        if 'guild_power' in result:
            config['guild_power'] = result['guild_power']
        return query
    except Exception:
        query.close()
        raise


def inspect_voice(query, data):
    """Повторять проверку после выдачи прав без выхода из TeamSpeak."""
    refresh = False
    while True:
        try:
            if refresh:
                query.command('subscribe')
            result = inspect_server(query, data)
            if 'channels' in data:
                return result
            data['server_uid'] = result['server_uid']
            request = dict(select=result)
        except QueryError as error:
            if error.error_id != 2568:
                raise
            request = dict(permission_error=f'Недостаточно прав. {error}', bot_uid=query.info['uid'])
        except SubscriptionError as error:
            request = dict(permission_error='Нет подписки на каналы явки. Выдайте права и нажмите Enter '
                                            'для повторной проверки или измените выбор.',
                           bot_uid=query.info['uid'], paths=error.paths, missing=error.missing)
            refresh = True
        print(json.dumps(request), flush=True)
        line = sys.stdin.readline()
        if not line:
            raise SystemExit(1)
        reply = json.loads(line)
        for key in ('channels', 'parent', 'sgid'):
            if key in reply:
                data[key] = reply[key]


def probe(data, *, interactive=False):
    if data.get('action') == 'key':
        return scan_key(data['host'], data['port'])
    with closing(login(data)) as connection:
        if data.get('protocol') == 'voice' and data.get('action') == 'identity':
            return connection.info
        if data.get('action') == 'list':
            return {'servers': list_servers(connection)}
        if interactive and data.get('protocol') == 'voice':
            return inspect_voice(connection, data)
        return inspect_server(connection, data)


if __name__ == '__main__':
    try:
        if '--builtin' in sys.argv:
            data = dict(host=os.getenv('TS3_HOST', 'teamspeak'), port=10011, sid=1,
                        login='serveradmin', password=os.environ['TS3_SERVERADMIN_PASSWORD'],
                        manage=False)
        elif '--interactive' in sys.argv:
            data = json.loads(sys.stdin.readline())
        else:
            data = json.load(sys.stdin)
        print(json.dumps(probe(data, interactive='--interactive' in sys.argv)))
    except (OSError, QueryError, ValueError, KeyError, IndexError, subprocess.TimeoutExpired) as error:
        raise SystemExit(f'Проверка TeamSpeak не пройдена: {error}')
