"""Представление временных отрядов на странице проведения."""

from django import forms
from django.db.models import Q

from core.roles import GUILD_GROUP
from . import dated_rosters


def roster_context(date, actor):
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
            date.sent_to_users.filter(is_active=True)
            .filter(Q(groups__name=GUILD_GROUP) | Q(is_superuser=True))
            .exclude(pk__in=assigned)
            .select_related('profile').distinct().order_by('username')
        )
    votes = date.attendances.all()
    if not show_answers:
        votes = votes.filter(user=actor)
    answers = dict(votes.values_list('user_id', 'status'))
    for party in parties:
        for member in party['members']:
            member.answer = answers.get(member.user_id, 'none')
    for player in candidates:
        player.answer = answers.get(player.pk, 'none')
    return {
        'roster_version': roster.version,
        'dated_parties': parties,
        'available_players': candidates,
        'show_answers': show_answers,
        'roster_closed': not editable,
    }


class RosterChange(forms.Form):
    """Параметры одного изменения состава."""

    version = forms.IntegerField(min_value=1, max_value=2**63 - 1)
    party = forms.IntegerField(min_value=1, max_value=2**63 - 1)
    player = forms.IntegerField(min_value=1, max_value=2**63 - 1)
    target = forms.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    action = forms.ChoiceField(choices=[(key, key) for key in (
        'add', 'remove', 'move', 'leader', 'clear'
    )])

    def apply(self, date, actor):
        """Передать проверенные параметры сервису проведения."""
        data = self.cleaned_data
        args = date.pk, data['party']
        kwargs = {'actor': actor, 'version': data['version']}
        player = data['player']
        action = data['action']
        if action == 'move':
            if not data['target']:
                raise forms.ValidationError('Выберите отряд для перевода.')
            dated_rosters.move_dated_member(*args, data['target'], player, **kwargs)
        elif action == 'add':
            dated_rosters.add_dated_member(*args, player, **kwargs)
        elif action == 'remove':
            dated_rosters.remove_dated_member(*args, player, **kwargs)
        else:
            dated_rosters.set_dated_leader(*args, player if action == 'leader' else None, **kwargs)
