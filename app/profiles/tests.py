import io
import json
import re
import smtplib
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.mail import get_connection
from django.test import TestCase, override_settings
from django.urls import reverse

from core.models import SiteSettings
from notifications.models import Notification


@override_settings(SECURE_SSL_REDIRECT=False)
class ClosedSiteTests(TestCase):
    """Без входа сайт не виден: открываются только вход, регистрация и служебные адреса."""

    def test_guest_redirected_to_login(self):
        for url in [
            '/',
            '/koslist/',
            reverse('auction:auction_index'),
            reverse('events:event_index'),
            reverse('notifications:notification_list'),
        ]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertRedirects(
                    response, f'{reverse("login")}?next={url}', fetch_redirect_response=False
                )

    def test_auth_pages_use_guild_accent(self):
        site = SiteSettings.load()
        site.accent_color = 'teal'
        site.save()

        self.assertContains(self.client.get(reverse('login')), 'data-accent="teal"')
        self.assertContains(self.client.get(reverse('register')), 'data-accent="teal"')

    def test_login_and_register_open_for_guest(self):
        self.assertEqual(self.client.get(reverse('login')).status_code, 200)
        self.assertEqual(self.client.get(reverse('register')).status_code, 200)
        self.assertEqual(self.client.get(reverse('admin:login')).status_code, 200)

    def test_bot_api_checks_token_not_login(self):
        # Бот не входит в аккаунт: без токена API отвечает отказом, а не уводит на страницу входа.
        response = self.client.get('/api/tsbot/state/')
        self.assertEqual(response.status_code, 403)

    def test_logged_in_user_sees_site_and_skips_login(self):
        self.client.force_login(User.objects.create_user('member', password='pass'))

        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertRedirects(self.client.get(reverse('login')), '/', fetch_redirect_response=False)
        self.assertRedirects(
            self.client.get(reverse('register')), '/', fetch_redirect_response=False
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class SiteAccentTests(TestCase):
    """Выбор цвета оформления в меню профиля на сайте — для любого игрока, не только для администраторов."""

    def setUp(self):
        self.user = User.objects.create_user('member', password='pass')
        self.url = reverse('profile_accent')

    def test_player_saves_color_and_it_applies_everywhere(self):
        self.client.force_login(self.user)

        response = self.client.post(
            self.url, {'accent': 'teal'}, headers={'X-Requested-With': 'fetch'}
        )

        self.assertEqual(response.status_code, 204)
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.accent_color, 'teal')
        self.assertContains(self.client.get('/'), 'data-accent="teal"')
        # Кружок выбранного цвета отмечен в меню.
        self.assertContains(self.client.get('/'), 'value="teal" class="site-swatch"')

    def test_guild_color_resets_choice(self):
        site = SiteSettings.load()
        site.accent_color = 'pink'
        site.save()
        self.client.force_login(self.user)
        self.client.post(self.url, {'accent': 'teal'})

        response = self.client.post(self.url, {'accent': 'guild', 'next': '/koslist/'})

        self.assertRedirects(response, '/koslist/', fetch_redirect_response=False)
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.accent_color, '')
        self.assertContains(self.client.get('/'), 'data-accent="pink"')

    def test_bad_values_and_guest(self):
        self.assertEqual(
            self.client.post(self.url, {'accent': 'teal'}).status_code, 302
        )  # гостя — на вход
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(self.url, {'accent': 'red'}).status_code, 400)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        response = self.client.post(self.url, {'accent': 'blue', 'next': 'https://evil.example/'})
        self.assertRedirects(response, '/', fetch_redirect_response=False)


@override_settings(SECURE_SSL_REDIRECT=False)
class ActivityMenuTests(TestCase):
    def test_menu_item_opens_activity_page(self):
        admin = User.objects.create_superuser('admin', password='pass')
        self.client.force_login(admin)

        response = self.client.get(reverse('admin:profiles_dummymodel_changelist'))

        self.assertRedirects(response, reverse('admin:activity_management'))


def locmem_connection(*args, **kwargs):
    """Письма складываются в django.core.mail.outbox вместо отправки по SMTP."""
    return get_connection('django.core.mail.backends.locmem.EmailBackend')


