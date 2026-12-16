"""Единая проверка доступности разделов сайта."""

from urllib.parse import urlsplit

from django.http import Http404
from django.urls import Resolver404, resolve
from django.utils.deprecation import MiddlewareMixin

from .models import ModuleSettings


def modules_for(request):
    """Загрузить настройки один раз за запрос."""
    if not hasattr(request, '_guild_modules'):
        request._guild_modules = ModuleSettings.load()
    return request._guild_modules


def route_module(match):
    """Определить модуль по обработчику или маршруту админки."""
    if match.view_name in ('arena_list', 'arena_preference'):
        return 'arena'
    if match.view_name == 'demo:skirmish_presence':
        return 'skirmishes'
    if match.namespace == 'admin':
        app = match.kwargs.get('app_label') or (match.url_name or '').split('_')[0]
    else:
        app = getattr(match.func, '__module__', '').split('.')[0]
    if app in ('forum', 'skirmishes'):
        return app
    return None


class ModuleMiddleware(MiddlewareMixin):
    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        module = route_module(match)
        if match.view_name == 'admin:autocomplete':
            app = request.GET.get('app_label')
            if app in ('forum', 'skirmishes'):
                module = app
            elif app == 'events' and request.GET.get('field_name') == 'forum_subcategory':
                module = 'forum'
        if module and not getattr(modules_for(request), module):
            raise Http404
        return None


def notification_module(kind, link):
    """Определить раздел уведомления по его типу или ссылке."""
    if kind in ('forum', 'arena', 'skirmishes'):
        return kind
    if link:
        try:
            return route_module(resolve(urlsplit(link).path))
        except (Resolver404, ValueError):
            pass
    return None
