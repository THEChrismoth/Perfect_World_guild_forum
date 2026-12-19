"""Обмен настройками с ботом только для текущего сервера."""

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .api import _json_body, bot_api
from .models import BotControl, TsTask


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
    return save_report(row.pk, data.get('revision'), data['report'])


@transaction.atomic
def save_report(key, revision, report):
    """Записать ответ на команду администратора один раз, пропуская фоновые опросы."""
    row = BotControl.objects.select_for_update().get(pk=key)
    if revision != row.revision:
        return JsonResponse({'accepted': False})
    error = report.get('error')
    if row.action and row.received != revision:
        TsTask.objects.create(
            server_key=key, type=row.action, status='failed' if error else 'done',
            error=str(error or '')[:2000], finished_at=timezone.now(),
        )
    row.report = report
    row.received = revision
    row.checked_at = timezone.now()
    if not error:
        row.applied = row.options
    row.save(update_fields=['report', 'received', 'checked_at', 'applied'])
    return JsonResponse({'accepted': True})
