import re
import shutil
import smtplib
import tempfile
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.templatetags.static import static
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from .models import SiteSettings
from .secrets import SECRET_PREFIX


class GuildGroupTests(TestCase):
    def test_migrate_provisions_group_and_preserves_existing_members_and_permissions(self):
        from django.contrib.auth.models import Group, Permission

        from .roles import GUILD_GROUP

        group = Group.objects.get(name=GUILD_GROUP)
        self.assertFalse(group.user_set.exists())
        self.assertFalse(group.permissions.exists())
        group.delete()
        call_command('migrate', verbosity=0, interactive=False)
        group = Group.objects.get(name=GUILD_GROUP)
        user = User.objects.create_user('member')
        user.groups.add(group)
        permission = Permission.objects.get(codename='view_user', content_type__app_label='auth')
        group.permissions.add(permission)
        call_command('migrate', verbosity=0, interactive=False)
        self.assertEqual(Group.objects.get(name=GUILD_GROUP).pk, group.pk)
        self.assertTrue(user.groups.filter(pk=group.pk).exists())
        self.assertTrue(group.permissions.filter(pk=permission.pk).exists())


class PluralTests(SimpleTestCase):
    def test_russian_plural_forms(self):
        from .dashboard import _plural

        forms = ('сообщение', 'сообщения', 'сообщений')
        expected = {
            0: 'сообщений',
            1: 'сообщение',
            2: 'сообщения',
            4: 'сообщения',
            5: 'сообщений',
            11: 'сообщений',
            12: 'сообщений',
            14: 'сообщений',
            21: 'сообщение',
            22: 'сообщения',
            111: 'сообщений',
            101: 'сообщение',
        }
        for number, word in expected.items():
            with self.subTest(number=number):
                self.assertEqual(_plural(number, *forms), word)


