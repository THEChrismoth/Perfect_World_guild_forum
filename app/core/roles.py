"""Роли на сайте.

Член гильдии — игрок в группе «Член гильдии»: ему открыты аукцион и ивенты, он голосует по заявкам.
Кто не в гильдии, видит форум и подаёт заявку на вступление.

Модератор ведет аукцион, прием заявок, ивенты и замесы, без настроек сайта, бэкапов и пользователей.
Администратор — суперпользователь, у него полная админ-панель. Модератор — игрок в группе
«Модератор»: группа создается сама при миграциях, а доступ в админ-панель (is_staff)
выдается и снимается вместе с группой.
"""

from functools import wraps

from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied

GUILD_GROUP = 'Член гильдии'
PARTY_LEADER_GROUP = 'Пати-лидер'
SYSTEM_GROUPS = (GUILD_GROUP, PARTY_LEADER_GROUP)


def ensure_guild_group(using, **kwargs):
    """Создать группы игроков при установке и восстановить недостающие при обновлении."""
    for name in SYSTEM_GROUPS:
        Group.objects.using(using).get_or_create(name=name)


def is_guild_member(user):
    """Проверить членство в гильдии с равным доступом для суперпользователя."""
    if not user.is_authenticated:
        return False
    return user.is_superuser or user.groups.filter(name=GUILD_GROUP).exists()


def guild_member_required(view):
    """Ограничить страницу членами гильдии; вход проверяет LoginRequiredMiddleware."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not is_guild_member(request.user):
            raise PermissionDenied('Раздел доступен только членам гильдии')
        return view(request, *args, **kwargs)

    return wrapper


MODERATOR_GROUP = 'Модератор'
MODERATOR_APPS = ['auction', 'reception', 'events', 'skirmishes']
# Просмотр игроков нужен, чтобы выбирать участников отрядов в ивентах (поиск по игрокам).
MODERATOR_EXTRA_PERMISSIONS = [('auth', 'view_user')]


def moderator_permissions():
    permissions = Permission.objects.filter(content_type__app_label__in=MODERATOR_APPS)
    for app_label, codename in MODERATOR_EXTRA_PERMISSIONS:
        permissions |= Permission.objects.filter(
            content_type__app_label=app_label, codename=codename
        )
    return permissions


def ensure_moderator_group(**kwargs):
    """Создать группу модераторов и выдать права на обслуживаемые разделы после миграций.

    Права только добавляются — то, что администратор выдал группе вручную, сохраняется.
    """
    group, _ = Group.objects.get_or_create(name=MODERATOR_GROUP)
    group.permissions.add(*moderator_permissions())
