"""Показывать соклановцев, которые ищут команду на арену."""

from django.contrib import messages
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db.models import F, Prefetch, Q
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST, require_safe

from core.roles import GUILD_GROUP, guild_member_required
from messaging.services import contact_queryset
from .models import GearSet, Profile


@guild_member_required
@require_safe
def arena_list(request):
    """Показать участнику гильдии его карточку и доступных для переписки игроков."""
    contacts = contact_queryset(request.user)
    players = (
        User.objects.filter(is_active=True, profile__looking_for_arena=True)
        .filter(Q(groups__name=GUILD_GROUP) | Q(is_superuser=True))
        .filter(Q(pk=request.user.pk) | Q(pk__in=contacts))
        .distinct()
        .select_related('profile')
        .prefetch_related(
            Prefetch(
                'gear_sets',
                queryset=GearSet.objects.filter(kind=F('user__profile__main_set')),
                to_attr='arena_sets',
            )
        )
        .order_by('username', 'pk')
    )
    page = Paginator(players, 24).get_page(request.GET.get('page'))
    return render(request, 'profiles/arena_list.html', {'page': page})


@guild_member_required
@require_POST
def set_arena_preference(request):
    """Изменить отметку поиска команды только для текущего игрока."""
    enabled = request.POST.get('looking_for_arena') == 'on'
    Profile.objects.filter(user=request.user).update(looking_for_arena=enabled)
    messages.success(
        request, 'Вы ищете команду на арену.' if enabled else 'Поиск команды выключен.'
    )
    return redirect('arena_list')
