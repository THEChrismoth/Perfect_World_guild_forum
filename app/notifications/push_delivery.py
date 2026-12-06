"""Фоновая доставка сигналов Web Push подписанным браузерам."""

import json
import uuid
from datetime import timedelta
from enum import Enum, auto

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.http import parse_http_date_safe
from http_ece import ECEException
from py_vapid import VapidException
from pywebpush import WebPushException, webpush
from requests import RequestException, Response, Session

from journals.errors import record_issue
from journals.models import ErrorEntry
from .models import PushDelivery, PushSubscription
from .push_settings import valid_push_endpoint


PUSH_PAYLOAD = json.dumps(
    {
        'title': 'Новое уведомление',
        'body': 'Откройте сайт гильдии, чтобы посмотреть.',
        'url': '/notifications/',
    },
    ensure_ascii=False,
)
BATCH_SIZE = 20
MAX_ATTEMPTS = 4
RETRY_DELAYS = (30, 120, 300)
LEASE_DURATION = timedelta(minutes=1)


class PushResult(Enum):
    """Различать исходы отправки, от которых зависит состояние очереди."""

    SENT = auto()
    EXPIRED = auto()
    RETRY = auto()
    REJECTED = auto()


class PushSession(Session):
    """Передавать шифротекст службе браузера по проверенному адресу."""

    def __init__(self):
        super().__init__()
        self.trust_env = False

    def get_redirect_target(self, response):
        # Не разбираем перенаправления: они могут вести за пределы разрешённых доменов.
        return None

    def post(self, url, **kwargs):
        """Вернуть только статус ответа и время повторной попытки."""
        with super().post(url, allow_redirects=False, stream=True, **kwargs) as response:
            # Тело ответа не нужно pywebpush и может содержать адрес подписки.
            result = Response()
            result.status_code = response.status_code
            if retry_after := response.headers.get('Retry-After'):
                result.headers['Retry-After'] = retry_after
            return result


def send_web_push(subscription, config, *, ttl):
    """Отправить общий сигнал и вернуть его исход вместе с заголовком Retry-After."""
    if not valid_push_endpoint(subscription.endpoint):
        return PushResult.REJECTED, None

    try:
        with PushSession() as session:
            response = webpush(
                subscription_info={
                    'endpoint': subscription.endpoint,
                    'keys': {'p256dh': subscription.p256dh, 'auth': subscription.auth},
                },
                data=PUSH_PAYLOAD,
                vapid_private_key=config.private_key,
                vapid_claims={'sub': config.subject},
                headers={'Topic': 'guild-notifications'},
                ttl=ttl,
                timeout=(3, 5),
                requests_session=session,
            )
            status, retry_after = response.status_code, response.headers.get('Retry-After')
    except WebPushException as error:
        status, retry_after = error.status_code, error.retry_after
    except RequestException:
        return PushResult.RETRY, None
    except (ECEException, VapidException, ValueError):
        return PushResult.REJECTED, None

    if status is not None and 200 <= status < 300:
        return PushResult.SENT, None
    if status in (404, 410):
        return PushResult.EXPIRED, None
    if status in (408, 429) or (status is not None and 500 <= status < 600):
        return PushResult.RETRY, retry_after
    return PushResult.REJECTED, None


def _retry_delay(attempts, retry_after, now):
    delay = RETRY_DELAYS[attempts - 1]
    if not retry_after or len(retry_after) > 100:
        return timedelta(seconds=delay)
    if retry_after.isascii() and retry_after.isdecimal():
        return timedelta(seconds=max(delay, min(int(retry_after), 3600)))
    if retry_time := parse_http_date_safe(retry_after):
        return timedelta(seconds=max(delay, min(int(retry_time - now.timestamp()), 3600)))
    return timedelta(seconds=delay)


def _finish_delivery(lease, generation, next_at):
    removed, _ = lease.filter(generation=generation).delete()
    # Если после начала отправки пришло ещё одно уведомление, оставляем его в очереди.
    released = _release_lease(lease, next_at, attempts=0)
    return bool(removed or released)


