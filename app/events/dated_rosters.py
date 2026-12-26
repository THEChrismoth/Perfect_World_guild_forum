"""Управление составом отдельного проведения."""

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q

from core.models import ModuleSettings
from core.roles import GUILD_GROUP, is_guild_member
from journals.actions import record_action
from journals.models import ActionEntry

from .models import DatedParty, DatedPartyMember, DatedRoster, EventNotification
from .utils import visible_invitations


def _lock_date(notification_id, actor):
    """Заблокировать проведение и проверить доступ с актуальными правами."""
    date = (
        EventNotification.objects.select_for_update(of=('self',))
        .select_related('event_type')
        .filter(pk=notification_id)
        .first()
    )
    if not date or not actor.is_authenticated or not ModuleSettings.load().events:
        raise PermissionDenied
    actor = User.objects.filter(pk=actor.pk, is_active=True).first()
    if not actor or not is_guild_member(actor):
        raise PermissionDenied
    if not visible_invitations(actor).filter(pk=date.pk).exists():
        raise PermissionDenied
    return date, actor


@transaction.atomic
def get_dated_roster(notification_id, *, actor):
    """Вернуть согласованный состав с версией или None для даты без состава."""
    date, _ = _lock_date(notification_id, actor)
    roster = (
        DatedRoster.objects.filter(notification=date)
        .prefetch_related('parties__members__user__profile')
        .first()
    )
    if roster:
        roster.manual_reserve_ids = set(
            roster.members.filter(party=None).values_list('user_id', flat=True)
        )
        confirmed = available_players(date, roster.members.values('user_id')).filter(
            pk__in=_automatic_responses(date).values('user_id')
        )
        roster.reserve_ids = roster.manual_reserve_ids.union(confirmed.values_list('pk', flat=True))
    return roster


def _party(roster, party_id):
    """Найти отряд только в пределах выбранного проведения."""
    try:
        return roster.parties.get(pk=party_id)
    except DatedParty.DoesNotExist:
        raise ValidationError('Отряд не относится к этой дате.') from None


def _can_manage(party, actor, officer_only=False):
    """Проверить право офицера или временного лидера на изменение отряда."""
    return actor.has_perm('events.change_party') or (
        not officer_only and party.members.filter(user=actor, is_leader=True).exists()
    )


def _editable_roster(notification_id, actor):
    """Проверить доступ и срок внутри транзакции изменения."""
    date, actor = _lock_date(notification_id, actor)
    if date.event_type.archived_at or not date.event_type.is_active:
        raise PermissionDenied
    if not date.response_open or not hasattr(date, 'dated_roster'):
        raise ValidationError('Состав на эту дату недоступен для изменения.')
    return date.dated_roster, actor


def _check_version(roster, version):
    """Отклонить правку устаревшей версии."""
    if version != roster.version:
        raise ValidationError('Состав изменился. Обновите страницу.', code='stale_roster')


def _for_edit(notification_id, party_id, actor, version, *, officer_only=False):
    """Проверить право редактировать выбранный отряд."""
    roster, actor = _editable_roster(notification_id, actor)
    party = _party(roster, party_id)
    if not _can_manage(party, actor, officer_only):
        raise PermissionDenied
    _check_version(roster, version)
    return party, actor


def available_players(date, assigned):
    """Выбрать активных приглашённых без отряда на эту дату."""
    return (
        date.sent_to_users.filter(is_active=True)
        .filter(Q(groups__name=GUILD_GROUP) | Q(is_superuser=True))
        .exclude(pk__in=assigned)
        .distinct()
    )


def _automatic_responses(date):
    """Выбрать подтверждения участия без ручного исключения из резерва."""
    return date.attendances.filter(status='yes', reserve_excluded=False)


def _check_player(roster, user_id):
    """Проверить, что игрок приглашён и остаётся активным членом гильдии."""
    player = roster.notification.sent_to_users.filter(pk=user_id, is_active=True).first()
    if not player or not is_guild_member(player):
        raise ValidationError('Выберите активного члена гильдии из числа приглашённых.')


