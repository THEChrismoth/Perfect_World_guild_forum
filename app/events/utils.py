from django.contrib.auth.models import User, Group
from django.utils import timezone
from django.db import transaction
from journals.actions import record_action
from journals.models import ActionEntry
from core.models import ModuleSettings
from notifications.utils import VOTE_BUTTON, build_message_html, save_notification_batch
from notifications.models import Notification
from .models import (
    DatedParty, DatedPartyMember, DatedRoster, Event, EventNotification, EventRosterEntry, Party,
)


def visible_invitations(user):
    """Вернуть даты, доступные игроку или управляющему ивентами."""
    dates = EventNotification.objects.select_related('event_type')
    if any(
        user.has_perm(f'events.{action}_eventnotification') for action in ('view', 'change', 'add')
    ):
        return dates
    return dates.filter(sent_at__isnull=False, sent_to_users=user)


def get_recipient_users(notification):
    """Выбрать активных получателей по группам или группу гильдии по умолчанию.

    Args:
        notification: Приглашение с настройкой групп получателей.

    Returns:
        QuerySet активных пользователей без дубликатов.
    """
    groups = notification.recipient_groups.all()

    if groups.exists():
        # Если выбраны группы — берем пользователей из этих групп.
        users = User.objects.filter(groups__in=groups, is_active=True).distinct()
    else:
        # Если группы не выбраны — берем всех членов группы "Член гильдии".
        try:
            guild_group = Group.objects.get(name='Член гильдии')
            users = guild_group.user_set.filter(is_active=True)
        except Group.DoesNotExist:
            users = User.objects.none()

    return users


@transaction.atomic
def send_event_notification(notification_id, *, actor=None):
    """Отправить уведомление выбранным группам пользователей через модуль notifications.

    Args:
        notification_id: ID приглашения на дату ивента.
        actor: Пользователь, запустивший рассылку вручную.

    Returns:
        Число получателей новой рассылки; ноль для отсутствующего, уже отправленного
        или недоступного для отправки приглашения.
    """

    if not ModuleSettings.load().events:
        return 0
    try:
        notification = (
            EventNotification.objects.select_for_update(of=('self', 'event_type'))
            .select_related('event_type')
            .get(id=notification_id)
        )
    except EventNotification.DoesNotExist:
        return 0

    if notification.sent_at:
        return 0

    event_type = notification.event_type
    if (
        not event_type.is_active
        or notification.event_date < timezone.localdate()
        or (notification.ends_at and notification.ends_at <= timezone.now())
    ):
        return 0
    event_date = notification.event_date
    event_date_str = event_date.strftime('%d.%m.%Y')
    weekday = get_weekday_name(event_date)

    # Получаем пользователей для отправки.
    users = list(get_recipient_users(notification))
    if not users:
        return 0

    # Ссылка для голосования.
    vote_url = f'/events/vote/{notification.id}/'

    # Формируем сообщение без текстовой ссылки (только кнопка добавится в notifications/utils.py).
    full_message = f"""{notification.message}

📅 Дата: {weekday}, {event_date_str}
🎯 Ивент: {event_type.icon} {event_type.name}"""

    save_notification_batch(
        [
            Notification(
                user=user,
                title=notification.subject,
                message=build_message_html(full_message, vote_url, VOTE_BUTTON),
                notification_type='warning',
                link=vote_url,
            )
            for user in users
        ]
    )
    notification.sent_to_users.set(users)
    sent_count = len(users)

    # Обе копии строятся из одного набора назначений под блокировкой общего состава.
    Event.objects.select_for_update().get(event_type=event_type)
    invited_ids = {user.pk for user in users}
    entries = {}
    parties = Party.objects.filter(event__event_type=event_type).prefetch_related('members')
    for party in parties:
        if party.leader_id in invited_ids:
            entries.setdefault(party.leader_id, (party.number, True))
        for member in party.members.all():
            if member.user_id in invited_ids:
                entries.setdefault(member.user_id, (party.number, False))
    EventRosterEntry.objects.bulk_create(
        [
            EventRosterEntry(
                notification=notification, user_id=user_id, party_number=number, is_leader=leader
            )
            for user_id, (number, leader) in entries.items()
        ]
    )

    roster = DatedRoster.objects.create(notification=notification)
    dated = DatedParty.objects.bulk_create([
        DatedParty(roster=roster, number=party.number, capacity=event_type.party_size)
        for party in parties
    ])
    by_number = {party.number: party for party in dated}
    DatedPartyMember.objects.bulk_create([
        DatedPartyMember(
            roster=roster, party=by_number[number], user_id=user_id, is_leader=leader
        )
        for user_id, (number, leader) in entries.items()
    ])

    # Обновляем время отправки.
    notification.sent_at = timezone.now()
    notification.save()
    record_action(actor, ActionEntry.Action.INVITE, notification, after={'Получателей': sent_count})

    return sent_count


