"""Снять экраны для README и руководства на временной демонстрационной базе.

Запуск: uv run --with playwright python docs/capture_readme.py
Перед первым запуском: uv run --with playwright python -m playwright install chromium
"""

import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
from wsgiref.simple_server import make_server, WSGIRequestHandler

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'docs' / 'images'


def main():
    with tempfile.TemporaryDirectory(prefix='guild-readme-') as temporary:
        database = Path(temporary, 'demo.sqlite3')
        os.environ.update(
            DEBUG='True',
            DEMO_MODE='False',
            USE_HTTPS='False',
            PYTHON_DOTENV_DISABLED='1',
            DJANGO_SECRET_KEY=secrets.token_urlsafe(48),
            PRIVATE_MESSAGES_KEYS=Fernet.generate_key().decode('ascii'),
            WEB_PUSH_ENABLED='True',
            WEB_PUSH_SUBJECT='https://example.org',
            WEB_PUSH_KEY_FILE=str(Path(temporary, 'vapid.key')),
            BACKUP_DIR=str(Path(temporary, 'backups')),
            ALLOWED_HOSTS='127.0.0.1,localhost,testserver',
            DATABASE_URL='sqlite:///' + database.as_posix(),
            DJANGO_SETTINGS_MODULE='config.settings',
        )
        sys.path.insert(0, str(ROOT / 'app'))
        import django

        django.setup()
        from django.conf import settings
        from django.core.management import call_command
        from django.test import Client, override_settings
        from django.contrib.auth.models import User
        from django.contrib.staticfiles.handlers import StaticFilesHandler
        from django.core.wsgi import get_wsgi_application
        from django.db import connections
        from django.urls import reverse
        from backups.models import BackupSettings
        from demo.private_messages import example_message
        from forum.models import Topic
        from journals.errors import record_issue
        from journals.models import ErrorEntry
        from messaging.models import Conversation
        from reception.models import Application
        from reception.services import send_to_voting

        config = settings.DATABASES['default']
        if config['ENGINE'] != 'django.db.backends.sqlite3' or Path(config['NAME']) != database:
            raise RuntimeError('Для снимков нужна отдельная временная SQLite-база.')
        config['CONN_MAX_AGE'] = 0
        settings.MEDIA_ROOT = str(Path(temporary, 'media'))
        call_command('migrate', verbosity=0)
        call_command('init_push_key', verbosity=0)
        with override_settings(DEMO_MODE=True):
            call_command('demo_seed', verbosity=0)
        admin = User.objects.get(username='Северянка')
        admin.is_superuser = True
        admin.save(update_fields=['is_superuser'])
        member = User.objects.get(username='Искра')
        application = Application.objects.select_related('user').get(status='voting')
        candidate = application.user
        topic = Topic.objects.get(title='Расстановка на ТВ: кто где стоит')
        topic_url = reverse('topic_detail', args=[topic.slug])
        with override_settings(DEMO_MODE=True):
            example_message(member, admin, 'Буду на КХ. В какой канал заходить перед сбором?')
            example_message(admin, member, 'В канал «КХ» за десять минут до начала.')
        low, high = sorted((admin.pk, member.pk))
        dialog = Conversation.objects.get(low_user_id=low, high_user_id=high)
        send_to_voting(Application.objects.get(status='pending'), admin)
        record_issue(ErrorEntry.Issue.TEAMSPEAK_TASK, location='Привязка аккаунта')
        backup_url = reverse('admin:backups_backupsettings_change', args=[BackupSettings.load().pk])
        cookies = {}
        for user in (member, candidate, admin):
            client = Client()
            client.force_login(user)
            cookies[user.pk] = {
                'name': settings.SESSION_COOKIE_NAME,
                'value': client.cookies[settings.SESSION_COOKIE_NAME].value,
            }

        class QuietHandler(WSGIRequestHandler):
            def log_message(self, *args):
                pass

        server = make_server(
            '127.0.0.1', 0, StaticFilesHandler(get_wsgi_application()), handler_class=QuietHandler
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f'http://127.0.0.1:{server.server_port}'
        from playwright.sync_api import sync_playwright

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel='chromium')
                desktop = {'width': 1280, 'height': 880}
                member_context = session(browser, url, cookies[member.pk], viewport=desktop)
                player = member_context.new_page()
                for theme in ('dark', 'light'):
                    player.emulate_media(color_scheme=theme)
                    capture(player, '/', 'Дашборд гильдии', f'dashboard-{theme}')
                    player.set_viewport_size({'width': 520, 'height': 820})
                    capture(
                        player,
                        topic_url,
                        topic.title,
                        f'preview-forum-{theme}',
                        through='.forum-posts',
                    )
                    player.set_viewport_size(desktop)
                capture(player, '/arena/', 'Арена Авроры', 'arena', through='.arena-grid')
                player.emulate_media(color_scheme='dark')
                capture(
                    player,
                    '/attendance/',
                    'Статистика',
                    'attendance',
                    through='tbody tr:nth-child(5)',
                )
                capture(
                    player,
                    '/auction/',
                    'Аукцион',
                    'auction',
                    through='.ac-section:last-of-type',
                )
                capture(player, '/skirmishes/', 'Замесы', 'skirmishes', through='.sk-history')
                capture(
                    player,
                    reverse('profile_view', args=[member.username]),
                    member.username,
                    'profile',
                    through='.pf-stats-card',
                )
                capture(
                    player,
                    dialog.get_absolute_url(),
                    'Личные сообщения',
                    'messages',
                    through='.pm-panel',
                )
                capture(player, '/koslist/', 'Кос-лист', 'kos-list', through='.ui-stack')
                capture(
                    player,
                    '/notifications/',
                    '🔔 Все уведомления',
                    'notifications',
                    through='.notifications-list-page > :nth-child(2)',
                )
                with override_settings(DEMO_MODE=True):
                    open_page(player, '/demo/teamspeak/', 'TeamSpeak и бот гильдии')
                    player.screenshot(
                        path=OUT / 'teamspeak-demo.png',
                        full_page=True,
                        clip=player.locator('.demo-ts-page').bounding_box(),
                        animations='disabled',
                    )
                mobile = session(
                    browser,
                    url,
                    cookies[member.pk],
                    viewport={'width': 390, 'height': 844},
                    is_mobile=True,
                    has_touch=True,
                )
                phone = mobile.new_page()
                open_page(phone, '/', 'Дашборд гильдии')
                phone.locator('.notifications-btn').click()
                menu = phone.locator('#notificationsMenu')
                menu.get_by_role('button', name='Удалить все').wait_for()
                phone.screenshot(path=OUT / 'notifications-mobile.png', animations='disabled')
                open_page(phone, '/notifications/push/', 'Пуш-уведомления')
                phone.get_by_role('button', name='Включить уведомления').wait_for()
                phone.screenshot(path=OUT / 'push-mobile.png', animations='disabled')
                mobile.close()
                member_context.close()

                guest = browser.new_page(base_url=url, viewport=desktop, locale='ru-RU')
                open_page(guest, reverse('register'), 'Создание аккаунта', level=2)
                guest.locator('.auth-card').screenshot(path=OUT / 'registration.png')
                guest.close()
                applicant = session(browser, url, cookies[candidate.pk], viewport=desktop)
                capture(
                    applicant.new_page(),
                    '/',
                    f'Добро пожаловать, {candidate.username}',
                    'candidate',
                    through='.hd-candidate-grid',
                )
                applicant.close()

                context = session(
                    browser, url, cookies[admin.pk], viewport={'width': 1440, 'height': 940}
                )
                page = context.new_page()
                capture(
                    page,
                    '/',
                    'Дашборд гильдии',
                    'dashboard-management',
                    through='.hd-quick-actions',
                )
                capture(page, '/events/tv/', 'ТВ', 'event-parties', through='.ev-parties')
                capture(
                    page,
                    reverse('admin:reception_application_change', args=[application.pk]),
                    f'{candidate.username} {application.get_status_display()}',
                    'application',
                )
                capture(
                    page,
                    reverse('admin:activity_management'),
                    'Таблица активности участников',
                    'activity',
                    through='.class-section:nth-child(2)',
                )
                capture(
                    page,
                    reverse('admin:journals_actionentry_changelist'),
                    'Журнал действий',
                    'journal-actions',
                )
                capture(
                    page,
                    reverse('admin:journals_errorentry_changelist'),
                    'Журнал ошибок',
                    'journal-errors',
                )
                open_page(page, backup_url, 'Расписание', level=2)
                page.locator('fieldset').filter(
                    has=page.get_by_role('heading', name='Расписание')
                ).screenshot(path=OUT / 'backup-schedule.png')
                capture_admin_appearance(page)
                browser.close()
        finally:
            server.shutdown()
            server.server_close()
            connections.close_all()