@override_settings(SECURE_SSL_REDIRECT=False)
class DashboardTests(TestCase):
    def setUp(self):
        from datetime import timedelta

        from django.contrib.auth.models import Group
        from django.utils import timezone

        from auction.models import AuctionLot
        from reception.models import Application

        self.admin = User.objects.create_superuser('admin', password='pass')
        guild = Group.objects.get(name='Член гильдии')
        member = User.objects.create_user('member', password='pass')
        member.groups.add(guild)
        candidate = User.objects.create_user('candidate', password='pass')
        Application.objects.create(user=candidate, player_class='Маг', development_plans='Расти')
        AuctionLot.objects.create(
            name='Старый лот', initial_price=10, end_date=timezone.now() - timedelta(hours=1)
        )

    def test_superuser_dashboard(self):
        self.client.force_login(self.admin)

        response = self.client.get(reverse('admin:index'))

        self.assertEqual(response.status_code, 200)
        dashboard = response.context['dashboard']
        labels = {stat['label']: stat['value'] for stat in dashboard['stats']}
        self.assertEqual(labels['Заявки на рассмотрении'], 1)
        self.assertEqual(labels['Члены гильдии'], 1)
        alert_texts = ' '.join(alert['text'] for alert in dashboard['alerts'])
        self.assertIn('заявки', alert_texts)
        self.assertIn('ждут завершения', alert_texts)
        self.assertIn('копии выключены', alert_texts)
        self.assertIsNotNone(dashboard['backup'])
        # Штрих и пробел каждого сегмента кольца — ровно один круг, иначе сегмент уезжает за его пределы.
        for segment in dashboard['applications_chart']['segments']:
            self.assertAlmostEqual(segment['dash'] + segment['gap'], 100)
        hints = {stat['label']: stat['hint'] for stat in dashboard['stats']}
        self.assertEqual(hints['Активные лоты'], '1 ждёт завершения')
        self.assertContains(response, 'Требует внимания')
        self.assertContains(response, 'candidate')

    def test_all_dashboard_links_open(self):
        self.client.force_login(self.admin)
        dashboard = self.client.get(reverse('admin:index')).context['dashboard']

        urls = [stat['url'] for stat in dashboard['stats'] if stat['url']]
        urls += [alert['url'] for alert in dashboard['alerts'] if alert['url']]
        urls += [action['url'] for action in dashboard['actions'] if not action.get('post')]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url, follow=True)
                self.assertEqual(response.status_code, 200)

    def test_staff_without_permissions_sees_no_system_blocks(self):
        staff = User.objects.create_user('officer', password='pass', is_staff=True)
        self.client.force_login(staff)

        response = self.client.get(reverse('admin:index'))

        self.assertEqual(response.status_code, 200)
        dashboard = response.context['dashboard']
        self.assertIsNone(dashboard['backup'])
        self.assertEqual(dashboard['alerts'], [])
        self.assertNotIn('Пользователи', [stat['label'] for stat in dashboard['stats']])

    def test_site_name_in_admin_header(self):
        site = SiteSettings.load()
        site.site_name = 'Ermitage'
        site.save()
        self.client.force_login(self.admin)

        response = self.client.get(reverse('admin:index'))

        self.assertContains(response, '<span class="brand-text">Ermitage</span>', html=True)

    def test_accent_color_saved_to_profile(self):
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse('admin:set_accent'), {'accent': 'teal', 'next': '/admin/'}
        )

        self.assertRedirects(response, '/admin/')
        self.admin.profile.refresh_from_db()
        self.assertEqual(self.admin.profile.accent_color, 'teal')
        self.assertContains(self.client.get(reverse('admin:index')), "dataset.accent = 'teal'")

    def test_guild_accent_from_site_settings(self):
        site = SiteSettings.load()
        site.accent_color = 'pink'
        site.save()
        self.client.force_login(self.admin)

        # По умолчанию в профиле «как у гильдии» — админка в цвете из настроек сайта.
        response = self.client.get(reverse('admin:index'))
        self.assertEqual(self.admin.profile.accent_color, '')
        self.assertContains(response, "dataset.accent = 'pink'")
        self.assertContains(response, 'title="Цвет гильдии — розовый"')

        # Свой цвет важнее цвета гильдии, а «Цвет гильдии» снова возвращает к настройке сайта.
        self.client.post(reverse('admin:set_accent'), {'accent': 'teal'})
        self.assertContains(self.client.get(reverse('admin:index')), "dataset.accent = 'teal'")
        self.client.post(reverse('admin:set_accent'), {'accent': 'guild'})
        self.admin.profile.refresh_from_db()
        self.assertEqual(self.admin.profile.accent_color, '')
        self.assertContains(self.client.get(reverse('admin:index')), "dataset.accent = 'pink'")

    def test_accent_color_background_request_and_bad_values(self):
        self.client.force_login(self.admin)

        response = self.client.post(
            reverse('admin:set_accent'), {'accent': 'pink'}, headers={'X-Requested-With': 'fetch'}
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(
            self.client.post(reverse('admin:set_accent'), {'accent': 'red'}).status_code, 400
        )
        self.assertEqual(self.client.get(reverse('admin:set_accent')).status_code, 405)
        # Чужой адрес возврата не принимаем — возвращаем на главную админки.
        response = self.client.post(
            reverse('admin:set_accent'), {'accent': 'blue', 'next': 'https://evil.example/'}
        )
        self.assertRedirects(response, reverse('admin:index'))
        self.admin.profile.refresh_from_db()
        self.assertEqual(self.admin.profile.accent_color, 'blue')

    def test_cancel_auction_page_renders(self):
        from auction.models import AuctionLot

        lot = AuctionLot.objects.get(name='Старый лот')
        self.client.force_login(self.admin)

        response = self.client.get(reverse('admin:auction_cancel_auction', args=[lot.pk]))

        self.assertContains(response, 'Что произойдёт')
        self.assertContains(response, 'Отменить аукцион')


@override_settings(SECURE_SSL_REDIRECT=False)
class SiteSettingsAdminTests(TestCase):
    FORM = {
        'site_name': 'Гильдия',
        'accent_color': 'indigo',
        'statistics_visibility': 'guild',
        'email_port': '587',
        'email_security': 'tls',
        'email_host': '',
        'email_host_user': '',
        'email_host_password': '',
        'email_from': '',
        'captcha_site_key': '',
        'captcha_private_key': '',
        'skirmish_ts_channel': '',
        'skirmish_min_minutes': '10',
        'skirmish_include_children': 'on',
    }

    def setUp(self):
        self.admin = User.objects.create_superuser(
            'admin', email='admin@example.com', password='pass'
        )
        self.client.force_login(self.admin)
        self.url = reverse('admin:core_sitesettings_change', args=[SiteSettings.load().pk])

    def post(self, **fields):
        return self.client.post(self.url, {**self.FORM, **fields})

    def test_statistics_visibility_can_be_changed_from_site_settings(self):
        self.assertContains(self.client.get(self.url), 'name="statistics_visibility"')
        for visibility in ('personal', 'guild'):
            with self.subTest(visibility=visibility):
                self.assertEqual(self.post(statistics_visibility=visibility).status_code, 302)
                self.assertEqual(SiteSettings.load().statistics_visibility, visibility)

    def test_secrets_encrypted_and_kept_when_left_empty(self):
        self.post(
            email_host='smtp.example.com',
            email_host_password='mail-pass',
            captcha_private_key='captcha-secret',
        )
        site = SiteSettings.load()
        self.assertTrue(site.email_host_password.startswith(SECRET_PREFIX))
        self.assertNotIn('captcha-secret', site.captcha_private_key)

        response = self.client.get(self.url)
        self.assertNotContains(response, 'mail-pass')
        self.assertNotContains(response, 'captcha-secret')

        # Повторное сохранение с пустыми полями не стирает секреты.
        self.post(email_host='smtp.example.com', site_name='Ermitage', accent_color='orange')
        site = SiteSettings.load()
        self.assertEqual(site.get_email_password(), 'mail-pass')
        self.assertEqual(site.get_captcha_private_key(), 'captcha-secret')
        self.assertEqual(site.site_name, 'Ermitage')
        self.assertEqual(site.accent_color, 'orange')

    def test_verification_requires_mail(self):
        response = self.post(email_verification='on')

        self.assertContains(response, 'Сначала настройте почту')
        self.assertFalse(SiteSettings.load().email_verification)

    def test_captcha_requires_keys(self):
        response = self.post(captcha_enabled='on')

        self.assertContains(response, 'Укажите Site key')
        self.assertContains(response, 'Укажите Private key')
        self.assertFalse(SiteSettings.load().captcha_enabled)

    def test_only_superuser(self):
        staff = User.objects.create_user('officer', password='pass', is_staff=True)
        self.client.force_login(staff)

        self.assertNotEqual(self.client.get(self.url).status_code, 200)

    def test_test_email_button(self):
        self.post(email_host='smtp.example.com', email_host_password='p')

        with mock.patch('core.admin.send_site_mail') as send:
            response = self.client.post(reverse('admin:core_send_test_email'), follow=True)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[2], ['admin@example.com'])
        self.assertContains(response, 'Тестовое письмо отправлено')

        with mock.patch(
            'core.admin.send_site_mail', side_effect=smtplib.SMTPAuthenticationError(535, b'bad')
        ):
            response = self.client.post(reverse('admin:core_send_test_email'), follow=True)
        self.assertContains(response, 'пароль приложения')


class HashedStaticTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.static_root = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.static_root, ignore_errors=True)
        cls.overrides = override_settings(STATIC_ROOT=cls.static_root, DEBUG=False)
        cls.overrides.enable()
        cls.addClassCleanup(cls.overrides.disable)
        call_command('collectstatic', interactive=False, verbosity=0)

    def test_hash_in_file_name(self):
        self.assertRegex(static('css/style.css'), r'^/static/css/style\.[0-9a-f]{12}\.css$')

    def test_name_changes_with_content(self):
        # Имя зависит от содержимого: так браузер узнаёт о новой версии файла.
        url = static('forum/css/forum.css')
        other = static('css/style.css')
        self.assertNotEqual(
            re.search(r'\.([0-9a-f]{12})\.', url).group(1),
            re.search(r'\.([0-9a-f]{12})\.', other).group(1),
        )

    def test_missing_file_does_not_break_page(self):
        self.assertEqual(
            static('auction_icons/not-uploaded.png'), '/static/auction_icons/not-uploaded.png'
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class SiteNavTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('member', password='pass')
        self.client.force_login(self.user)

    def current_items(self, url):
        html = self.client.get(url).content.decode()
        sidebar = html[html.find('id="site-sidebar"') : html.find('</aside>')]
        return re.findall(r'class="site-nav-link is-current".*?<span>([^<]+)</span>', sidebar, re.S)

    def test_current_section_highlighted(self):
        from django.contrib.auth.models import Group

        self.user.groups.add(Group.objects.get(name='Член гильдии'))

        self.assertEqual(self.current_items('/'), ['Главная'])
        self.assertEqual(self.current_items(reverse('index')), ['Форум'])
        self.assertEqual(self.current_items(reverse('events:event_index')), ['Ивенты'])
        self.assertEqual(self.current_items(reverse('auction:auction_index')), ['Аукцион'])
        self.assertEqual(self.current_items('/koslist/'), ['Кос-лист'])

    def test_events_and_auction_only_for_guild_members(self):
        # Не член гильдии — пунктов «Ивенты» и «Аукцион» в меню нет.
        response = self.client.get('/')
        self.assertNotContains(response, f'href="{reverse("auction:auction_index")}"')
        self.assertNotContains(response, f'href="{reverse("events:event_index")}"')

    def test_reception_link_depends_on_membership(self):
        from django.contrib.auth.models import Group

        self.assertContains(self.client.get('/'), f'href="{reverse("reception:my_applications")}"')
        self.user.groups.add(Group.objects.get(name='Член гильдии'))
        self.assertContains(self.client.get('/'), f'href="{reverse("reception:application_list")}"')

    def test_unread_notifications_badge(self):
        from notifications.utils import send_notification

        # Без непрочитанных — перечёркнутый колокольчик.
        self.assertContains(self.client.get('/'), 'Новых уведомлений нет')
        send_notification(user=self.user, title='Привет', message='Тест')
        response = self.client.get('/')
        self.assertContains(response, '<span class="notifications-badge">1</span>', html=True)
        self.assertContains(response, 'Уведомления: 1 новых')

    def test_theme_menu_on_site_and_login(self):
        # Выбор темы — в браузере; здесь проверяем, что меню с тремя режимами есть на сайте и на входе.
        for url, client in (('/', self.client), (reverse('login'), self.client_class())):
            html = client.get(url).content.decode()
            with self.subTest(url=url):
                for choice in ('light', 'dark', 'auto'):
                    self.assertIn(f'data-theme-choice-option="{choice}"', html)

    def test_online_block_and_profile_menu(self):
        from datetime import timedelta
        from django.utils import timezone

        offline = User.objects.create_user('offline', password='pass')
        offline.profile.last_activity = timezone.now() - timedelta(hours=1)
        offline.profile.save()
        response = self.client.get('/')

        # Онлайн только сам пользователь (его активность отмечается при каждом запросе), всего — двое.
        self.assertContains(
            response,
            '<span class="site-online-value"><i class="site-online-dot" aria-hidden="true"></i>'
            '<b>1</b> / 2</span>',
            html=True,
        )
        self.assertContains(
            response, f'<a href="{reverse("profile_view", args=["member"])}">member</a>', html=True
        )
        self.assertContains(response, 'Редактировать профиль')


@override_settings(SECURE_SSL_REDIRECT=False)
class SiteSettingsTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_user('member', password='pass'))

    def test_default_name_shown(self):
        response = self.client.get('/')

        self.assertContains(response, '<title>Главная · Гильдия</title>', html=True)

    def test_changed_name_shown(self):
        settings = SiteSettings.load()
        settings.site_name = 'Ermitage'
        settings.save()

        response = self.client.get('/')

        self.assertContains(response, '<title>Главная · Ermitage</title>', html=True)
        self.assertContains(response, '<span class="site-brand-text">Ermitage</span>', html=True)

    def test_only_one_record(self):
        SiteSettings(site_name='Первая').save()
        SiteSettings(site_name='Вторая').save()

        self.assertEqual(SiteSettings.objects.count(), 1)
        self.assertEqual(SiteSettings.load().site_name, 'Вторая')


