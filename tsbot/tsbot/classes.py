"""Синхронизировать декоративные группы классов с подтверждёнными игроками."""

import base64
import os
import secrets
import socket
import time
import zlib

from .query import QueryError

DECORATIVE = {
    'b_group_is_permanent', 'i_group_needed_modify_power', 'i_group_needed_member_add_power',
    'i_group_needed_member_remove_power', 'i_icon_id', 'i_group_sort_id', 'i_group_show_name_in_tree',
}


def upload_icon(bot, encoded):
    """Передать PNG по файловому протоколу TS3 и проверить сохранение."""
    raw = base64.b64decode(encoded, validate=True)
    crc = zlib.crc32(raw)
    query = bot.query
    if bot.config.get('protocol') == 'voice':
        result = query.exchange({'cmd': 'uploadIcon', 'params': {'data': encoded}})
        if int(result) & 0xffffffff != crc:
            raise ValueError('Сервер вернул другой ID иконки')
    else:
        path = f'/icon_{crc}'
        transfer = query.command('ftinitupload', cid=0, cpw='', name=path, size=len(raw),
                                 clientftfid=secrets.randbelow(65000) + 1, overwrite=1, resume=0)[0]
        host = bot.config.get('host') or os.getenv('TS3_HOST', 'teamspeak')
        with socket.create_connection((host, int(transfer['port'])), timeout=10) as sock:
            sock.sendall(transfer['ftkey'].encode('ascii') + raw)
            sock.shutdown(socket.SHUT_WR)
            sock.recv(1)
        stored = query.command('ftgetfileinfo', cid=0, cpw='', name=path)[0]
        if int(stored['size']) != len(raw):
            raise ValueError('Иконка загружена не полностью')
    return crc if crc < 2**31 else crc - 2**32


def update_icon(bot, catalog, sgid, encoded):
    """Загрузить значок только при отличии его контрольной суммы от значка группы."""
    crc = zlib.crc32(base64.b64decode(encoded, validate=True))
    if int(catalog[sgid].get('iconid', 0)) & 0xffffffff == crc:
        return False
    value = upload_icon(bot, encoded)
    bot.query.command('servergroupaddperm', sgid=sgid, permsid='i_icon_id',
                      permvalue=value, permnegated=0, permskip=0)
    return True


def check_group(query, sgid):
    """Разрешить автоматическую выдачу только групп без дополнительных привилегий."""
    permissions = query.list('servergrouppermlist', '-permsid', sgid=sgid)
    if any(row.get('permsid') not in DECORATIVE for row in permissions):
        raise ValueError(f'Группа {sgid} содержит дополнительные права. Выберите декоративную группу.')


def prepare_group(bot, code, name, plan, catalog):
    query = bot.query
    mapping = bot.config.get('mapping', {})
    selected = mapping.get(code)
    sgid = selected or plan['groups'].get(code)
    if not sgid and not bot.config.get('auto_groups'):
        return None
    if not sgid:
        if any(g['name'].casefold() == name.casefold() for g in catalog.values()):
            raise ValueError(f'Группа «{name}» уже существует. Выберите её в настройках.')
        result = query.command('servergroupadd', name=name, type=1)
        if len(result) == 1 and result[0].get('sgid') and result[0]['sgid'] not in catalog:
            sgid = result[0]['sgid']
        else:
            sgid = next((g['sgid'] for g in query.command('servergrouplist')
                         if g['name'] == name and g['type'] == '1'), None)
        if not sgid:
            raise ValueError(f'Создание группы «{name}» не подтверждено')
        plan.setdefault('actions', []).append(dict(type='create_class', sgid=sgid, code=code))
        catalog[sgid] = {'name': name}
        plan['groups'][code] = sgid
    if sgid not in catalog or sgid == bot.guild.get('sgid'):
        raise ValueError(f'Проверьте группу класса «{name}»')
    check_group(query, sgid)
    if not selected:
        plan['groups'][code] = sgid
    encoded = plan['icons'].get(code)
    if encoded and not selected and update_icon(bot, catalog, sgid, encoded):
        plan.setdefault('actions', []).append(dict(type='class_icon', sgid=sgid, code=code))
    return sgid


