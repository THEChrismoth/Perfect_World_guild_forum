"""Синхронизировать группу сайта с назначениями в действующих отрядах."""

from django.contrib.auth.models import Group
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from core.roles import PARTY_LEADER_GROUP
from .models import EventType, Party


@receiver(post_save, sender=Party)
@receiver(post_save, sender=EventType)
@receiver(post_delete, sender=Party)
def sync_leaders(using, sender=None, instance=None, raw=False, created=False, apps=None, **kwargs):
    """Обновить состав группы после миграции, смены лидера или доступности ивента."""
    if raw or (created and (sender is EventType or not instance.leader_id)):
        return
    if apps is not None:
        # При частичной миграции таблиц отрядов или поля архива ещё может не быть.
        try:
            kind = apps.get_model('events', 'EventType')
        except LookupError:
            return
        if not hasattr(kind, 'archived_at'):
            return
    with transaction.atomic(using=using):
        # Сериализовать изменения в разных ивентах одного и того же лидера.
        group, _ = Group.objects.using(using).select_for_update().get_or_create(
            name=PARTY_LEADER_GROUP
        )
        leaders = Party.objects.using(using).filter(
            leader_id__isnull=False, event__event_type__is_active=True,
            event__event_type__archived_at__isnull=True,
        ).order_by().values_list('leader_id', flat=True).distinct()
        group.user_set.set(leaders)