@override_settings(SECURE_SSL_REDIRECT=False)
class SystemGroupAdminTests(TestCase):
    def test_superuser_cannot_rename_or_delete_system_groups(self):
        from django.contrib.auth.models import Group
        from .roles import SYSTEM_GROUPS

        self.client.force_login(User.objects.create_superuser('group-admin'))
        other = Group.objects.create(name='Свободная группа')
        listing = reverse('admin:auth_group_changelist')
        protected = Group.objects.filter(name__in=SYSTEM_GROUPS)
        both = self.client.post(listing, {
            'action': 'delete_selected', '_selected_action': list(protected.values_list('pk', flat=True)),
        }, follow=True)
        self.assertContains(both, 'системные группы. Их нельзя удалить.')
        for name in SYSTEM_GROUPS:
            with self.subTest(name=name):
                group = Group.objects.get(name=name)
                url = reverse('admin:auth_group_change', args=[group.pk])
                page = self.client.get(url)
                self.assertNotContains(page, 'name="name"')
                self.assertNotContains(page, reverse('admin:auth_group_delete', args=[group.pk]))
                self.client.post(url, {'name': 'Новое имя'})
                delete = reverse('admin:auth_group_delete', args=[group.pk])
                self.assertEqual(self.client.post(delete, {'post': 'yes'}).status_code, 403)
                single = self.client.post(listing, {
                    'action': 'delete_selected', '_selected_action': [group.pk],
                }, follow=True)
                self.assertContains(single, f'«{name}» — системная группа. Её нельзя удалить.')
                self.assertNotContains(single, 'Не удается удалить')
                mixed = self.client.post(listing, {
                    'action': 'delete_selected', '_selected_action': [group.pk, other.pk],
                    'post': 'yes',
                }, follow=True)
                self.assertContains(mixed, 'Остальные группы сохранены.')
                group.refresh_from_db()
                self.assertEqual(group.name, name)
                other.refresh_from_db()
        self.client.post(reverse('admin:auth_group_change', args=[other.pk]), {'name': 'Новая'})
        other.refresh_from_db()
        self.assertEqual(other.name, 'Новая')
        self.client.post(listing, {
            'action': 'delete_selected', '_selected_action': [other.pk], 'post': 'yes',
        })
        self.assertFalse(Group.objects.filter(pk=other.pk).exists())


