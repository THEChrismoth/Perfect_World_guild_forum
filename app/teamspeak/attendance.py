"""Очки активности за посещение ивентов по присутствию в каналах TeamSpeak.

1. Бот раз в минуту присылает, кто в каком канале (путь канала: ['Гильдия', 'МТВ / ГВГ', 'Пати 3']).
2. Для ивентов, идущих прямо сейчас, игрокам в каналах ивента (и их подканалах) добавляется минута.
3. После окончания ивента: набравшим min_presence_minutes — points_present, остальным
   по правилу penalty_scope — штраф points_absent.

Учитываются только игроки с подтверждённым TS3 ID (TsLink.verified) — иначе можно было бы
получать очки, вписав чужой ID.
"""

import datetime
import logging

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from events.models import EventNotification
from profiles.models import Profile
from .models import GUILD_GROUP, EventPresence, TsLink

logger = logging.getLogger(__name__)
PATH_SEPARATOR = '/'


def parse_channels(text):
    """Разобрать настройку каналов ивента в список строковых путей.

    Имена каналов сами могут содержать «/» («МТВ / ГВГ»), поэтому путь не разбивается на части:
    сравнение идёт по склеенной строке — см. path_matches.
    """
    return [line.strip() for line in (text or '').splitlines() if line.strip()]


def _normalize(path_text):
    return ' / '.join(part.strip() for part in path_text.split(PATH_SEPARATOR) if part.strip())


def path_matches(client_path, channel_rules, include_children=True):
    """Проверить совпадение канала клиента с правилом или разрешённым подканалом."""
    joined = _normalize(PATH_SEPARATOR.join(client_path))
    for rule in channel_rules:
        rule = _normalize(rule)
        if joined == rule or (include_children and joined.startswith(rule + ' / ')):
            return True
    return False


def _tracked_notifications():
    return (
        EventNotification.objects.filter(
            start_time__isnull=False, sent_at__isnull=False, points_processed_at__isnull=True
        )
        .exclude(event_type__ts_channels='')
        .select_related('event_type')
    )


def active_sessions(now=None):
    """Выбрать отправленные ивенты, идущие в данный момент, включая переход через полночь."""
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    # Ивент может начаться вчера и закончиться после полуночи.
    candidates = _tracked_notifications().filter(
        event_date__gte=today - datetime.timedelta(days=1), event_date__lte=today
    )
    return [n for n in candidates if n.starts_at <= now < n.ends_at]


@transaction.atomic
def record_presence(clients, now=None):
    """Учесть присутствие подтверждённых TS-клиентов на текущих ивентах.

    Args:
        clients: Список словарей с uid и path — компонентами пути канала.
        now: Время отчёта; по умолчанию текущее время.

    Returns:
        Число новых минутных отметок по всем активным ивентам.
        Повторный отчёт за ту же минуту не добавляет минуту повторно.
    """
    now = now or timezone.now()
    sessions = active_sessions(now)
    if not sessions:
        return 0

    uids = {client.get('uid') for client in clients if client.get('uid')}
    users_by_uid = {
        link.uid: link.user_id for link in TsLink.objects.filter(status='verified', uid__in=uids)
    }
    minute = now.replace(second=0, microsecond=0)
    marks = 0

    for session in sorted(sessions, key=lambda item: item.pk):
        # Даже пустой снимок подтверждает работу бота. Блокировка сериализует его с итогами.
        if not EventNotification.objects.filter(pk=session.pk, points_processed_at=None).update(
            attendance_source=session.AttendanceSource.TEAMSPEAK
        ):
            continue
        rules = parse_channels(session.event_type.ts_channels)
        present = {
            users_by_uid[c['uid']]
            for c in clients
            if c.get('uid') in users_by_uid and path_matches(c.get('path') or [], rules)
        }
        for user_id in present:
            presence, _ = EventPresence.objects.get_or_create(notification=session, user_id=user_id)
            # Бот может прислать отчёт чаще раза в минуту — считаем каждую минуту один раз.
            if presence.last_minute is None or presence.last_minute < minute:
                presence.minutes += 1
                presence.last_minute = minute
                presence.save(update_fields=['minutes', 'last_minute'])
                marks += 1
    return marks


def finalize_due(now=None):
    """Подвести итоги всех закончившихся ивентов. Вызывается при каждом обращении бота."""
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    done = 0
    for notification in _tracked_notifications().filter(
        event_date__lte=today, attendance_source=EventNotification.AttendanceSource.TEAMSPEAK
    ):
        if notification.ends_at <= now:
            if finalize(notification.pk, now):
                done += 1
    return done


def _absent_user_ids(notification, present_ids):
    """Выбрать пропустивших ивент по правилу штрафов этого типа."""
    scope = notification.event_type.penalty_scope
    if scope == 'promised':
        # Ответ мог сохраниться у игрока вне списка рассылки.
        candidates = set(
            notification.attendances.filter(status='yes').values_list('user_id', flat=True)
        )
    else:
        candidates = set(notification.sent_to_users.values_list('pk', flat=True))
        if not candidates:
            # У старых приглашений мог отсутствовать сохранённый список получателей.
            candidates = set(
                User.objects.filter(groups__name=GUILD_GROUP).values_list('pk', flat=True)
            )
        if scope == 'not_declined':
            candidates.difference_update(
                notification.attendances.filter(status='no').values_list('user_id', flat=True)
            )
    return candidates - present_ids