def captcha_response(payload):
    response = mock.MagicMock()
    response.read.return_value = json.dumps(payload).encode()
    response.__enter__.return_value = response
    return response


@override_settings(SECURE_SSL_REDIRECT=False)
class RegistrationTests(TestCase):
    FORM = {
        'username': 'newbie',
        'email': 'newbie@example.com',
        'player_class': 'mag',
        'password1': 'Very-Strong-Pass-42',
        'password2': 'Very-Strong-Pass-42',
    }

    def configure(self, **fields):
        site = SiteSettings.load()
        for name, value in fields.items():
            setattr(site, name, value)
        site.save()

    def register(self, **extra):
        return self.client.post(reverse('register'), {**self.FORM, **extra})

    def test_without_verification_user_active_and_logged_in(self):
        response = self.register()

        self.assertRedirects(response, '/')
        user = User.objects.get(username='newbie')
        self.assertTrue(user.is_active)
        self.assertEqual(int(self.client.session['_auth_user_id']), user.pk)
        self.assertEqual(user.profile.player_class, 'mag')

    def test_class_required_and_shown_with_icons(self):
        page = self.client.get(reverse('register'))
        self.assertContains(page, 'class_icon/priest.png')
        self.assertContains(page, 'Выберите класс')

        response = self.register(player_class='')
        self.assertContains(response, 'Выберите класс персонажа')
        self.assertFalse(User.objects.filter(username='newbie').exists())

        response = self.register(player_class='hacker')
        self.assertFalse(User.objects.filter(username='newbie').exists())
        # Выбранный класс не теряется, если в форме другая ошибка.
        response = self.register(player_class='dru', password2='different')
        self.assertContains(response, 'value="dru" checked')

    @mock.patch('core.mail.get_mail_connection', locmem_connection)
    def test_with_verification_email_sent_and_link_activates(self):
        self.configure(
            email_verification=True,
            email_host='smtp.example.com',
            email_from='Гильдия <noreply@example.com>',
        )

        response = self.register()

        self.assertRedirects(response, reverse('login'))
        user = User.objects.get(username='newbie')
        self.assertFalse(user.is_active)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['newbie@example.com'])
        self.assertEqual(mail.outbox[0].from_email, 'Гильдия <noreply@example.com>')

        self.assertEqual(user.profile.player_class, 'mag')

        link = re.search(r'https?://\S+', mail.outbox[0].body).group(0)
        self.client.get(link)
        user.refresh_from_db()
        self.assertTrue(user.is_active)

    def test_mail_failure_does_not_leave_dead_account(self):
        User.objects.create_superuser('admin', password='pass')
        self.configure(email_verification=True, email_host='smtp.example.com')

        with mock.patch(
            'profiles.views.send_site_mail', side_effect=smtplib.SMTPException('connection refused')
        ):
            response = self.register()

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Не удалось отправить письмо')
        self.assertFalse(User.objects.filter(username='newbie').exists())
        self.assertTrue(
            Notification.objects.filter(user__username='admin', notification_type='error').exists()
        )

    def test_duplicate_email_rejected(self):
        User.objects.create_user('old', email='Newbie@Example.com', password='pass')

        response = self.register()

        self.assertContains(response, 'уже зарегистрирован')
        self.assertFalse(User.objects.filter(username='newbie').exists())


