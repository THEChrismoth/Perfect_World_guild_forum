"""Постановка задач боту и обработка их результатов на стороне сайта."""

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.roles import is_guild_member
from profiles.models import Profile
from .models import TeamSpeakSettings, TsLink, TsRoom, TsTask


def apply_task_result(task):
    """Применить результат задачи к комнате, лицензии и уведомлениям игрока.

    Args:
        task: Задача с сохранёнными статусом, результатом и ошибкой от бота.
    """
    from notifications.utils import send_notification
    from journals.errors import record_issue
    from journals.models import ErrorEntry

    payload = task.payload or {}
    if task.status == 'failed':
        location = dict(TsTask.TYPE_CHOICES).get(task.type, 'Неизвестная задача')
        record_issue(ErrorEntry.Issue.TEAMSPEAK_TASK, location=location)

    if task.type == 'create_room':
        room = TsRoom.objects.filter(pk=payload.get('room_id'), server_key=task.server_key).first()
        if room:
            if task.status == 'done':
                room.status = 'active'
                room.channel_id = (task.result or {}).get('cid')
                room.error = ''
            else:
                room.status = 'failed'
                room.error = task.error
            room.save()

    elif task.type == 'delete_room':
        room = TsRoom.objects.filter(pk=payload.get('room_id'), server_key=task.server_key).first()
        if room:
            if task.status == 'done':
                room.delete()
            else:
                room.status = 'active'
                room.error = task.error
                room.save()

    elif task.type == 'install_license' and task.status == 'done':
        TeamSpeakSettings.objects.filter(pk=1).update(license_installed_at=timezone.now())

    elif task.type == 'grant_guild' and task.status == 'done' and task.user:
        send_notification(
            task.user,
            '🎧 Доступ в TeamSpeak',
            'Бот выдал вам доступ к комнатам гильдии в TeamSpeak.',
            notification_type='success',
        )

    if (
        task.status == 'failed'
        and task.user
        and task.type in ('verify_link', 'grant_guild', 'create_room', 'delete_room')
    ):
        detail = f'{task.get_type_display()}: {task.error}'
        if task.type == 'grant_guild':
            detail += ' После исправления ошибки откройте прежнюю ссылку подтверждения в TeamSpeak.'
        send_notification(
            task.user,
            '⚠️ TeamSpeak',
            detail,
            notification_type='error',
            link=reverse('profile_view', args=[task.user.username]),
        )


def _lock_guild_member(user):
    """Проверить членство под той же блокировкой игрока, что и при исключении."""
    member = User.objects.select_for_update(no_key=True).get(pk=user.pk)
    if not member.is_active or not is_guild_member(member):
        raise PermissionDenied('Доступ в TeamSpeak выдаётся только членам гильдии')
    return member


@transaction.atomic
def request_link(user, uid, confirm_url_builder):
    """Начать привязку и поставить боту задачу отправки ссылки в TeamSpeak.

    Args:
        user: Владелец привязки.
        uid: Уникальный идентификатор клиента TeamSpeak.
        confirm_url_builder: Функция преобразования токена в ссылку подтверждения.

    Returns:
        Созданная или обновлённая привязка в статусе pending.

    Raises:
        PermissionDenied: Аккаунт неактивен или игрок выбыл из гильдии.
    """
    user = _lock_guild_member(user)
    link, _ = TsLink.objects.update_or_create(
        user=user,
        defaults={
            'uid': uid,
            'status': 'pending',
            'token': TsLink.new_token(),
            'verified_at': None,
        },
    )
    TsTask.enqueue(
        'verify_link',
        user=user,
        uid=uid,
        username=user.username,
        url=confirm_url_builder(link.token),
    )
    return link


@transaction.atomic
def confirm_link(user, token):
    """Подтвердить личную ссылку игрока и поставить задачу выдачи группы.

    Args:
        user: Владелец ссылки, вошедший на сайт.
        token: Токен из сообщения бота.

    Returns:
        True, если поставлена задача выдачи группы. После ошибки выдачу можно повторить.

    Raises:
        PermissionDenied: Аккаунт неактивен или игрок выбыл из гильдии.
        TsLink.DoesNotExist: Ссылка отозвана или принадлежит другому игроку.
    """
    user = _lock_guild_member(user)
    link = TsLink.objects.select_for_update().get(user=user, token=token)
    if link.verified:
        last_grant = TsTask.objects.filter(
            user=user, server_key=settings.TS_SERVER_KEY, type='grant_guild', payload__uid=link.uid
        ).first()
        if last_grant is None or last_grant.status != 'failed':
            return False
    else:
        link.status = 'verified'
        link.verified_at = timezone.now()
        link.save(update_fields=['status', 'verified_at'])
        # ID уже подтверждён: сигнал ручной смены TS3 ID вызывать не нужно.
        Profile.objects.filter(user=user).update(ts3_id=link.uid)
    TsTask.enqueue('grant_guild', user=user, uid=link.uid)
    return True


def revoke_link(link):
    """Поставить задачу снятия TS-группы с подтверждённого клиента и удалить привязку."""
    if link.verified:
        TsTask.enqueue('revoke_guild', user=link.user, uid=link.uid)
    link.delete()
