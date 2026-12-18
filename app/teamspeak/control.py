"""Обмен настройками с ботом только для текущего сервера."""

from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .api import _json_body, bot_api
from .models import BotControl


@bot_api
@require_http_methods(['GET', 'POST'])
def control(request):
    row = BotControl.current()
    if request.method == 'GET':
        return JsonResponse({
            'revision': row.revision, 'options': row.options, 'applied': row.applied,
            'action': row.action if row.received != row.revision else '',
        })
    data = _json_body(request)
    if not isinstance(data, dict) or not isinstance(data.get('report'), dict):
        return JsonResponse({'error': 'Некорректный отчёт'}, status=400)
    report = data['report']
    if data.get('revision') != row.revision:
        return JsonResponse({'accepted': False})
    changes = dict(report=report, received=row.revision, checked_at=timezone.now())
    if not report.get('error'):
        changes['applied'] = row.options
    accepted = BotControl.objects.filter(pk=row.pk, revision=data.get('revision')).update(**changes)
    return JsonResponse({'accepted': bool(accepted)})