@override_settings(SECURE_SSL_REDIRECT=False)
class RegistrationCaptchaTests(TestCase):
    def setUp(self):
        site = SiteSettings.load()
        site.captcha_enabled = True
        site.captcha_site_key = 'site-key-123'
        site.captcha_private_key = 'private-key-456'
        site.save()

    def register(self, **extra):
        return self.client.post(reverse('register'), {**RegistrationTests.FORM, **extra})

    def test_widget_on_page(self):
        response = self.client.get(reverse('register'))

        self.assertContains(response, 'data-sitekey="site-key-123"')
        self.assertContains(response, 'captcha.ddos-guard.net/static/api.js')
        self.assertNotContains(response, 'private-key-456')

    def test_without_token_rejected(self):
        with mock.patch('core.captcha.urllib.request.urlopen') as urlopen:
            response = self.register()

        urlopen.assert_not_called()
        self.assertContains(response, 'Пройдите проверку')
        self.assertFalse(User.objects.filter(username='newbie').exists())

    def test_valid_token_accepted_and_private_key_sent(self):
        with mock.patch(
            'core.captcha.urllib.request.urlopen',
            return_value=captcha_response({'success': True, 'error-codes': []}),
        ) as urlopen:
            response = self.register(**{'ddg-captcha-token': 'token-from-widget'})

        self.assertRedirects(response, '/')
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, 'https://captcha.ddos-guard.net/siteverify')
        self.assertEqual(
            json.loads(request.data),
            {'response': 'token-from-widget', 'private_key': 'private-key-456'},
        )

    def test_expired_token_message(self):
        with mock.patch(
            'core.captcha.urllib.request.urlopen',
            return_value=captcha_response(
                {'success': False, 'error-codes': ['timeout-or-duplicate']}
            ),
        ):
            response = self.register(**{'ddg-captcha-token': 'old'})

        self.assertContains(response, 'Проверка устарела')
        self.assertFalse(User.objects.filter(username='newbie').exists())

    def test_service_down_blocks_registration(self):
        import urllib.error

        with mock.patch(
            'core.captcha.urllib.request.urlopen', side_effect=urllib.error.URLError('timed out')
        ):
            response = self.register(**{'ddg-captcha-token': 'token'})

        self.assertContains(response, 'временно недоступен')
        self.assertFalse(User.objects.filter(username='newbie').exists())

    def test_token_not_spent_on_invalid_form(self):
        with mock.patch('core.captcha.urllib.request.urlopen') as urlopen:
            self.register(password2='different', **{'ddg-captcha-token': 'token'})

        urlopen.assert_not_called()