def get_attendance_stats(notification_id, players=None):
    """Вернуть статистику ответов на уведомление.

    Args:
        notification_id: ID приглашения.
        players: ID видимых игроков или None для полного отчёта.

    Returns:
        Словарь счётчиков и списков ответов yes, no и maybe. Для отсутствующего
        приглашения вернуть нулевые счётчики и пустые списки.
    """

    try:
        notification = EventNotification.objects.get(id=notification_id)
    except EventNotification.DoesNotExist:
        return {
            'yes_count': 0,
            'no_count': 0,
            'maybe_count': 0,
            'total_count': 0,
            'yes_users': [],
            'no_users': [],
            'maybe_users': [],
            'notification': None,
        }

    attendances = notification.attendances.select_related('user__profile')
    if players is not None:
        attendances = attendances.filter(user_id__in=players)

    yes_users = [a for a in attendances if a.status == 'yes']
    no_users = [a for a in attendances if a.status == 'no']
    maybe_users = [a for a in attendances if a.status == 'maybe']

    return {
        'yes_count': len(yes_users),
        'no_count': len(no_users),
        'maybe_count': len(maybe_users),
        'total_count': attendances.count(),
        'yes_users': yes_users,
        'no_users': no_users,
        'maybe_users': maybe_users,
        'notification': notification,
    }


def get_weekday_name(date_obj):
    """Вернуть русское название дня недели."""
    weekdays = ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье']
    return weekdays[date_obj.weekday()]


def get_presence_report(notification):
    """Сопоставить приглашение, ответ и фактическое посещение на одну дату."""
    from teamspeak.models import EventPresence

    responses = {item.user_id: item for item in notification.attendances.select_related('user')}
    presence = {
        item.user_id: item
        for item in EventPresence.objects.filter(notification=notification).select_related('user')
    }
    slots = {item.user_id: item for item in notification.roster_entries.all()}
    users = {user.pk: user for user in notification.sent_to_users.all()}
    for item in [*responses.values(), *presence.values()]:
        users[item.user_id] = item.user
    manual = notification.attendance_source == notification.AttendanceSource.MANUAL
    pending_review = notification.needs_attendance_review
    rows = []
    for user in sorted(users.values(), key=lambda user: user.username.casefold()):
        answer = responses.get(user.pk)
        mark = presence.get(user.pk)
        minutes = mark.minutes if mark else 0
        slot = slots.get(user.pk)
        present = bool(mark) and (manual or minutes >= notification.presence_threshold)
        if manual:
            label = 'Присутствовал' if present else 'Отсутствовал'
        elif pending_review:
            label = 'Ожидает проверки'
        elif not notification.points_processed_at and (
            not notification.event_type.ts_channels.strip() or not notification.start_time
        ):
            label = 'Учёт не настроен'
        elif present:
            label = 'Присутствовал'
        elif notification.points_processed_at or notification.ends_at <= timezone.now():
            label = 'Недостаточно минут' if mark else 'Не отмечен в TeamSpeak'
        elif notification.starts_at <= timezone.now():
            label = 'Учёт идёт'
        else:
            label = 'Ожидается'
        rows.append(
            {
                'user': user,
                'answer': answer,
                'minutes': '—' if manual or pending_review else minutes,
                'slot': slot,
                'present': present,
                'presence_label': label,
            }
        )
    return rows
