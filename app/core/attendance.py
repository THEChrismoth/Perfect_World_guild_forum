"""Сводная посещаемость плановых ивентов и замесов гильдии."""

from datetime import datetime, time, timedelta

from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db.models import Count, F, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe

from events.utils import visible_invitations
from skirmishes.models import Participant, Skirmish
from teamspeak.models import EventPresence
from .models import SiteSettings
from .roles import GUILD_GROUP, guild_member_required


def _count_for_player(marks):
    """Посчитать отметки одного игрока отдельно для каждого вида сбора."""
    counts = (
        marks.filter(user_id=OuterRef('pk'))
        .order_by()
        .values('user_id')
        .annotate(visits=Count('pk'))
        .values('visits')
    )
    return Coalesce(Subquery(counts), 0)


@guild_member_required
@require_safe
def attendance_stats(request):
    """Показать итоги доступных сборов и число посещений действующих соклановцев."""
    period = '30' if request.GET.get('period') == '30' else 'all'
    events = visible_invitations(request.user).filter(
        sent_at__isnull=False, points_processed_at__isnull=False
    )
    skirmishes = Skirmish.objects.filter(reviewed_at__isnull=False)
    if period == '30':
        first_day = timezone.localdate() - timedelta(days=29)
        events = events.filter(event_date__gte=first_day)
        skirmishes = skirmishes.filter(
            started_at__gte=timezone.make_aware(datetime.combine(first_day, time.min))
        )

    event_marks = EventPresence.objects.filter(
        notification__in=events,
        minutes__gte=Coalesce(
            'notification__final_min_minutes', 'notification__event_type__min_presence_minutes'
        ),
    )
    skirmish_marks = Participant.objects.filter(skirmish__in=skirmishes).filter(
        Q(attendance_override=True)
        | Q(attendance_override__isnull=True, minutes__gte=F('skirmish__min_minutes'))
    )
    players = (
        User.objects.filter(is_active=True)
        .filter(Q(groups__name=GUILD_GROUP) | Q(is_superuser=True))
        .distinct()
        .only('username')
        .annotate(
            event_visits=_count_for_player(event_marks),
            skirmish_visits=_count_for_player(skirmish_marks),
        )
        .annotate(total_visits=F('event_visits') + F('skirmish_visits'))
        .order_by('-total_visits', 'username', 'pk')
    )
    guild_visible = (
        SiteSettings.load().statistics_visibility == SiteSettings.StatisticsVisibility.GUILD
    )
    if not guild_visible:
        players = players.filter(pk=request.user.pk)
    my_visits = players.filter(pk=request.user.pk).values_list('total_visits', flat=True).first()
    return render(
        request,
        'core/attendance.html',
        {
            'period': period,
            'guild_visible': guild_visible,
            'event_count': events.count(),
            'skirmish_count': skirmishes.count(),
            'my_visits': my_visits or 0,
            'page': Paginator(players, 30).get_page(request.GET.get('page')),
        },
    )