@override_settings(SECURE_SSL_REDIRECT=False)
class UserAdminFormTests(TestCase):
    def test_no_important_dates_block(self):
        admin = User.objects.create_superuser('boss', 'boss@example.com', 'pass')
        self.client.force_login(admin)

        response = self.client.get(reverse('admin:auth_user_change', args=[admin.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="last_login_0"')
        self.assertNotContains(response, 'name="date_joined_0"')


@override_settings(SECURE_SSL_REDIRECT=False)
class ProfilePageTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('owner', password='pass')
        self.owner.profile.activity_points = 77
        self.owner.profile.save()
        self.owner.gear_sets.filter(kind='pa').update(hp=31000)
        self.guest = User.objects.create_user('guest', password='pass')

    def test_leader_badge_follows_profile_owner_assignment(self):
        from django.contrib.auth.models import Group
        from core.roles import GUILD_GROUP
        from events.models import EventType
        from events.services import save_party_roster

        self.owner.groups.add(Group.objects.get(name=GUILD_GROUP))
        party = EventType.objects.create(name='Рейд').roster.parties.first()
        save_party_roster(party, self.owner, [])
        url = reverse('profile_view', args=[self.owner.username])
        for viewer in (self.owner, self.guest):
            self.client.force_login(viewer)
            response = self.client.get(url)
            self.assertContains(response, 'Член гильдии')
            self.assertContains(response, 'Пати-лидер')
        save_party_roster(party, None, [])
        self.assertNotContains(self.client.get(url), 'Пати-лидер')

    def test_points_and_edit_only_for_owner(self):
        url = reverse('profile_view', args=['owner'])
        self.client.force_login(self.owner)
        own = self.client.get(url)
        self.client.force_login(self.guest)
        other = self.client.get(url)

        self.assertContains(own, '31000')
        self.assertContains(own, 'Очки активности')
        self.assertContains(own, 'class="pf-side"')
        self.assertContains(other, '31000')
        # «Редактировать профиль» в меню сверху есть всегда — проверяем кнопку в самом профиле.
        self.assertNotContains(other, 'class="pf-side"')

    def test_edit_saves_both_sets_and_main(self):
        from .models import GearSet

        self.client.force_login(self.owner)
        page = self.client.get(reverse('profile_edit'))
        self.assertContains(page, 'Физ. атака')
        self.assertNotContains(page, 'Физ. / маг. атака')
        self.assertContains(page, 'name="pa-hp"')
        self.assertContains(page, 'name="pz-hp"')

        data = {f'{kind}-{name}': 0 for kind in ('pa', 'pz') for name in GearSet.STAT_FIELDS}
        data.update(
            {
                'username': 'owner',
                'player_class': 'mag',
                'main_set': 'pz',
                'pa-hp': 42000,
                'pa-attack': 15000,
                'pz-hp': 55000,
                'pz-pz': 300,
            }
        )
        response = self.client.post(reverse('profile_edit'), data)

        self.assertRedirects(response, reverse('profile_view', args=['owner']))
        sets = {gear.kind: gear for gear in self.owner.gear_sets.all()}
        self.assertEqual(
            (sets['pa'].hp, sets['pa'].ma, sets['pz'].hp, sets['pz'].pz), (42000, 15000, 55000, 300)
        )
        self.owner.profile.refresh_from_db()
        self.assertEqual(self.owner.profile.main_set, 'pz')
        # Основной сет — первым.
        self.assertEqual([gear.kind for gear in self.owner.profile.gear_sets()], ['pz', 'pa'])

    def test_every_new_user_gets_two_sets(self):
        self.assertEqual(sorted(self.guest.gear_sets.values_list('kind', flat=True)), ['pa', 'pz'])

    def test_edit_preserves_points_updated_after_profile_was_loaded(self):
        from django.db.models.signals import post_save
        from .models import GearSet, Profile

        self.client.force_login(self.owner)
        data = {f'{kind}-{name}': 0 for kind in GearSet.KINDS for name in GearSet.STAT_FIELDS}
        data.update(username='owner', player_class='mag', main_set='pz')

        def update_points(sender, instance, **kwargs):
            # Форма профиля уже прочитана. За это время за ивент начислили 20, а за лот списали 5.
            Profile.objects.filter(user=instance).update(
                activity_points=92, earned_points=97, spent_points=5
            )

        post_save.connect(update_points, sender=User)
        try:
            response = self.client.post(reverse('profile_edit'), data)
        finally:
            post_save.disconnect(update_points, sender=User)

        self.assertRedirects(response, reverse('profile_view', args=['owner']))
        profile = Profile.objects.get(user=self.owner)
        self.assertEqual((profile.player_class, profile.main_set), ('mag', 'pz'))
        self.assertEqual(
            (profile.activity_points, profile.earned_points, profile.spent_points), (92, 97, 5)
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class PointsHistoryTests(TestCase):
    def setUp(self):
        from auction.models import PointsTransaction

        self.owner = User.objects.create_user('owner', password='pass')
        self.owner.profile.activity_points = 6
        self.owner.profile.save()
        PointsTransaction.objects.create(
            user=self.owner,
            amount=3,
            transaction_type='credit',
            description='Участие в ивенте: Садэман',
        )
        PointsTransaction.objects.create(
            user=self.owner,
            amount=2,
            transaction_type='debit',
            description='Отсутствие на ивенте: ТВ',
        )
        self.url = reverse('profile_view', args=['owner'])

    def test_owner_sees_balance_and_history(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.url)

        self.assertContains(response, 'Движение моих очков')
        self.assertContains(response, '+3')
        self.assertContains(response, 'Участие в ивенте: Садэман')
        self.assertEqual(response.context['points']['balance'], 6)

    def test_filter_by_type(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.url, {'points': 'debit'})

        self.assertEqual(
            [item.description for item in response.context['points_page']],
            ['Отсутствие на ивенте: ТВ'],
        )

    def test_other_players_see_points_too(self):
        self.client.force_login(User.objects.create_user('guest', password='pass'))
        response = self.client.get(self.url)

        self.assertContains(response, 'Движение очков')
        self.assertNotContains(response, 'Движение моих очков')
        self.assertContains(response, 'Садэман')
        self.assertEqual(response.context['points']['balance'], 6)

    def test_admin_correction_goes_to_history(self):
        import json
        from auction.models import PointsTransaction

        admin = User.objects.create_superuser('boss', 'boss@example.com', 'pass')
        self.client.force_login(admin)
        self.client.post(
            reverse('admin:update_activity_points'),
            json.dumps({'profile_id': self.owner.profile.id, 'field': 'current', 'value': 10}),
            content_type='application/json',
        )

        correction = PointsTransaction.objects.filter(user=self.owner).latest('id')
        self.assertEqual((correction.transaction_type, correction.amount), ('credit', 4))
        self.assertIn('boss', correction.description)
