"""Сводная посещаемость плановых ивентов и замесов гильдии."""

from dataclasses import dataclass
from datetime import time, timedelta

from django import forms
from core.modules import modules_for
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db.models import Count, Exists, F, OuterRef, Q
from django.db.models.functions import Coalesce
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe

from events.models import EventAttendance, EventNotification
from events.utils import visible_invitations
from skirmishes.models import Participant, Skirmish
from teamspeak.models import EventPresence
from .models import SiteSettings
from .roles import GUILD_GROUP, guild_member_required


class StatisticsFilters(forms.Form):
    date_from = forms.DateField(
        label='Дата от',
        required=False,
        widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
    )
    date_to = forms.DateField(
        label='Дата до',
        required=False,
        widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
    )
    gathering = forms.ChoiceField(label='Событие', required=False)

    def clean(self):
        data = super().clean()
        if data.get('date_from') and data.get('date_to') and data['date_from'] > data['date_to']:
            self.add_error('date_to', 'Конечная дата должна быть не раньше начальной.')
        return data


def _gathering_choices(events, skirmishes):
    """Объединить завершённые ивенты и замесы в один список от новых к старым."""
    options = []
    for pk, day, start, subject, kind in events.values_list(
        'pk', 'event_date', 'start_time', 'subject', 'event_type__name'
    ):
        title = kind if subject == f'{kind} · {day:%d.%m.%Y}' else subject or kind
        options.append((day, start or time.min, f'event-{pk}', f'{title} ({day:%d.%m.%Y})'))
    for pk, started, title in skirmishes.values_list('pk', 'started_at', 'title'):
        local = timezone.localtime(started)
        options.append(
            (
                local.date(),
                local.time(),
                f'skirmish-{pk}',
                f'Замес · {title} ({local:%d.%m.%Y %H:%M})',
            )
        )
    options.sort(reverse=True)
    return [('', 'Все события')] + [(key, label) for _, _, key, label in options]


def _filter_gatherings(events, skirmishes, filters):
    """Применить обе границы периода по дате сбора в часовом поясе сайта."""
    if not filters.is_valid():
        return events.none(), skirmishes.none()
    start = filters.cleaned_data['date_from']
    end = filters.cleaned_data['date_to']
    if start:
        events = events.filter(event_date__gte=start)
        skirmishes = skirmishes.filter(started_at__date__gte=start)
    if end:
        events = events.filter(event_date__lte=end)
        skirmishes = skirmishes.filter(started_at__date__lte=end)
    selected = filters.cleaned_data['gathering']
    if selected:
        kind, pk = selected.split('-')
        if kind == 'event':
            return events.filter(pk=pk), skirmishes.none()
        return events.none(), skirmishes.filter(pk=pk)
    return events, skirmishes


def _percentage(present, missed):
    total = present + missed
    return round(100 * present / total) if total else None


@dataclass
class PlayerAttendance:
    pk: int
    username: str
    event_visits: int = 0
    skirmish_visits: int = 0
    missed: int = 0
    unanswered: int = 0
    no_shows: int = 0

    @property
    def total_visits(self):
        return self.event_visits + self.skirmish_visits

    @property
    def percent(self):
        return _percentage(self.total_visits, self.missed)