def session(browser, url, cookie, **display):
    """Открыть изолированный браузерный контекст с сессией демо-игрока."""
    context = browser.new_context(
        base_url=url,
        locale='ru-RU',
        timezone_id='Europe/Moscow',
        color_scheme='dark',
        device_scale_factor=1,
        reduced_motion='reduce',
        **display,
    )
    context.add_cookies([{**cookie, 'url': url}])
    return context


def open_page(page, route, heading, *, level=1):
    """Дождаться заголовка нужной страницы и загрузки её шрифтов."""
    response = page.goto(route)
    if not response or not response.ok:
        raise RuntimeError(f'Не удалось открыть {route}')
    page.get_by_role('heading', name=heading, level=level, exact=True).wait_for()
    page.evaluate('document.fonts.ready')


def capture(page, route, heading, filename, *, through=None):
    """Снять окно целиком или область руководства до заданного элемента включительно."""
    open_page(page, route, heading)
    clip = None
    if through:
        main = page.get_by_role('main').bounding_box()
        bottom = page.locator(through).bounding_box()
        clip = {
            'x': main['x'],
            'y': main['y'],
            'width': main['width'],
            'height': bottom['y'] + bottom['height'] - main['y'] + 16,
        }
    page.screenshot(
        path=OUT / f'{filename}.png', clip=clip, full_page=bool(clip), animations='disabled'
    )


def capture_admin_appearance(page):
    """Снять обзор гильдии для руководства и выбор цвета в меню администратора."""
    page.goto('/admin/')
    for theme in ('light', 'dark'):
        page.evaluate('(theme) => localStorage.setItem("theme", theme)', theme)
        open_page(page, '/admin/', 'Обзор гильдии')
        page.wait_for_function(
            '(theme) => document.documentElement.dataset.theme === theme', arg=theme
        )
        page.screenshot(path=OUT / f'preview-admin-{theme}.png', animations='disabled')

    page.locator('.ga-user-menu > summary').click()
    menu = page.locator('.ga-user-dropdown')
    menu.get_by_role('button', name='Индиго', exact=True).wait_for()
    bounds = menu.bounding_box()
    left = max(0, bounds['x'] - 12)
    page.screenshot(
        path=OUT / 'admin-colors.png',
        clip={
            'x': left,
            'y': 0,
            'width': page.viewport_size['width'] - left,
            'height': bounds['y'] + bounds['height'] + 12,
        },
        animations='disabled',
    )


if __name__ == '__main__':
    main()
