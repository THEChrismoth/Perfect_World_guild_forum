"""Составить список классов участников с подтверждёнными идентификаторами."""

import base64
import io
from functools import lru_cache

from django.contrib.staticfiles import finders
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from PIL import Image

from core.models import SiteSettings
from profiles.models import CLASS_ICONS, Profile
from .api import _json_body, bot_api
from .models import BotControl, GUILD_GROUP, TsLink, TsTask


@lru_cache(maxsize=32)
def icon(code):
    """Подготовить PNG размером 16 на 16 пикселей для TS3."""
    return png_icon(finders.find(CLASS_ICONS[code]))


def site_icon():
    """Прочитать текущую иконку без кеширования замен файла под прежним именем."""
    favicon = SiteSettings.load().favicon
    if not favicon:
        return png_icon(finders.find('favicon.ico'))
    with favicon.open('rb') as stream:
        return png_icon(stream)


def png_icon(file):
    """Уменьшить значок до размера TeamSpeak с сохранением прозрачности."""
    with Image.open(file, formats=('PNG', 'ICO')) as source:
        image = source.convert('RGBA').resize((16, 16), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, format='PNG', optimize=True)
    return base64.b64encode(buf.getvalue()).decode('ascii')


def participants():
    links = TsLink.objects.filter(status='verified', user__is_active=True).filter(
        Q(user__groups__name=GUILD_GROUP) | Q(user__is_superuser=True)
    )
    return dict(links.values_list('uid', 'user__profile__player_class').distinct())


@bot_api
@require_http_methods(['GET', 'POST'])
def classes(request):
    row = BotControl.current()
    if request.method == 'GET':
        classes_enabled = row.applied.get('classes')
        if not classes_enabled and not row.applied.get('guild_icon'):
            return JsonResponse({'enabled': False})
        extra = {}
        if row.applied.get('guild_icon'):
            try:
                extra['guild_icon'] = site_icon()
            except (OSError, ValueError, Image.DecompressionBombError, SyntaxError):
                extra['icon_error'] = 'Не удалось прочитать иконку сайта. Загрузите PNG или ICO.'
        return JsonResponse({
            **extra,
            'enabled': True,
            'revision': row.revision,
            'cursor': row.sync_status.get('cursor', 0),
            'groups': row.class_groups,
            'assignments': row.assignments,
            'members': participants() if classes_enabled else {},
            'names': dict(Profile.CLASS_CHOICES) if classes_enabled else {},
            'icons': {key: icon(key) for key, _ in Profile.CLASS_CHOICES}
            if classes_enabled and row.applied.get('icons') else {},
        })
    data = _json_body(request)
    if not isinstance(data, dict) or not all(isinstance(data.get(k), dict)
                                            for k in ('groups', 'assignments', 'status')):
        return JsonResponse({'error': 'Некорректная синхронизация'}, status=400)
    actions = data.get('actions', [])
    if not isinstance(actions, list) or not all(valid_action(item) for item in actions):
        return JsonResponse({'error': 'Некорректные действия бота'}, status=400)
    return save_report(row.pk, data, actions)


def valid_action(item):
    """Разрешить только операции синхронизации классов."""
    if not isinstance(item, dict) or not isinstance(item.get('sgid'), str) or not item['sgid'].isdigit():
        return False
    if item.get('type') == 'guild_icon':
        return True
    if item.get('type') in ('grant_class', 'revoke_class'):
        return isinstance(item.get('uid'), str) and 0 < len(item['uid']) <= 64
    return (item.get('type') in ('create_class', 'class_icon')
            and isinstance(item.get('code'), str) and item['code'] in CLASS_ICONS)


@transaction.atomic
def save_report(key, data, actions):
    """Сохранить назначения и журнал одной транзакцией без повторов при повторной доставке."""
    row = BotControl.objects.select_for_update().get(pk=key)
    cursor = row.sync_status.get('cursor', 0)
    classes_enabled = row.applied.get('classes')
    guild_icon = row.applied.get('guild_icon')
    if (row.revision != data.get('revision') or not (classes_enabled or guild_icon)
            or data.get('cursor', cursor if not actions else None) != cursor):
        return JsonResponse({'accepted': False})
    now = timezone.now()
    names = dict(Profile.CLASS_CHOICES)
    codes = {group: code for code, group in data['groups'].items() if isinstance(group, str)}
    codes.update({group: code for code, group in row.applied.get('mapping', {}).items()})
    uids = {a['uid'] for a in actions if a['type'] in ('grant_class', 'revoke_class')}
    users = dict(TsLink.objects.filter(uid__in=uids, status='verified').values_list('uid', 'user_id'))
    entries = []
    for item in actions:
        group = item['sgid']
        if item['type'] == 'guild_icon':
            if not guild_icon or group != row.applied.get('sgid'):
                return JsonResponse({'accepted': False})
            entries.append(TsTask(server_key=key, type='guild_icon', payload={'sgid': group},
                                  status='done', finished_at=now))
            continue
        if not classes_enabled:
            return JsonResponse({'accepted': False})
        assignment = item['type'] in ('grant_class', 'revoke_class')
        code = codes.get(group) if assignment else item['code']
        payload = dict(sgid=group, class_name=names.get(code) or row.report.get('groups', {}).get(group))
        uid = item['uid'] if assignment else None
        if uid:
            payload['uid'] = uid
        entries.append(TsTask(server_key=key, type=item['type'], payload=payload, user_id=users.get(uid),
                              status='done', finished_at=now))
    status = dict(data['status'], time=now.isoformat(), cursor=cursor + 1)
    previous = row.sync_status.get('last_error')
    if not status.get('remaining'):
        error = status.get('error')
        if error and error != previous:
            entries.append(TsTask(server_key=key, type='sync', status='failed', finished_at=now,
                                  error=str(error)[:2000]))
        previous = error
    status['last_error'] = previous
    TsTask.objects.bulk_create(entries)
    if classes_enabled:
        row.class_groups = data['groups']
        row.assignments = data['assignments']
    row.sync_status = status
    row.save(update_fields=['class_groups', 'assignments', 'sync_status'])
    return JsonResponse({'accepted': True, 'cursor': cursor + 1})