class PartyLeaderGroupTests(TestCase):
    def test_migration_creates_and_restores_group_without_global_access(self):
        from django.contrib.auth.models import Group

        from .roles import PARTY_LEADER_GROUP, ensure_guild_group

        group = Group.objects.get(name=PARTY_LEADER_GROUP)
        self.assertFalse(group.permissions.exists())
        user = User.objects.create_user('leader')
        user.groups.add(group)
        user.refresh_from_db()
        self.assertFalse(user.is_staff)
        self.assertFalse(user.has_perm('events.change_party'))
        ensure_guild_group(using='default')
        self.assertTrue(user.groups.filter(pk=group.pk).exists())
        group.delete()
        ensure_guild_group(using='default')
        self.assertEqual(Group.objects.filter(name=PARTY_LEADER_GROUP).count(), 1)


class ModeratorRoleTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        from .roles import MODERATOR_GROUP

        # Группу создает post_migrate — в тестовой базе она уже есть.
        self.group = Group.objects.get(name=MODERATOR_GROUP)
        self.user = User.objects.create_user('mod', password='pass')

    def test_group_permissions(self):
        self.user.groups.add(self.group)
        user = User.objects.get(pk=self.user.pk)
        for perm in [
            'auction.change_auctionlot',
            'reception.change_application',
            'events.add_eventnotification',
            'auth.view_user',
        ]:
            with self.subTest(perm=perm):
                self.assertTrue(user.has_perm(perm))
        for perm in [
            'auth.change_user',
            'core.change_sitesettings',
            'backups.view_backuprecord',
            'forum.delete_post',
        ]:
            with self.subTest(perm=perm):
                self.assertFalse(user.has_perm(perm))

    def test_permissions_restored_and_custom_kept(self):
        from django.contrib.auth.models import Permission

        from .roles import ensure_moderator_group

        custom = Permission.objects.get(codename='change_post')
        self.group.permissions.set([custom])
        ensure_moderator_group()
        self.assertTrue(self.group.permissions.filter(codename='change_auctionlot').exists())
        self.assertTrue(self.group.permissions.filter(pk=custom.pk).exists())

    def test_staff_follows_group(self):
        self.user.groups.add(self.group)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_staff)
        self.user.groups.remove(self.group)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_staff)

    def test_staff_follows_group_from_group_side(self):
        self.group.user_set.add(self.user)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_staff)
        self.group.user_set.clear()
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_staff)

    def test_clear_groups(self):
        self.user.groups.add(self.group)
        self.user.groups.clear()
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_staff)

    def test_other_groups_do_not_touch_staff(self):
        from django.contrib.auth.models import Group

        other = Group.objects.get(name='Член гильдии')
        self.user.is_staff = True
        self.user.save()
        self.user.groups.add(other)
        self.user.groups.remove(other)
        self.user.groups.clear()
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_staff)

    def test_superuser_keeps_staff(self):
        admin = User.objects.create_superuser('admin', password='pass')
        admin.groups.add(self.group)
        admin.groups.remove(self.group)
        admin.refresh_from_db()
        self.assertTrue(admin.is_staff)

    def test_menu_link_and_admin_sections(self):
        self.client.login(username='mod', password='pass')
        self.assertNotContains(self.client.get('/'), 'Панель управления')
        self.user.groups.add(self.group)
        self.assertContains(self.client.get('/'), 'Панель управления')
        self.assertEqual(
            self.client.get(reverse('admin:auction_auctionlot_changelist')).status_code, 200
        )
        # Поиск игроков при записи в отряд ивента.
        autocomplete = self.client.get(
            reverse('admin:autocomplete'),
            {
                'app_label': 'events',
                'model_name': 'partymember',
                'field_name': 'user',
                'term': 'mo',
            },
        )
        self.assertEqual(autocomplete.status_code, 200)
        settings_url = reverse('admin:core_sitesettings_change', args=[SiteSettings.load().pk])
        self.assertEqual(self.client.get(settings_url).status_code, 403)

    def test_moderator_notified_about_application(self):
        from notifications.models import Notification
        from notifications.utils import send_notification_to_admins

        self.user.groups.add(self.group)
        User.objects.create_user('player')
        admin = User.objects.create_superuser('admin')
        send_notification_to_admins('t', 'm', perm='reception.change_application')
        self.assertEqual(
            set(Notification.objects.values_list('user__username', flat=True)), {'mod', 'admin'}
        )
        # Без perm — как раньше, только суперпользователям.
        Notification.objects.all().delete()
        send_notification_to_admins('t', 'm')
        self.assertEqual(list(Notification.objects.values_list('user', flat=True)), [admin.pk])