def review_candidates(notification):
    """Выбрать приглашённых и ответивших, включая получателей старых рассылок."""
    ids = set(notification.sent_to_users.values_list('pk', flat=True))
    if not ids:
        ids.update(User.objects.filter(groups__name=GUILD_GROUP).values_list('pk', flat=True))
    ids.update(notification.attendances.values_list('user_id', flat=True))
    return User.objects.filter(pk__in=ids).order_by('username')


def finalize(notification_id, now=None, *, reviewed_present=None, reviewer=None):
    """Начислить очки и штрафы по явке и отметить дату как обработанную.

    Выполняет изменения в транзакции с блокировкой приглашения. Повторная
    обработка не меняет баланс и не отправляет уведомления повторно.

    Args:
        notification_id: ID приглашения на дату ивента.
        now: Время обработки для отметки завершения; по умолчанию текущее время.
        reviewed_present: ID участников, присутствие которых подтвердил офицер.
        reviewer: Пользователь, подтверждающий ручную проверку.

    Returns:
        True при сохранении итогов, False для повтора или даты без основания для расчёта.

    Raises:
        EventNotification.DoesNotExist: Дата ивента не найдена.
        Profile.DoesNotExist: У игрока, которому полагаются очки или штраф, отсутствует профиль.
        PermissionDenied: У проверяющего нет права изменять даты ивентов.
        ValidationError: Для ручного зачёта выбран игрок вне списка этой даты.
    """
    from auction.models import PointsTransaction
    from notifications.utils import prepare_notification, save_notification_batch

    now = now or timezone.now()
    with transaction.atomic():
        notification = (
            EventNotification.objects.select_for_update()
            .select_related('event_type')
            .get(pk=notification_id)
        )
        if notification.points_processed_at or not notification.sent_at:
            return False
        event_type = notification.event_type
        title = f'{event_type.icon} {event_type.name} {notification.event_date:%d.%m}'

        if reviewed_present is None:
            if notification.attendance_source != notification.AttendanceSource.TEAMSPEAK:
                return False
            present_ids = set(
                notification.ts_presence.filter(
                    minutes__gte=event_type.min_presence_minutes
                ).values_list('user_id', flat=True)
            )
        else:
            from journals.actions import record_action
            from journals.models import ActionEntry

            if not reviewer or not reviewer.has_perm('events.change_eventnotification'):
                raise PermissionDenied
            if not notification.needs_attendance_review:
                return False
            present_ids = set(reviewed_present)
            if not present_ids.issubset(
                review_candidates(notification).values_list('pk', flat=True)
            ):
                raise ValidationError('Список участников изменился. Откройте проверку ещё раз.')
            EventPresence.objects.bulk_create(
                [EventPresence(notification=notification, user_id=pk) for pk in present_ids]
            )
            notification.attendance_source = notification.AttendanceSource.MANUAL
            record_action(
                reviewer,
                ActionEntry.Action.ATTENDANCE,
                notification,
                after={'Присутствовали': sorted(present_ids)},
            )

        absent_ids = _absent_user_ids(notification, present_ids)
        affected_ids = set()
        if event_type.points_present:
            affected_ids.update(present_ids)
        if event_type.points_absent:
            affected_ids.update(absent_ids)

        # Аукцион блокирует ту же строку профиля. Для пересекающихся ивентов
        # берём все профили в одном порядке, независимо от результата явки.
        profiles = (
            Profile.objects.select_for_update(of=('self',))
            .filter(user_id__in=affected_ids)
            .select_related('user')
            .order_by('pk')
        )
        if len(profiles) != len(affected_ids):
            raise Profile.DoesNotExist('Для расчёта очков нужны профили всех участников операции.')
        notifications = []
        for profile in profiles:
            user = profile.user
            if user.pk in present_ids:
                amount = event_type.points_present
                profile.add_points(amount)
                transaction_type = 'credit'
                description = f'Участие в ивенте: {title}'
                notice = prepare_notification(
                    user,
                    '⭐ Очки за ивент',
                    f'+{amount} очков активности за участие: {title}',
                    notification_type='success',
                )
            else:
                amount = min(event_type.points_absent, profile.activity_points)
                profile.activity_points -= amount
                profile.save(update_fields=['activity_points', 'earned_points'])
                transaction_type = 'debit'
                description = f'Отсутствие на ивенте: {title}'
                notice = prepare_notification(
                    user,
                    '⚠️ Пропуск ивента',
                    f'−{amount} очков активности за отсутствие: {title}',
                    notification_type='warning',
                )
            PointsTransaction.objects.create(
                user=user,
                amount=amount,
                transaction_type=transaction_type,
                description=description[:255],
            )
            notifications.append(notice)

        save_notification_batch(notifications)
        notification.points_processed_at = now
        notification.final_min_minutes = event_type.min_presence_minutes
        notification.save(
            update_fields=['points_processed_at', 'final_min_minutes', 'attendance_source']
        )

    logger.info(
        'Ивент %s: участников %s, пропусков %s', notification, len(present_ids), len(absent_ids)
    )
    return True
