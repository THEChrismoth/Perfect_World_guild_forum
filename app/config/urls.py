from pathlib import Path

from django.contrib import admin
from django.urls import path, include
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_not_required
from django.conf import settings
from django.conf.urls.static import static
from django.views.static import serve
from core.home import home
from core.modules import module_upload
from core.attendance import attendance_stats
from notifications.push_views import push_worker
from profiles.arena import arena_list


def public_media_patterns():
    """Раздавать при разработке те же публичные каталоги, что и Caddy на сервере."""
    patterns = []
    for directory in ('avatars', 'site'):
        patterns.extend(
            static(
                f'{settings.MEDIA_URL}{directory}/',
                login_not_required(serve),
                document_root=Path(settings.MEDIA_ROOT) / directory,
            )
        )
    return patterns


urlpatterns = [
    path('media/forum/posts/<path:path>', module_upload, {'module': 'forum'}, name='forum_upload'),
    path('media/auction/lots/<path:path>', module_upload, {'module': 'auction'}, name='auction_upload'),
    path('admin/', admin.site.urls),
    path('sw.js', push_worker, name='push_worker'),
    path('', home, name='home'),
    path('', include('forum.urls')),
    path('koslist/', include('koslist.urls')),
    path('profiles/', include('profiles.urls')),
    path('arena/', arena_list, name='arena_list'),
    path('attendance/', attendance_stats, name='attendance_stats'),
    path(
        'login/',
        auth_views.LoginView.as_view(
            template_name='registration/login.html', redirect_authenticated_user=True
        ),
        name='login',
    ),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('auction/', include('auction.urls', namespace='auction')),
    path('reception/', include('reception.urls')),
    path('notifications/', include('notifications.urls')),
    path('messages/', include('messaging.urls')),
    path('events/', include('events.urls')),
    path('skirmishes/', include('skirmishes.urls')),
    path('teamspeak/', include('teamspeak.urls')),
    # API для бота TeamSpeak (авторизация по TSBOT_API_TOKEN).
    path('api/tsbot/', include('teamspeak.api_urls')),
    # Вход в демо-роли. Без DEMO_MODE отвечает 404.
    path('demo/', include('demo.urls')),
] + public_media_patterns()
