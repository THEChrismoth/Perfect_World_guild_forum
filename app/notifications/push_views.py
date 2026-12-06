"""Отображать настройки и управлять подпиской текущего браузера."""

import hashlib
import json
from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.models import User
from django.db import transaction
from django.http import FileResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST, require_safe

from .models import PushSubscription
from .push_settings import get_push_config, valid_push_endpoint, valid_subscription_keys


MAX_SUBSCRIPTION_BODY = 4096
MAX_DEVICES_PER_USER = 10


@require_safe
@never_cache
def push_settings(request):
    """Показать управление пуш-уведомлениями авторизованному пользователю."""
    config = get_push_config()
    return render(
        request,
        'notifications/push_settings.html',
        {'push_public_key': config.public_key if config else ''},
    )


@login_not_required
@require_safe
def push_worker(request):
    """Отдать скрипт сервис-воркера из корня сайта для общей области действия."""
    script = Path(settings.BASE_DIR) / 'static_src' / 'notification' / 'js' / 'push_worker.js'
    return FileResponse(
        script.open('rb'),
        content_type='application/javascript; charset=utf-8',
        headers={'Cache-Control': 'no-cache'},
    )


@require_POST
@never_cache
@sensitive_variables('body', 'data', 'subscription', 'keys', 'endpoint')
def push_subscription(request):
    """Проверить, создать или удалить подписку текущего пользователя."""
    if settings.DEMO_MODE:
        return JsonResponse({'error': 'unavailable'}, status=503)
    if request.content_type != 'application/json':
        return JsonResponse({'error': 'invalid_type'}, status=415)
    body = request.read(MAX_SUBSCRIPTION_BODY + 1)
    if len(body) > MAX_SUBSCRIPTION_BODY:
        return JsonResponse({'error': 'too_large'}, status=413)
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return JsonResponse({'error': 'invalid_data'}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({'error': 'invalid_data'}, status=400)

    action = data.get('action')
    if action == 'subscribe':
        subscription = data.get('subscription')
        if not isinstance(subscription, dict) or not isinstance(subscription.get('keys'), dict):
            return JsonResponse({'error': 'invalid_data'}, status=400)
        endpoint, keys = subscription.get('endpoint'), subscription['keys']
        if not valid_push_endpoint(endpoint) or not valid_subscription_keys(
            keys.get('p256dh'), keys.get('auth')
        ):
            return JsonResponse({'error': 'invalid_subscription'}, status=400)
        if get_push_config() is None:
            return JsonResponse({'error': 'unavailable'}, status=503)
        return _subscribe(request.user, endpoint, keys)

    endpoint = data.get('endpoint')
    if action not in ('status', 'unsubscribe') or not valid_push_endpoint(endpoint):
        return JsonResponse({'error': 'invalid_data'}, status=400)
    owned = PushSubscription.objects.filter(
        user=request.user, endpoint_hash=hashlib.sha256(endpoint.encode('ascii')).hexdigest()
    )
    if action == 'unsubscribe':
        with transaction.atomic():
            device = owned.select_for_update().first()
            if device is not None:
                device.delete()
        return JsonResponse({'enabled': False})
    return JsonResponse({'enabled': owned.exists()})


@sensitive_variables('endpoint', 'keys', 'device')
@transaction.atomic
def _subscribe(user, endpoint, keys):
    endpoint_hash = hashlib.sha256(endpoint.encode('ascii')).hexdigest()
    # Один аккаунт может оформить несколько подписок одновременно с разных устройств.
    User.objects.select_for_update(no_key=True).get(pk=user.pk)
    owned = PushSubscription.objects.filter(user=user)
    if not owned.filter(endpoint_hash=endpoint_hash).exists() and (
        owned.count() >= MAX_DEVICES_PER_USER
    ):
        return JsonResponse({'error': 'device_limit'}, status=409)
    device, created = PushSubscription.objects.select_for_update().get_or_create(
        endpoint_hash=endpoint_hash,
        defaults={
            'user': user,
            'endpoint': endpoint,
            'p256dh': keys['p256dh'],
            'auth': keys['auth'],
        },
    )
    if device.user_id != user.pk:
        return JsonResponse({'error': 'subscription_conflict'}, status=409)
    if not created and (device.p256dh, device.auth) != (keys['p256dh'], keys['auth']):
        device.p256dh, device.auth = keys['p256dh'], keys['auth']
        device.save(update_fields=['p256dh', 'auth'])
    return JsonResponse({'enabled': True})
