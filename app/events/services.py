from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.crypto import salted_hmac

from journals.actions import record_action
from journals.models import ActionEntry

from .dated_rosters import fill_dated_parties
from .models import Event, Party, PartyMember, EventNotification, EventAttendance


def roster_version(party, member_ids):
    """Связать форму с конкретным отрядом, лидером и набором участников."""
    state = (party.pk, party.leader_id, sorted(member_ids))
    return salted_hmac('events.roster', repr(state), algorithm='sha256').hexdigest()


def validate_roster(party, leader, members):
    """Проверить вместимость отряда и единственное назначение каждого игрока.

    Args:
        party: Отряд с доступным типом ивента.
        leader: Лидер либо None для свободного места лидера.
        members: Участники без отдельно указанного лидера.

    Raises:
        ValidationError: Есть дубли, превышена вместимость или игрок занят в другом отряде.
    """
    ids = [user.pk for user in members]
    if leader:
        ids.append(leader.pk)
    if len(ids) != len(set(ids)):
        raise ValidationError('Лидер не должен повторяться среди участников.')
    if len(ids) > party.event.event_type.party_size:
        raise ValidationError('В отряде недостаточно мест с учётом лидера.')
    others = Party.objects.filter(event_id=party.event_id).exclude(pk=party.pk)
    if (
        others.filter(leader_id__in=ids).exists()
        or PartyMember.objects.filter(party__in=others, user_id__in=ids).exists()
    ):
        raise ValidationError('Игрок уже назначен в другой отряд этого ивента.')


@transaction.atomic
def save_party_roster(party, leader, members, *, actor=None, version=None):
    """Сохранить отряд под блокировкой общего постоянного состава.

    Args:
        party: Сохраняемый отряд.
        leader: Новый лидер либо None.
        members: Новый состав участников без лидера.
        actor: Пользователь, редактирующий состав, если нужно записать действие.
        version: Подпись состава при открытии формы.

    Returns:
        Отряд с сохранённым лидером и актуальным составом.

    Raises:
        ValidationError: Состав не прошёл проверку вместимости или назначений.
        Event.DoesNotExist: Общий состав ивента удалён.
        Party.DoesNotExist: Редактируемый отряд удалён.
    """
    Event.objects.select_for_update().get(pk=party.event_id)
    party = (
        Party.objects.select_for_update(of=('self',))
        .select_related('event__event_type')
        .get(pk=party.pk)
    )
    if party.event.event_type.archived_at:
        raise PermissionDenied
    if actor is not None and not actor.has_perm('events.change_party'):
        if party.leader_id != actor.pk or leader != actor or not party.event.event_type.is_active:
            raise PermissionDenied
    original = sorted(party.members.values_list('user_id', flat=True))
    if version is not None and version != roster_version(party, original):
        raise ValidationError(
            'Состав уже изменён другим пользователем. Ваши правки не сохранены. Откройте актуальный состав.'
        )
    members = list(members)
    validate_roster(party, leader, members)
    before = (
        {
            'ID лидера': party.leader_id,
            'ID участников': original,
        }
        if actor is not None
        else None
    )
    party.leader = leader
    party.save(update_fields=['leader'])
    selected = {user.pk for user in members}
    party.members.exclude(user_id__in=selected).delete()
    existing = set(party.members.values_list('user_id', flat=True))
    PartyMember.objects.bulk_create(
        [PartyMember(party=party, user=user) for user in members if user.pk not in existing]
    )
    fill_dated_parties(party, selected | {party.leader_id} if leader else selected, actor=actor)
    after = {'ID лидера': party.leader_id, 'ID участников': sorted(selected)}
    if actor is not None and before != after:
        record_action(actor, ActionEntry.Action.ROSTER, party, before=before, after=after)
    return party


@transaction.atomic
def move_party_member(source, target_id, user_id, actor):
    """Перенести игрока внутри одного ивента с проверкой обоих составов под общей блокировкой."""
    if not actor.has_perm('events.change_party'):
        raise PermissionDenied
    event = Event.objects.select_for_update().get(pk=source.event_id)
    parties = {
        party.pk: party for party in event.parties.filter(pk__in=[source.pk, target_id])
        .select_related('leader', 'event__event_type').prefetch_related('members__user')
    }
    if len(parties) != 2:
        raise ValidationError('Выберите другой отряд этого ивента.')
    source, target = parties[source.pk], parties[target_id]
    if not source.event.event_type.is_active or source.event.event_type.archived_at:
        raise PermissionDenied
    members = {m.user_id: m.user for m in source.members.all()}
    player = members.pop(user_id, None)
    if not player:
        raise ValidationError('Игрок больше не числится участником исходного отряда.')
    from core.roles import is_guild_member

    if not player.is_active or not is_guild_member(player):
        raise ValidationError('Игрок недоступен для переноса.')
    save_party_roster(source, source.leader, members.values(), actor=actor)
    incoming = [m.user for m in target.members.all()] + [player]
    save_party_roster(target, target.leader, incoming, actor=actor)
    return player, target


@transaction.atomic
def save_response(notification_id, user, status, comment, *, preserve_comment=False):
    """Сохранить ответ приглашённого под блокировкой даты проведения.

    Args:
        notification_id: ID приглашения на дату ивента.
        user: Получатель приглашения.
        status: Код ответа из EventAttendance.STATUS_CHOICES.
        comment: Комментарий длиной до 2000 символов.
        preserve_comment: Сохранить прежний комментарий вместо переданного.

    Returns:
        Созданный или обновлённый ответ игрока.

    Raises:
        EventNotification.DoesNotExist: Приглашение не найдено.
        ValidationError: Ответы закрыты, пользователь не приглашён или данные некорректны.
    """
    notification = EventNotification.objects.select_for_update().get(pk=notification_id)
    if not notification.response_open:
        raise ValidationError('Приём ответов завершён или приглашение ещё не отправлено.')
    if not notification.sent_to_users.filter(pk=user.pk).exists():
        raise ValidationError('Ответить могут только получатели приглашения.')
    if status not in dict(EventAttendance.STATUS_CHOICES):
        raise ValidationError('Выберите вариант ответа.')
    if preserve_comment:
        # Быстрый ответ меняет только статус: переносы строк комментария не проходят через скрытое поле.
        stored_comment = (
            EventAttendance.objects.filter(notification=notification, user=user)
            .values_list('comment', flat=True)
            .first()
        )
        comment = stored_comment or ''
    if len(comment) > 2000:
        raise ValidationError('Комментарий не должен превышать 2000 символов.')
    defaults = {'status': status, 'comment': comment}
    # Повторное «Буду» и правка комментария не отменяют решение офицера.
    if status != 'yes':
        defaults['reserve_excluded'] = False
    response, _ = EventAttendance.objects.update_or_create(
        notification=notification, user=user, defaults=defaults
    )
    return response
