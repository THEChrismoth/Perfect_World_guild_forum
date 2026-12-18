"""Составить список классов участников с подтверждёнными идентификаторами."""

import base64
import io
from functools import lru_cache

from django.contrib.staticfiles import finders
from django.db.models import Q
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from PIL import Image

from profiles.models import CLASS_ICONS, Profile
from .api import _json_body, bot_api
from .models import BotControl, GUILD_GROUP, TsLink


@lru_cache(maxsize=32)
def icon(code):
    """Подготовить PNG размером 16 на 16 пикселей для TS3."""
    with Image.open(finders.find(CLASS_ICONS[code])) as source:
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
        if not row.applied.get('classes'):
            return JsonResponse({'enabled': False})
        return JsonResponse({
            'enabled': True,
            'revision': row.revision,
            'groups': row.class_groups,
            'assignments': row.assignments,
            'members': participants(),
            'names': dict(Profile.CLASS_CHOICES),
            'icons': {key: icon(key) for key, _ in Profile.CLASS_CHOICES}
            if row.applied.get('icons') else {},
        })
    data = _json_body(request)
    if not isinstance(data, dict) or not all(isinstance(data.get(k), dict)
                                            for k in ('groups', 'assignments', 'status')):
        return JsonResponse({'error': 'Некорректная синхронизация'}, status=400)
    status = {**data['status'], 'time': timezone.now().isoformat()}
    updated = BotControl.objects.filter(pk=row.pk, revision=data.get('revision')).update(
        class_groups=data['groups'], assignments=data['assignments'], sync_status=status,
    )
    return JsonResponse({'accepted': bool(updated)})
