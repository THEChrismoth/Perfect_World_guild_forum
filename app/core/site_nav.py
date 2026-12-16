"""Боковое меню сайта (templates/includes/site_sidebar.html). Иконки — имена из core/templatetags/ga_admin.py."""

from core.modules import modules_for
from django.urls import reverse
from django.conf import settings

from .roles import is_guild_member


def _item(label, icon, url, module, current_module, badge=0):
    return {
        'module': module,
        'label': label,
        'icon': icon,
        'url': url,
        'badge': badge,
        'current': module == current_module,
    }


def online_summary():
    """Собрать игроков за последние пять минут и общее количество активных аккаунтов."""
    from django.contrib.auth.models import User
    from forum.models import get_online_users

    users = list(get_online_users().order_by('username').only('username'))
    return {
        'users': users,
        'count': len(users),
        'total': User.objects.filter(is_active=True).count(),
    }


def build_site_nav(request):
    """Собрать группы меню с отметкой текущего раздела для вошедшего пользователя."""
    from messaging.context_processors import request_unread

    user = request.user
    match = getattr(request, 'resolver_match', None)
    # Раздел — приложение, чья страница сейчас открыта: forum, events, auction, reception…
    current = match.func.__module__.split('.')[0] if match else ''
    if match and match.url_name == 'attendance_stats':
        current = 'attendance'

    member = is_guild_member(user)
    guild_items = [
        _item('Главная', 'dashboard', reverse('home'), 'core', current),
        _item('Форум', 'message', reverse('index'), 'forum', current),
    ]
    # Ивенты и аукцион — только для членов гильдии: остальным пункта нет, а не ошибка доступа.
    if member:
        guild_items += [
            _item('Ивенты', 'swords', reverse('events:event_index'), 'events', current),
            _item('Замесы', 'zap', reverse('skirmishes:index'), 'skirmishes', current),
            _item('Статистика', 'activity', reverse('attendance_stats'), 'attendance', current),
            _item(
                'Арена Авроры',
                'users',
                reverse('arena_list'),
                'arena',
                'arena' if match and match.url_name == 'arena_list' else '',
            ),
            _item('Аукцион', 'gavel', reverse('auction:auction_index'), 'auction', current),
        ]
        if settings.DEMO_MODE:
            guild_items.append(
                _item('TeamSpeak', 'headphones', reverse('demo:teamspeak'), 'demo', current)
            )
    # Приём: член гильдии голосует по заявкам, остальные подают заявку и следят за своими.
    reception_url = reverse('reception:application_list' if member else 'reception:my_applications')
    guild_items += [
        _item('Приём в гильдию', 'file-text', reception_url, 'reception', current),
        _item('Кос-лист', 'skull', reverse('koslist'), 'koslist', current),
    ]

    modules = modules_for(request)
    guild_items = [
        item for item in guild_items
        if item['module'] not in ('forum', 'skirmishes', 'arena') or getattr(modules, item['module'])
    ]
    groups = [
        {'title': '', 'items': guild_items},
        {
            'title': 'Личное',
            'items': [
                _item(
                    'Сообщения',
                    'message',
                    reverse('messaging:inbox'),
                    'messaging',
                    current,
                    badge=request_unread(request),
                ),
            ],
        },
    ]
    if user.is_staff:
        groups.append(
            {
                'title': 'Управление',
                'items': [
                    _item(
                        'Панель управления', 'dashboard', reverse('admin:index'), 'admin', current
                    ),
                ],
            }
        )
    return groups