def reconcile(bot, uid, wanted, assignments, actions):
    """Снять ранее выданную группу и сохранить назначения других администраторов."""
    query = bot.query
    current = assignments.get(uid)
    db_id = query.command('clientgetdbidfromuid', cluid=uid)[0]['cldbid']
    groups = {g['sgid'] for g in query.list('servergroupsbyclientid', cldbid=db_id)}
    if current and current != wanted:
        if current in groups and current != bot.guild.get('sgid'):
            query.command('servergroupdelclient', sgid=current, cldbid=db_id)
            if any(g['sgid'] == current for g in query.list('servergroupsbyclientid', cldbid=db_id)):
                raise ValueError('Сервер не подтвердил снятие группы')
            actions.append(dict(type='revoke_class', sgid=current, uid=uid))
        assignments.pop(uid)
    if wanted and wanted not in groups:
        query.command('servergroupaddclient', sgid=wanted, cldbid=db_id)
        if not any(g['sgid'] == wanted for g in query.list('servergroupsbyclientid', cldbid=db_id)):
            raise ValueError('Сервер не подтвердил выдачу группы')
        actions.append(dict(type='grant_class', sgid=wanted, uid=uid))
        assignments[uid] = wanted


class ClassSync:
    """Обрабатывать небольшие части списка между опросами сайта."""

    def __init__(self):
        self.due = 0
        self.plan = None
        self.previous = {}

    def tick(self, bot, revision, force=False):
        if not (bot.config.get('classes') or bot.config.get('guild_icon')):
            self.plan = None
            self.previous = {}
            return
        if force:
            self.plan = None
            self.previous = {}
            self.due = 0
        if self.plan is None:
            if time.monotonic() < self.due:
                return
            plan = bot.api.classes()
            if not plan.get('enabled') or plan['revision'] != revision:
                return
            plan['actions'] = []
            self.plan = plan
            self.errors = [plan['icon_error']] if plan.get('icon_error') else []
            self.resolved = {}
            self.pending = list(plan['names'])
            self.users = sorted(set(plan['members']) | set(plan['assignments'])) if self.pending else []
            self.previous = {uid: self.previous[uid] for uid in self.users if uid in self.previous}
            self.catalog = None
        plan = self.plan
        if plan['revision'] != revision:
            self.plan = None
            return
        query = bot.query
        try:
            if self.catalog is None:
                info = query.command('serverinfo')[0]
                if info['virtualserver_unique_identifier'] != bot.guild['server_uid']:
                    raise ValueError('Изменился сервер TS3')
                self.catalog = {g['sgid']: g for g in query.command('servergrouplist')
                                if g.get('type') == '1' and g['sgid'] != info['virtualserver_default_server_group']}
                if bot.config.get('guild_icon') and plan.get('guild_icon'):
                    sgid = bot.guild['sgid']
                    try:
                        if sgid not in self.catalog:
                            raise ValueError('Группа гильдии недоступна')
                        if update_icon(bot, self.catalog, sgid, plan['guild_icon']):
                            plan['actions'].append(dict(type='guild_icon', sgid=sgid))
                    except (QueryError, ValueError, KeyError, IndexError, OSError) as error:
                        if isinstance(error, QueryError) and error.error_id == 2568:
                            self.errors.append('Недостаточно прав для изменения иконки группы гильдии')
                        else:
                            self.errors.append(f'Иконка гильдии: {error}')
            deadline = time.monotonic() + 2
            while self.pending and time.monotonic() < deadline:
                code = self.pending.pop(0)
                try:
                    self.resolved[code] = prepare_group(bot, code, plan['names'][code], plan, self.catalog)
                except (QueryError, ValueError, KeyError, IndexError, OSError) as error:
                    self.errors.append(f"{plan['names'][code]}: {error}")
            while not self.pending and self.users and time.monotonic() < deadline:
                uid = self.users.pop(0)
                code = plan['members'].get(uid)
                if code and code not in self.resolved:
                    continue
                target = self.resolved.get(code)
                if uid not in self.previous or target != self.previous[uid]:
                    if not target and uid not in plan['assignments']:
                        continue
                    reconcile(bot, uid, target, plan['assignments'], plan['actions'])
                    self.previous[uid] = target
        except (QueryError, ValueError, KeyError, IndexError, OSError) as error:
            self.errors.append(str(error))
            if self.catalog is None:
                self.pending.clear()
                self.users.clear()
        remaining = len(self.pending) + len(self.users)
        result = bot.api.classes({
            'cursor': plan.get('cursor', 0), 'actions': plan['actions'],
            'revision': revision, 'groups': plan['groups'], 'assignments': plan['assignments'],
            'status': {'remaining': remaining, 'assigned': len(plan['assignments']),
                       'error': ' · '.join(self.errors[:3])},
        })
        plan['actions'] = []
        plan['cursor'] = result.get('cursor', 0)
        if not remaining or not result['accepted']:
            self.plan = None
            self.due = time.monotonic() + 30