def _ensure_place(party, expand, before, after):
    """При необходимости добавить одно место на дату и отметить изменение для журнала."""
    if party.members.count() < party.capacity:
        return
    if not expand:
        raise ValidationError('В отряде нет свободных мест.')
    before['Вместимость'] = party.capacity
    party.capacity += 1
    party.save(update_fields=['capacity'])
    after['Вместимость'] = party.capacity


def _member(party, user_id):
    """Найти участника в указанном отряде."""
    member = party.members.filter(user_id=user_id).first()
    if not member:
        raise ValidationError('Игрок не состоит в этом отряде.')
    return member


def _finish(roster, actor, before, after):
    """Записать изменение в журнал и вернуть новую версию."""
    roster.version += 1
    roster.save(update_fields=['version'])
    record_action(actor, ActionEntry.Action.ROSTER, roster.notification, before=before, after=after)
    return roster.version


def fill_dated_parties(permanent, player_ids, *, actor):
    """Дозаполнить открытые отряды в транзакции сохранения постоянного состава."""
    kind = permanent.event.event_type
    if not player_ids or not kind.is_active or kind.archived_at or not ModuleSettings.load().events:
        return
    dates = kind.notifications.filter(
        sent_at__isnull=False,
        points_processed_at__isnull=True,
        dated_roster__isnull=False,
    ).only(
        'event_type_id', 'event_date', 'start_time', 'duration_minutes', 'sent_at',
        'points_processed_at',
    )
    # При отправке приглашения блокировки берутся в обратном порядке. Не блокируем
    # черновики и перечитываем версию состава только после блокировки проведения.
    for candidate in dates.order_by('pk'):
        if not candidate.response_open:
            continue
        if actor is None:
            date = dates.select_for_update(of=('self',)).filter(pk=candidate.pk).first()
            if not date:
                continue
            editor = None
        else:
            try:
                date, editor = _lock_date(candidate.pk, actor)
            except PermissionDenied:
                continue
        if (
            date.event_type_id != kind.pk
            or not date.response_open
            or not hasattr(date, 'dated_roster')
        ):
            continue
        roster = date.dated_roster
        party = roster.parties.filter(number=permanent.number).first()
        if not party or (editor and not _can_manage(party, editor)):
            continue
        places = party.capacity - party.members.count()
        if places <= 0:
            continue
        # Исходный снимок защищает и тех, кого убрали до появления removed_players.
        players = (
            available_players(date, roster.members.values('user_id'))
            .filter(pk__in=player_ids)
            .exclude(pk__in=date.roster_entries.values('user_id'))
            .exclude(pk__in=roster.removed_players.values('pk'))
            .order_by('pk')
        )
        incoming = list(players.values_list('pk', flat=True)[:places])
        if incoming:
            DatedPartyMember.objects.bulk_create(
                [DatedPartyMember(roster=roster, party=party, user_id=pk) for pk in incoming]
            )
            _finish(roster, editor, {}, {'Отряд': party.number, 'Из постоянного состава': incoming})


def _assign(party, user_id):
    """Занять место свободным приглашённым или запасным."""
    roster = party.roster
    _check_player(roster, user_id)
    slot = roster.members.filter(user_id=user_id).first()
    if slot is None:
        roster.members.create(party=party, user_id=user_id)
    elif slot.party_id is None:
        slot.party = party
        slot.save(update_fields=['party'])
    else:
        raise ValidationError('Игрок уже назначен в отряд на эту дату.')
    roster.removed_players.remove(user_id)
    roster.notification.attendances.filter(user_id=user_id, reserve_excluded=True).update(
        reserve_excluded=False
    )


@transaction.atomic
def set_dated_reserve(notification_id, user_id, *, reserve, actor, version):
    """Перевести игрока в резерв или вернуть в список без отряда."""
    roster, actor = _editable_roster(notification_id, actor)
    if not actor.has_perm('events.change_party'):
        raise PermissionDenied
    _check_version(roster, version)
    slot = roster.members.filter(user_id=user_id).select_related('party').first()
    if reserve:
        _check_player(roster, user_id)
        if slot and not slot.party_id:
            raise ValidationError('Игрок уже в резерве.')
        if slot:
            roster.removed_players.add(user_id)
            roster.members.filter(pk=slot.pk).update(party=None, is_leader=False)
        else:
            roster.members.create(user_id=user_id, party=None)
    else:
        if slot and slot.party_id:
            raise ValidationError('Игрок не в резерве.')
        if not slot:
            _check_player(roster, user_id)
        excluded = _automatic_responses(roster.notification).filter(user_id=user_id).update(
            reserve_excluded=True
        )
        if slot:
            slot.delete()
        elif not excluded:
            raise ValidationError('Игрок не в резерве.')
    before = {'Отряд': slot.party.number} if slot and slot.party_id else {}
    return _finish(roster, actor, before, {'ID игрока': user_id, 'Резерв': reserve})


