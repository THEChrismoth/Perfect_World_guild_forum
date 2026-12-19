from core.models import ModuleSettings
from core.modules import notification_module
from .models import Notification
from django.contrib.auth.models import User, Group
from django.db import transaction
from django.utils.html import escape, format_html
from django.utils.safestring import mark_safe

from .push_queue import enqueue_push_for_users


DEFAULT_BUTTON = 'Подробнее →'
# Кнопка приглашения на ивент — ведёт к ответу «Приду / Не приду».
VOTE_BUTTON = '🗳️ Проголосовать'


def build_message_html(message, link=None, button=DEFAULT_BUTTON):
    """Подготовить HTML уведомления.

    Текст экранируется (в нем бывают имена, причины отказа, названия лотов), переносы строк
    превращаются в <br>, при наличии ссылки добавляется кнопка с текстом button.
    """
    message_html = escape(message).replace('\n', '<br>')

    # Добавляем кнопку, если есть ссылка (без текстовой ссылки).
    if link:
        message_html += format_html(
            '<br><br><a href="{}" class="btn-vote-notify">{}</a>', link, button
        )

    return mark_safe(message_html)


def prepare_notification(
    user, title, message, notification_type='info', link=None, button=DEFAULT_BUTTON
):
    """Подготовить уведомление для одиночного или пакетного сохранения."""
    return Notification(
        user=user,
        title=title,
        message=build_message_html(message, link, button),
        notification_type=notification_type,
        link=link,
    )


@transaction.atomic
def send_notification(
    user, title, message, notification_type='info', link=None, button=DEFAULT_BUTTON
):
    """Отправить уведомление одному пользователю.

    Args:
        user: Получатель — объект User, username или ID.
        title: Заголовок уведомления.
        message: Открытый текст для экранирования перед сохранением HTML.
        notification_type: Код типа уведомления.
        link: Необязательная ссылка перехода.
        button: Текст кнопки; VOTE_BUTTON предназначен для приглашений на ивент.

    Returns:
        Созданное уведомление либо None, если получатель по имени или ID не найден.
    """
    module = notification_module(notification_type, link)
    if module and not getattr(ModuleSettings.load(), module):
        return None
    # Получаем пользователя если передан username или id.
    if isinstance(user, str):
        try:
            user = User.objects.get(username=user)
        except User.DoesNotExist:
            return None
    elif isinstance(user, int):
        try:
            user = User.objects.get(id=user)
        except User.DoesNotExist:
            return None

    notification = prepare_notification(user, title, message, notification_type, link, button)
    notification.save(force_insert=True)
    enqueue_push_for_users([notification.user_id])
    return notification


def save_notification_batch(notifications):
    """Сохранить список уведомлений и поставить пуши в той же транзакции."""
    modules = None
    allowed = []
    for notice in notifications:
        module = notification_module(notice.notification_type, notice.link)
        if module:
            modules = modules or ModuleSettings.load()
            if not getattr(modules, module):
                continue
        allowed.append(notice)
    if allowed:
        with transaction.atomic():
            Notification.objects.bulk_create(allowed)
            enqueue_push_for_users(notification.user_id for notification in allowed)
    return len(allowed)


def send_notification_to_group(group_name, title, message, notification_type='info', link=None):
    """Отправить уведомление всем пользователям группы."""
    try:
        group = Group.objects.get(name=group_name)
        users = group.user_set.all()
        notifications = []
        message_html = build_message_html(message, link)

        for user in users:
            notifications.append(
                Notification(
                    user=user,
                    title=title,
                    message=message_html,
                    notification_type=notification_type,
                    link=link,
                )
            )
        return save_notification_batch(notifications)
    except Group.DoesNotExist:
        return 0


def send_notification_to_all(title, message, notification_type='info', link=None):
    """Отправить уведомление всем пользователям."""
    users = User.objects.all()
    notifications = []
    message_html = build_message_html(message, link)

    for user in users:
        notifications.append(
            Notification(
                user=user,
                title=title,
                message=message_html,
                notification_type=notification_type,
                link=link,
            )
        )
    return save_notification_batch(notifications)


def send_notification_to_admins(title, message, notification_type='info', link=None, perm=None):
    """Отправить уведомление всем администраторам.

    perm — право вида 'reception.change_application': тогда уведомление получат и модераторы
    с этим правом (суперпользователи — в любом случае).
    """
    admins = User.objects.with_perm(perm) if perm else User.objects.filter(is_superuser=True)
    notifications = []
    message_html = build_message_html(message, link)

    for admin in admins:
        notifications.append(
            Notification(
                user=admin,
                title=title,
                message=message_html,
                notification_type=notification_type,
                link=link,
            )
        )
    return save_notification_batch(notifications)


def get_unread_count(user):
    """Вернуть количество непрочитанных уведомлений."""
    return Notification.objects.filter(user=user, is_read=False).count()


def mark_all_as_read(user):
    """Пометить все уведомления пользователя как прочитанные."""
    return Notification.objects.filter(user=user, is_read=False).update(is_read=True)
