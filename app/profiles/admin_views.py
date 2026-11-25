import json
from django.contrib import admin
from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import render, get_object_or_404
from django.http import JsonResponse
from django.contrib.auth.models import User, Group
from django.contrib import messages
from django.db import transaction
from django.views.decorators.http import require_POST
from journals.actions import record_action, snapshot
from journals.models import ActionEntry
from .models import Profile


@staff_member_required
def activity_management(request):
    # Получаем группу "Член гильдии".
    guild_group = Group.objects.filter(name='Член гильдии').first()

    # Получаем всех пользователей в группе "Член гильдии".
    if guild_group:
        users = User.objects.filter(groups=guild_group)
    else:
        users = User.objects.none()
        messages.warning(request, 'Группа "Член гильдии" не найдена. Создайте её в админ-панели.')

    # Сортируем по классу персонажа.
    profiles = []
    for user in users:
        if hasattr(user, 'profile') and user.profile.player_class:
            profiles.append(user.profile)

    # Группируем по классам.
    class_dict = {}
    for profile in profiles:
        class_name = profile.player_class
        if class_name not in class_dict:
            # Получаем русское название класса.
            class_display = dict(Profile.CLASS_CHOICES).get(class_name, class_name)
            class_dict[class_name] = {
                'name': class_display,
                'icon': profile.get_icon_url(),
                'members': [],
            }
        class_dict[class_name]['members'].append(profile)

    # Сортируем членов внутри каждого класса по имени пользователя.
    for class_data in class_dict.values():
        class_data['members'].sort(key=lambda x: x.user.username)

    # Сортируем классы по названию.
    sorted_classes = sorted(class_dict.items(), key=lambda x: x[1]['name'])

    context = {
        # Шапка, меню и название сайта как на остальных страницах админки.
        **admin.site.each_context(request),
        'class_dict': sorted_classes,
        'title': 'Таблица активности участников',
    }
    return render(request, 'admin/activity_management.html', context)


def _log_admin_change(profile, old_balance, admin_user):
    """Записать изменение баланса из таблицы активности в историю очков игрока."""
    from auction.models import PointsTransaction

    delta = profile.activity_points - old_balance
    if delta:
        PointsTransaction.objects.create(
            user=profile.user,
            amount=abs(delta),
            transaction_type='credit' if delta > 0 else 'debit',
            description=f'Корректировка администратором {admin_user.username}'[:255],
        )


@staff_member_required
@require_POST
def update_activity_points(request):
    """Обработать запрос обновления очков активности.

    CSRF-токен передается из JS в заголовке X-CSRFToken.
    """
    try:
        data = json.loads(request.body)
        profile_id = data.get('profile_id')
        field = data.get('field')
        value = data.get('value')
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or value < 0
            or field not in ('current', 'spent', 'earned')
        ):
            return JsonResponse({'success': False, 'error': 'Invalid field or value'})

        with transaction.atomic():
            profile = get_object_or_404(Profile.objects.select_for_update(), id=profile_id)
            old_balance = profile.activity_points
            before = snapshot(profile)

            if field == 'current':
                profile.activity_points = value
            elif field == 'spent':
                profile.activity_points = max(0, old_balance + profile.spent_points - value)
                profile.spent_points = value
            else:
                profile.activity_points = max(0, old_balance + value - profile.earned_points)
            # Сохранение профиля пересчитывает общее число начисленных очков.
            profile.save()
            _log_admin_change(profile, old_balance, request.user)
            after = snapshot(profile)
            if before != after:
                record_action(
                    request.user, ActionEntry.Action.POINTS, profile, before=before, after=after
                )
    except Exception as error:
        return JsonResponse({'success': False, 'error': str(error)})
    return JsonResponse(
        {
            'success': True,
            'current': profile.activity_points,
            'spent': profile.spent_points,
            'earned': profile.earned_points,
        }
    )
