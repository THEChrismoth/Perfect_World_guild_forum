"""Проверка внешнего сервера без изменения групп и каналов."""

import json
import sys
from contextlib import closing

from .query import QueryError, connect
from .tree import channel_paths


def inspect_server(query, config):
    """Проверить сервер, выбранные каналы и права без записи на сервер."""
    info = query.command('serverinfo')[0]
    uid = info['virtualserver_unique_identifier']
    if not uid or config.get('server_uid', uid) != uid:
        raise ValueError('Изменился виртуальный сервер TeamSpeak')
    query.command('clientlist', '-uid')
    channels = channel_paths(query.command('channellist'))
    result = {'server_uid': uid, 'paths': channels}
    if 'channels' in config and (
        not config['channels'] or not set(config['channels']).issubset(channels)
    ):
        raise ValueError('Канал явки не найден')
    message = query.command('permget', permsid='i_client_private_textmessage_power')
    if not message or int(message[0]['permvalue']) <= 0:
        raise ValueError('Нет права отправки сообщений для подтверждения TS3 ID')
    if not config['manage']:
        return result

    default = info['virtualserver_default_server_group']
    groups = {
        g['sgid']: g['name'] for g in query.command('servergrouplist')
        if g.get('type') == '1' and g['sgid'] != default
    }
    result['groups'] = groups
    if 'sgid' not in config:
        return result
    if config['sgid'] not in groups or config['parent'] not in channels:
        raise ValueError('Недоступна группа или раздел личных комнат')

    def permissions(sgid):
        rows = query.list('servergrouppermlist', '-permsid', sgid=sgid)
        return {p['permsid']: int(p['permvalue']) for p in rows}

    group = permissions(config['sgid'])
    power = group.get('i_channel_join_power', 0)
    if power <= permissions(default).get('i_channel_join_power', 0):
        raise ValueError('Сила входа группы должна быть выше гостевой')
    result['guild_power'] = power
    required = {
        'b_channel_create_permanent': 1,
        'b_channel_create_child': 1,
        'b_channel_delete_permanent': 1,
        'i_channel_modify_power': 1,
        'i_permission_modify_power': 1,
        'i_group_member_add_power': max(1, group.get('i_group_needed_member_add_power', 0)),
        'i_group_member_remove_power': max(1, group.get('i_group_needed_member_remove_power', 0)),
    }
    query.command('channelinfo', cid=config['parent'])
    query.command('channelgrouplist')
    rights = query.command('permget', items=[{'permsid': name} for name in required])
    actual = {r['permsid']: int(r['permvalue']) for r in rights}
    missing = [name for name, minimum in required.items() if actual.get(name, 0) < minimum]
    if missing:
        raise ValueError('Недостаточно прав: ' + ', '.join(missing))
    return result


def login(config):
    """Открыть сессию выбранного виртуального сервера."""
    return connect(config['host'], config['port'], config['password'], None,
                   login=config['login'], sid=config['sid'], wait_seconds=0)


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


if __name__ == '__main__':
    data = json.load(sys.stdin)
    try:
        with closing(login(data)) as connection:
            print(json.dumps(inspect_server(connection, data)))
    except (OSError, QueryError, ValueError, KeyError, IndexError) as error:
        raise SystemExit(f'Проверка ServerQuery не пройдена: {error}')