def _player_rows(players, events, skirmishes):
    """Свести ответы, приглашения без ответа и фактическую явку без повторного счёта."""
    rows = {pk: PlayerAttendance(pk, name) for pk, name in players.values_list('pk', 'username')}
    present = EventPresence.objects.filter(
        Q(notification__attendance_source=EventNotification.AttendanceSource.MANUAL)
        | Q(
            minutes__gte=Coalesce(
                'notification__final_min_minutes', 'notification__event_type__min_presence_minutes'
            )
        ),
    )
    for group in (
        present.filter(notification__in=events, user_id__in=rows)
        .order_by()
        .values('user_id')
        .annotate(n=Count('pk'))
    ):
        rows[group['user_id']].event_visits = group['n']

    # Ответ может сохраниться и у игрока вне списка рассылки. Считаем его один раз.
    answers = EventAttendance.objects.filter(notification__in=events, user_id__in=rows)
    missed_answer = ~Exists(
        present.filter(user_id=OuterRef('user_id'), notification_id=OuterRef('notification_id'))
    )
    for group in (
        answers.order_by()
        .values('user_id')
        .annotate(
            missed=Count('pk', filter=missed_answer),
            no_shows=Count('pk', filter=Q(status='yes') & missed_answer),
        )
    ):
        row = rows[group['user_id']]
        row.missed = group['missed']
        row.no_shows = group['no_shows']

    invite_key = {
        'user_id': OuterRef('user_id'),
        'notification_id': OuterRef('eventnotification_id'),
    }
    unanswered = EventNotification.sent_to_users.through.objects.filter(
        eventnotification__in=events, user_id__in=rows
    ).exclude(Exists(EventAttendance.objects.filter(**invite_key)))
    for group in (
        unanswered.order_by()
        .values('user_id')
        .annotate(n=Count('pk'), missed=Count('pk', filter=~Exists(present.filter(**invite_key))))
    ):
        row = rows[group['user_id']]
        row.unanswered = group['n']
        row.missed += group['missed']

    participants = Participant.objects.filter(skirmish__in=skirmishes, user_id__in=rows)
    attended = Q(attendance_override=True) | Q(
        attendance_override__isnull=True, minutes__gte=F('skirmish__min_minutes')
    )
    for group in (
        participants.order_by()
        .values('user_id')
        .annotate(n=Count('pk'), visits=Count('pk', filter=attended))
    ):
        row = rows[group['user_id']]
        row.skirmish_visits = group['visits']
        row.missed += group['n'] - group['visits']
    return rows


@guild_member_required
@require_safe
def attendance_stats(request):
    """Показать сводку и строки игроков с учётом прав и выбранных сборов."""
    today = timezone.localdate()
    events = visible_invitations(request.user).filter(
        sent_at__isnull=False, points_processed_at__isnull=False, event_date__lte=today
    )
    skirmishes = Skirmish.objects.filter(reviewed_at__isnull=False, started_at__lte=timezone.now())
    if not modules_for(request).events:
        events = events.none()
    if not modules_for(request).skirmishes:
        skirmishes = skirmishes.none()
    params = request.GET.copy()
    if params.get('period') == '30' and not (params.get('date_from') or params.get('date_to')):
        params.update(
            {'date_from': (today - timedelta(days=29)).isoformat(), 'date_to': today.isoformat()}
        )
    filters = StatisticsFilters(params)
    filters.fields['gathering'].choices = _gathering_choices(events, skirmishes)
    events, skirmishes = _filter_gatherings(events, skirmishes, filters)
    guild_visible = (
        SiteSettings.load().statistics_visibility == SiteSettings.StatisticsVisibility.GUILD
    )
    players = (
        User.objects.filter(is_active=True)
        .filter(Q(groups__name=GUILD_GROUP) | Q(is_superuser=True))
        .distinct()
    )
    if not guild_visible:
        players = players.filter(pk=request.user.pk)
    rows = _player_rows(players, events, skirmishes)
    my_row = rows.get(request.user.pk)
    ranked = sorted(
        rows.values(), key=lambda row: (-row.total_visits, row.username.casefold(), row.pk)
    )
    visits = sum(row.total_visits for row in ranked)
    missed = sum(row.missed for row in ranked)
    return render(
        request,
        'core/attendance.html',
        {
            'filters': filters,
            'guild_visible': guild_visible,
            'event_count': events.count(),
            'skirmish_count': skirmishes.count(),
            'my_visits': my_row.total_visits if my_row else 0,
            'summary': {
                'visits': visits,
                'missed': missed,
                'percent': _percentage(visits, missed),
                'no_shows': sum(row.no_shows for row in ranked),
            },
            'page': Paginator(ranked, 30).get_page(request.GET.get('page')),
        },
    )