@transaction.atomic
def replace_dated_member(notification_id, party_id, user_id, replacement_id, *, actor, version):
    """Заменить участника без передачи лидерства и записать обе стороны замены."""
    party, actor = _for_edit(notification_id, party_id, actor, version)
    member = _member(party, user_id)
    if member.is_leader and not actor.has_perm('events.change_party'):
        raise PermissionDenied
    roster = party.roster
    if roster.notification.attendances.filter(user_id=replacement_id, status='no').exists():
        raise ValidationError('Игрок отказался от участия. Выберите другую замену.')
    if user_id == replacement_id:
        raise ValidationError('Выберите другого игрока.')
    roster.removed_players.add(user_id)
    member.delete()
    _assign(party, replacement_id)
    return _finish(
        roster, actor,
        {'Замена': user_id, 'Лидер': member.is_leader},
        {
            'Замена': replacement_id,
            'Отряд': party.number,
            'Дата': roster.notification.event_date.isoformat(),
        },
    )


@transaction.atomic
def add_dated_member(notification_id, party_id, user_id, *, actor, version, expand=False):
    """Добавить свободного приглашённого в отряд."""
    party, actor = _for_edit(notification_id, party_id, actor, version)
    roster = party.roster
    before = {}
    after = {'Отряд': party.number, 'ID игрока': user_id}
    _ensure_place(party, expand, before, after)
    _assign(party, user_id)
    return _finish(roster, actor, before, after)


@transaction.atomic
def remove_dated_member(notification_id, party_id, user_id, *, actor, version):
    """Удалить участника, разрешая снятие лидера только офицеру."""
    party, actor = _for_edit(notification_id, party_id, actor, version)
    member = _member(party, user_id)
    if member.is_leader and not actor.has_perm('events.change_party'):
        raise PermissionDenied
    party.roster.removed_players.add(user_id)
    member.delete()
    before = {'Отряд': party.number, 'ID игрока': user_id, 'Лидер': member.is_leader}
    return _finish(party.roster, actor, before, {})


@transaction.atomic
def move_dated_member(
    notification_id, party_id, target_id, user_id, *, actor, version, expand=False
):
    """Перевести игрока в другой отряд этой даты рядовым участником."""
    party, actor = _for_edit(notification_id, party_id, actor, version, officer_only=True)
    target = _party(party.roster, target_id)
    if target == party:
        raise ValidationError('Выберите другой отряд.')
    member = _member(party, user_id)
    _check_player(party.roster, user_id)
    before = {'Отряд': party.number, 'Лидер': member.is_leader}
    after = {'Отряд': target.number, 'ID игрока': user_id}
    _ensure_place(target, expand, before, after)
    member.party = target
    member.is_leader = False
    member.save(update_fields=['party', 'is_leader'])
    return _finish(party.roster, actor, before, after)


@transaction.atomic
def set_dated_leader(notification_id, party_id, user_id, *, actor, version):
    """Назначить участника лидером или снять назначение, сохраняя места игроков."""
    party, actor = _for_edit(notification_id, party_id, actor, version, officer_only=True)
    previous = party.members.filter(is_leader=True).first()
    previous_id = previous.user_id if previous else None
    if previous_id == user_id:
        return party.roster.version
    if user_id is not None:
        member = _member(party, user_id)
        _check_player(party.roster, user_id)
    if previous:
        previous.is_leader = False
        previous.save(update_fields=['is_leader'])
    if user_id is not None:
        member.is_leader = True
        member.save(update_fields=['is_leader'])
    return _finish(
        party.roster, actor,
        {'ID лидера': previous_id},
        {'Отряд': party.number, 'ID лидера': user_id},
    )
