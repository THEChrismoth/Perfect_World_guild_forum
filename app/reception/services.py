"""Решения по заявке: допустить до голосования, одобрить, отклонить. Кандидат получает уведомление о каждом."""

from django.contrib.auth.models import Group
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.roles import GUILD_GROUP
from journals.actions import record_action, snapshot
from journals.models import ActionEntry
from notifications.utils import send_notification
from .models import Application

# Какое решение из какого статуса можно принять.
DECISIONS = {
    'voting': ('pending',),
    'approve': ('voting',),
    'reject': ('pending', 'voting'),
}


def can_decide(application, decision):
    """Проверить допустимость решения для текущего статуса заявки."""
    return application.status in DECISIONS.get(decision, ())


def _lock_for_decision(application, decision):
    """Заблокировать заявку до конца транзакции и проверить переход по актуальному статусу."""
    try:
        application.refresh_from_db(from_queryset=Application.objects.select_for_update())
    except Application.DoesNotExist:
        return False
    return can_decide(application, decision)


@transaction.atomic
def send_to_voting(application, admin_user):
    """Допустить заявку до голосования и уведомить кандидата.

    Args:
        application: Заявка, которую выносят на голосование.
        admin_user: Пользователь, принявший решение.

    Returns:
        True, если заявка перешла на голосование.
    """
    if not _lock_for_decision(application, 'voting'):
        return False
    before = snapshot(application)
    application.status = 'voting'
    application.approved_at = timezone.now()
    application.reviewed_by = admin_user
    application.save()
    send_notification(
        user=application.user,
        title='📝 Заявка допущена до голосования',
        message='Ваша заявка прошла предварительную проверку и допущена до голосования членов гильдии.',
        notification_type='application',
        link=reverse('reception:application_detail', args=[application.id]),
    )
    record_action(
        admin_user,
        ActionEntry.Action.APPLICATION_VOTING,
        application,
        before=before,
        after=snapshot(application),
    )
    return True


@transaction.atomic
def approve(application, admin_user, add_to_guild=False):
    """Одобрить заявку и при необходимости включить кандидата в гильдию.

    Args:
        application: Заявка, по которой администратор принимает решение.
        admin_user: Пользователь, принявший решение.
        add_to_guild: Добавить кандидата в группу гильдии при True.

    Returns:
        True, если одобрение сохранено.
    """
    if not _lock_for_decision(application, 'approve'):
        return False
    before = snapshot(application)
    if add_to_guild:
        before['Член гильдии'] = application.user.groups.filter(name=GUILD_GROUP).exists()
    application.status = 'approved'
    application.reviewed_by = admin_user
    application.save()
    if add_to_guild:
        group, _ = Group.objects.get_or_create(name=GUILD_GROUP)
        application.user.groups.add(group)
    send_notification(
        user=application.user,
        title='🎉 Заявка одобрена!',
        message='Поздравляем! Ваша заявка одобрена — добро пожаловать в гильдию!'
        if add_to_guild
        else 'Поздравляем! Ваша заявка одобрена. Свяжитесь с администратором для вступления в гильдию.',
        notification_type='success',
        link=reverse('reception:my_applications'),
    )
    after = snapshot(application)
    if add_to_guild:
        after['Член гильдии'] = True
    record_action(
        admin_user, ActionEntry.Action.APPLICATION_APPROVE, application, before=before, after=after
    )
    return True


@transaction.atomic
def reject(application, admin_user, reason):
    """Отклонить заявку, сохранить причину и уведомить кандидата.

    Args:
        application: Заявка, по которой администратор принимает решение.
        admin_user: Пользователь, принявший решение.
        reason: Причина отказа, показываемая кандидату.

    Returns:
        True, если отказ сохранён.
    """
    if not _lock_for_decision(application, 'reject'):
        return False
    before = snapshot(application)
    application.status = 'rejected'
    application.admin_comment = reason
    application.reviewed_by = admin_user
    application.save()
    send_notification(
        user=application.user,
        title='❌ Заявка отклонена',
        message=f'Ваша заявка была отклонена. Причина: {reason}',
        notification_type='error',
        link=reverse('reception:my_applications'),
    )
    record_action(
        admin_user,
        ActionEntry.Action.APPLICATION_REJECT,
        application,
        before=before,
        after=snapshot(application),
    )
    return True


def discussion_items(application):
    """Объединить голоса и комментарии заявки в ленту от новых к старым.

    Args:
        application: Заявка с голосами и отдельными комментариями.

    Returns:
        Список словарей с видом записи, подписью, автором, текстом и временем.
    """
    items = [
        {
            'kind': vote.vote,
            'label': vote.get_vote_display(),
            'author': vote.voter,
            'text': vote.comment,
            'created_at': vote.created_at,
        }
        for vote in application.votes.select_related('voter')
    ] + [
        {
            'kind': 'comment',
            'label': 'Комментарий',
            'author': comment.author,
            'text': comment.text,
            'created_at': comment.created_at,
        }
        for comment in application.comments.select_related('author')
    ]
    return sorted(items, key=lambda item: item['created_at'], reverse=True)
