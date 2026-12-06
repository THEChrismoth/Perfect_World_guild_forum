from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .models import PushDelivery, PushSubscription
from .push_settings import get_push_config

PUSH_LIFETIME = timedelta(hours=1)


@transaction.atomic
def enqueue_push_for_users(user_ids):
    """Поставить сигнал в очередь для подписанных устройств активных получателей.

    Сохранение идёт в транзакции уведомления. Новые сигналы объединяются с ожидающими,
    а обновлённый идентификатор позволит заметить уведомление, созданное во время отправки.
    """
    if get_push_config() is None:
        return

    user_ids = set(user_ids)
    if not user_ids:
        return

    now = timezone.now()
    # Удаление подписки должно дождаться записи очереди и удалить её каскадно.
    subscriptions = (
        PushSubscription.objects.select_for_update(of=('self',), no_key=True)
        .filter(user_id__in=user_ids, user__is_active=True)
        .order_by('pk')
        .values_list('pk', flat=True)
    )
    PushDelivery.objects.bulk_create(
        [
            PushDelivery(
                subscription_id=subscription_id,
                available_at=now,
                expires_at=now + PUSH_LIFETIME,
            )
            for subscription_id in subscriptions
        ],
        update_conflicts=True,
        unique_fields=['subscription'],
        update_fields=['generation', 'expires_at', 'attempts'],
    )