def _release_lease(lease, available_at, *, attempts):
    return lease.update(
        lease_token=None, leased_until=available_at, available_at=available_at, attempts=attempts
    )


@transaction.atomic
def _remove_expired_subscription(lease, subscription):
    current = (
        PushSubscription.objects.select_for_update()
        .filter(
            pk=subscription.pk,
            user_id=subscription.user_id,
            p256dh=subscription.p256dh,
            auth=subscription.auth,
            endpoint=subscription.endpoint,
        )
        .first()
    )
    if not lease.select_for_update().exists():
        return
    if current is None:
        # За время отправки устройство могло обновить ключи той же подписки.
        _release_lease(lease, timezone.now(), attempts=0)
    else:
        current.delete()


def _process_claimed(delivery, lease, config):
    now = timezone.now()
    subscription = PushSubscription.objects.filter(
        pk=delivery.subscription_id, user__is_active=True
    ).first()
    ttl = int((delivery.expires_at - now).total_seconds())
    if subscription is None or ttl < 1:
        _finish_delivery(lease, delivery.generation, now)
        return

    outcome, retry_after = send_web_push(subscription, config, ttl=ttl)
    now = timezone.now()
    if outcome is PushResult.SENT:
        _finish_delivery(lease, delivery.generation, now)
    elif outcome is PushResult.EXPIRED:
        _remove_expired_subscription(lease, subscription)
    elif outcome is PushResult.RETRY and delivery.attempts < MAX_ATTEMPTS:
        available_at = now + _retry_delay(delivery.attempts, retry_after, now)
        _release_lease(
            lease.filter(generation=delivery.generation), available_at, attempts=delivery.attempts
        )
        # У более свежей записи сохраняем паузу провайдера и свой запас попыток.
        _release_lease(lease, available_at, attempts=0)
    elif _finish_delivery(lease, delivery.generation, now + timedelta(seconds=RETRY_DELAYS[0])):
        location = (
            'Повторные попытки не помогли' if outcome is PushResult.RETRY else 'Запрос отклонён'
        )
        record_issue(ErrorEntry.Issue.WEB_PUSH_DELIVERY, location=location)


@transaction.atomic
def _remove_stale_deliveries(now):
    inactive = PushSubscription.objects.filter(user__is_active=False).values('pk')
    stale = PushDelivery.objects.filter(leased_until__lte=now).filter(
        Q(expires_at__lte=now) | Q(attempts__gte=MAX_ATTEMPTS) | Q(subscription_id__in=inactive)
    )
    # Очистка не должна блокировать запись новых поколений партиями в другом порядке.
    stale_ids = list(
        stale.select_for_update(skip_locked=True)
        .order_by('pk')
        .values_list('pk', flat=True)[:BATCH_SIZE]
    )
    PushDelivery.objects.filter(pk__in=stale_ids).delete()


def process_push_deliveries(config, *, should_stop=lambda: False):
    """Обработать одну порцию очереди и вернуть число захваченных записей."""
    now = timezone.now()
    _remove_stale_deliveries(now)

    waiting = PushDelivery.objects.filter(
        leased_until__lte=now,
        available_at__lte=now,
        expires_at__gt=now,
        attempts__lt=MAX_ATTEMPTS,
    )
    deliveries = list(waiting.order_by('available_at', 'pk')[:BATCH_SIZE])
    claimed_count = 0
    for delivery in deliveries:
        if should_stop():
            break
        token = uuid.uuid4()
        attempts = delivery.attempts + 1
        claimed = waiting.filter(
            pk=delivery.pk, generation=delivery.generation, attempts=delivery.attempts
        ).update(
            lease_token=token,
            leased_until=timezone.now() + LEASE_DURATION,
            attempts=attempts,
        )
        if claimed:
            delivery.attempts = attempts
            lease = PushDelivery.objects.filter(pk=delivery.pk, lease_token=token)
            _process_claimed(delivery, lease, config)
            claimed_count += 1

    return claimed_count
