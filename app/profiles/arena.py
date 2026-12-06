"""Показывать соклановцев, которые ищут команду на арену."""

import re

from django.contrib import messages
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db import connection
from django.db.models import Exists, F, OuterRef, Prefetch, Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST, require_safe

from core.roles import GUILD_GROUP, guild_member_required
from messaging.services import contact_queryset
from .forms import ArenaSearchForm
from .models import GearSet, Profile


@guild_member_required
@require_safe
def arena_list(request):
    """Показать участнику гильдии его карточку и доступных для переписки игроков."""
    contacts = contact_queryset(request.user)
    main_sets = GearSet.objects.filter(kind=F('user__profile__main_set'))
    players = (
        User.objects.filter(is_active=True, profile__looking_for_arena=True)
        .filter(Q(groups__name=GUILD_GROUP) | Q(is_superuser=True))
        .filter(Q(pk=request.user.pk) | Q(pk__in=contacts))
        .distinct()
        .select_related('profile')
        .prefetch_related(
            Prefetch(
                'gear_sets',
                queryset=main_sets,
                to_attr='arena_sets',
            )
        )
        .order_by('username', 'pk')
    )
    form = ArenaSearchForm(request.GET)
    if form.is_valid():
        if form.cleaned_data['classes']:
            players = players.filter(profile__player_class__in=form.cleaned_data['classes'])
        nickname = form.cleaned_data['q']
        if nickname:
            # SQLite LIKE игнорирует регистр только у ASCII, а ники часто кириллические.
            if connection.vendor == 'sqlite':
                players = players.filter(username__iregex=re.escape(nickname))
            else:
                players = players.filter(username__icontains=nickname)
        thresholds = {
            f'{stat}__gte': form.cleaned_data[f'min_{stat}']
            for stat in ('pa', 'pz')
            if form.cleaned_data[f'min_{stat}'] is not None
        }
        if thresholds:
            players = players.filter(Exists(main_sets.filter(user_id=OuterRef('pk'), **thresholds)))
    else:
        players = players.none()
    page = Paginator(players, 24).get_page(request.GET.get('page'))
    filtered = any(request.GET.get(name) for name in form.fields)
    return render(
        request, 'profiles/arena_list.html', {'page': page, 'form': form, 'filtered': filtered}
    )


@guild_member_required
@require_POST
def set_arena_preference(request):
    """Изменить отметку поиска команды только для текущего игрока."""
    enabled = request.POST.get('looking_for_arena') == 'on'
    Profile.objects.filter(user=request.user).update(looking_for_arena=enabled)
    messages.success(
        request, 'Вы ищете команду на арену.' if enabled else 'Поиск команды выключен.'
    )
    return redirect(reverse('arena_list', query=request.GET))
