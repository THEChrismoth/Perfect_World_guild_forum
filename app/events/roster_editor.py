"""Представление временных отрядов на странице проведения."""

from django import forms

from . import dated_rosters


def roster_context(date, actor, comment_players, replace_id=None):
    """Подготовить видимые отряды и доступных для добавления приглашённых."""
    roster = dated_rosters.get_dated_roster(date.pk, actor=actor)
    if not roster:
        return {}
    officer = actor.has_perm('events.change_party')
    kind = date.event_type
    editable = date.response_open and kind.is_active and not kind.archived_at
    show_answers = officer
    parties = []
    assigned = set()
    for party in roster.parties.all():
        members = list(party.members.all())
        assigned.update(m.user_id for m in members)
        mine = next((m for m in members if m.user_id == actor.pk), None)
        if not officer and not mine:
            continue
        if mine and mine.is_leader:
            show_answers = True
        parties.append({
            'id': party.pk,
            'number': party.number,
            'capacity': party.capacity,
            'members': members,
            'mine': bool(mine),
            'has_leader': any(m.is_leader for m in members),
            'can_edit': editable and (officer or mine.is_leader),
        })

    managing = any(p['can_edit'] for p in parties)
    candidates = []
    if managing:
        candidates = list(
            dated_rosters.available_players(date, assigned)
            .select_related('profile')
            .order_by('username')
        )
    votes = date.attendances.all()
    if not show_answers:
        votes = votes.filter(user=actor)
    answers = {vote.user_id: vote for vote in votes}

    def annotate(player):
        """Добавить ответ и только разрешённый в отчёте комментарий."""
        vote = answers.get(player.pk)
        player.answer = vote.status if vote else 'none'
        if vote and (comment_players is None or player.pk in comment_players):
            player.answer_comment = vote.comment

    def player_class(player):
        """Получить код класса, если профиль заполнен."""
        return getattr(getattr(player, 'profile', None), 'player_class', '')

    replacing = None
    for party in parties:
        for member in party['members']:
            annotate(member.user)
            if (
                party['can_edit'] and (officer or not member.is_leader)
                and str(member.user_id) == replace_id
            ):
                replacing = member
    reserves = roster.reserve_ids
    for player in candidates:
        annotate(player)
        player.reserve = player.pk in reserves
        player.manual_reserve = player.pk in roster.manual_reserve_ids
    if replacing:
        wanted = player_class(replacing.user)
        candidates = [p for p in candidates if p.answer != 'no']
        for player in candidates:
            player.preferred = (
                player.reserve and player.answer == 'yes' and wanted
                and player_class(player) == wanted
            )
        candidates.sort(key=lambda p: not p.preferred)
    visible = candidates if replacing else candidates + [
        m.user for party in parties for m in party['members']
    ]
    return {
        'roster_version': roster.version,
        'dated_parties': parties,
        'managing': managing,
        'in_reserve': actor.pk in reserves,
        'available_players': [p for p in candidates if not p.reserve],
        'reserve_players': [p for p in candidates if p.reserve],
        'replacing': replacing,
        'replacements': candidates if replacing else [],
        'roster_classes': sorted({
            p.profile.get_player_class_display() for p in visible
            if player_class(p)
        }),
        'show_answers': show_answers,
        'roster_closed': not editable,
    }


class RosterChange(forms.Form):
    """Параметры одного изменения состава."""

    version = forms.IntegerField(min_value=1, max_value=2**63 - 1)
    party = forms.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    player = forms.IntegerField(min_value=1, max_value=2**63 - 1)
    target = forms.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    expand = forms.BooleanField(required=False)
    action = forms.ChoiceField(choices=[(key, key) for key in (
        'add', 'remove', 'move', 'leader', 'clear', 'reserve', 'release', 'replace'
    )])

    def apply(self, date, actor):
        """Передать проверенные параметры сервису проведения."""
        data = self.cleaned_data
        args = date.pk, data['party']
        kwargs = {'actor': actor, 'version': data['version']}
        player = data['player']
        action = data['action']
        if action in ('reserve', 'release'):
            dated_rosters.set_dated_reserve(date.pk, player, reserve=action == 'reserve', **kwargs)
            return
        if not data['party']:
            raise forms.ValidationError('Выберите отряд.')
        if action == 'replace':
            if not data['target']:
                raise forms.ValidationError('Выберите замену.')
            dated_rosters.replace_dated_member(*args, player, data['target'], **kwargs)
        elif action == 'move':
            if not data['target']:
                raise forms.ValidationError('Выберите отряд для перевода.')
            dated_rosters.move_dated_member(
                *args, data['target'], player, expand=data['expand'], **kwargs
            )
        elif action == 'add':
            dated_rosters.add_dated_member(*args, player, expand=data['expand'], **kwargs)
        elif action == 'remove':
            dated_rosters.remove_dated_member(*args, player, **kwargs)
        else:
            dated_rosters.set_dated_leader(*args, player if action == 'leader' else None, **kwargs)
