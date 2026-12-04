from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Notification
from .utils import send_notification


class NotificationHtmlTests(TestCase):
    def test_message_is_escaped(self):
        user = User.objects.create_user('alice')

        notification = send_notification(
            user,
            'Тест',
            'Причина: <script>alert(1)</script>\nвторая строка',
            link='/events/vote/1/',
        )

        self.assertNotIn('<script>', notification.message)
        self.assertIn('&lt;script&gt;', notification.message)
        self.assertIn('<br>вторая строка', notification.message)
        self.assertIn('href="/events/vote/1/"', notification.message)

    def test_vote_button_only_for_event_invitations(self):
        from django.contrib.auth.models import Group
        from django.utils import timezone

        from events.models import EventNotification, EventType
        from events.utils import send_event_notification

        user = User.objects.create_user('alice')
        # Уведомление со ссылкой, но не голосование (например, от бота TeamSpeak) — кнопка «Подробнее».
        other = send_notification(user, '⚠️ TeamSpeak', 'Клиент не найден', link='/profiles/alice/')
        self.assertIn('Подробнее →', other.message)
        self.assertNotIn('Проголосовать', other.message)

        # Приглашение на ивент — «Проголосовать».
        user.groups.add(Group.objects.create(name='Член гильдии'))
        event_type = EventType.objects.create(name='МТВ')
        invitation = EventNotification.objects.create(
            event_type=event_type,
            event_date=timezone.localdate(),
            subject='МТВ сегодня',
            message='Сбор в 20:00',
        )
        send_event_notification(invitation.id)
        self.assertIn(
            'Проголосовать', Notification.objects.get(user=user, title='МТВ сегодня').message
        )

    def test_migration_fixes_old_buttons(self):
        from importlib import import_module

        from django.apps import apps

        migration = import_module('notifications.migrations.0003_fix_button_labels')
        user = User.objects.create_user('alice')
        old_html = 'Текст<br><br><a href="{}" class="btn-vote-notify">🗳️ Проголосовать</a>'
        teamspeak = Notification.objects.create(
            user=user,
            title='TS',
            link='/profiles/alice/',
            message=old_html.format('/profiles/alice/'),
        )
        vote = Notification.objects.create(
            user=user,
            title='Ивент',
            link='/events/vote/1/',
            message=old_html.format('/events/vote/1/'),
        )

        migration.fix_button_labels(apps, None)

        teamspeak.refresh_from_db()
        vote.refresh_from_db()
        self.assertIn('Подробнее →', teamspeak.message)
        self.assertIn('Проголосовать', vote.message)

    def test_migration_anonymizes_vote_notices_without_resending(self):
        from importlib import import_module

        from django.apps import apps
        from django.db import connection

        user = User.objects.create_user('candidate')
        link = '/reception/detail/1/'
        notice = send_notification(
            user,
            '🗳️ Новый голос в вашей заявке',
            'Пользователь Игрок проголосовал ПРОТИВ по вашей заявке.',
            'application',
            link,
        )
        notice.mark_as_read()
        other = send_notification(user, 'Новая заявка', 'Пользователь подал заявку.', 'application')
        migration = import_module(
            'notifications.migrations.0005_anonymize_application_vote_notifications'
        )
        migration.anonymize_vote_notifications(apps, connection.schema_editor())

        notice.refresh_from_db()
        self.assertEqual(notice.message, 'По вашей заявке поступил новый голос.')
        self.assertEqual(notice.link, link)
        self.assertTrue(notice.is_read)
        other.refresh_from_db()
        self.assertEqual(other.message, 'Пользователь подал заявку.')
        self.assertEqual(user.notifications.count(), 2)


@override_settings(SECURE_SSL_REDIRECT=False)
class NotificationViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('alice', password='pass')
        self.notification = Notification.objects.create(
            user=self.user, title='Тест', message='Текст'
        )
        self.client.force_login(self.user)

    def test_external_next_is_ignored(self):
        url = reverse('notifications:mark_as_read', args=[self.notification.id])
        response = self.client.get(url, {'next': 'https://evil.example/'})

        self.assertRedirects(response, reverse('notifications:notification_list'))

    def test_internal_next_is_used(self):
        url = reverse('notifications:mark_as_read', args=[self.notification.id])
        response = self.client.get(url, {'next': '/auction/'}, follow=False)

        self.assertEqual(response.url, '/auction/')

    def test_delete_requires_post(self):
        url = reverse('notifications:delete_notification', args=[self.notification.id])

        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertTrue(Notification.objects.filter(pk=self.notification.pk).exists())

        self.client.post(url)
        self.assertFalse(Notification.objects.filter(pk=self.notification.pk).exists())

    def test_delete_all_only_removes_own_read_and_unread_notifications(self):
        other = User.objects.create_user('other-notification-user')
        foreign = Notification.objects.create(user=other, title='Чужое', message='Текст')
        Notification.objects.create(
            user=self.user, title='Прочитанное', message='Текст', is_read=True
        )
        url = reverse('notifications:delete_all')
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertContains(
            self.client.get(reverse('notifications:notification_list')), 'Удалить все'
        )
        self.assertRedirects(self.client.post(url), reverse('notifications:notification_list'))
        self.assertFalse(Notification.objects.filter(user=self.user).exists())
        self.assertTrue(Notification.objects.filter(pk=foreign.pk).exists())
        self.assertRedirects(self.client.post(url), reverse('notifications:notification_list'))

    def test_delete_all_requires_login_and_csrf(self):
        from django.test import Client

        url = reverse('notifications:delete_all')
        secure_client = Client(enforce_csrf_checks=True)
        secure_client.force_login(self.user)
        self.assertEqual(secure_client.post(url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertTrue(Notification.objects.filter(pk=self.notification.pk).exists())

    def test_delete_all_returns_to_current_page_and_rejects_external_next(self):
        url = reverse('notifications:delete_all')
        self.assertRedirects(
            self.client.post(url, {'next': '/?tab=test'}),
            '/?tab=test',
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            self.client.post(url, {'next': 'https://evil.example/'}),
            reverse('notifications:notification_list'),
            fetch_redirect_response=False,
        )

    def test_dropdown_mark_all_only_updates_own_notifications(self):
        other = User.objects.create_user('other-read-user')
        foreign = Notification.objects.create(user=other, title='Чужое', message='Текст')
        url = reverse('notifications:mark_all_as_read_dropdown')
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertRedirects(
            self.client.post(url, HTTP_REFERER='http://testserver/auction/'),
            'http://testserver/auction/',
            fetch_redirect_response=False,
        )
        self.notification.refresh_from_db()
        foreign.refresh_from_db()
        self.assertTrue(self.notification.is_read)
        self.assertFalse(foreign.is_read)

    def test_delete_uses_site_dialog_instead_of_browser_confirm(self):
        response = self.client.get(reverse('notifications:notification_list'))
        self.assertContains(response, 'id="notification-delete-dialog"')
        self.assertContains(response, 'data-notification-delete="one"')
        self.assertContains(response, 'data-notification-delete="all"')
        self.assertNotContains(response, 'onsubmit="return confirm(')


@override_settings(SECURE_SSL_REDIRECT=False)
class NotificationCardTests(TestCase):
    def test_details_link_is_a_button_outside_message(self):
        from .presentation import prepare_notifications

        user = User.objects.create_user('details-user')
        notification = send_notification(user, 'Title', 'First line\nSecond line', link='/auction/')
        prepared = prepare_notifications([notification], user)
        self.assertEqual(prepared[0].card_message, 'First line\nSecond line')
        self.client.force_login(user)
        response = self.client.get(reverse('notifications:notification_list'))
        self.assertContains(response, 'class="ui-btn ui-btn-secondary ui-btn-sm"')
        self.assertContains(response, 'aria-label="Удалить уведомление"')
        self.assertNotContains(response, 'Second lineПодробнее')

    def test_event_card_shows_schedule_and_saved_response(self):
        from datetime import time, timedelta
        from django.utils import timezone
        from events.models import EventType, EventNotification, EventAttendance

        user = User.objects.create_user('card-user')
        event_type = EventType.objects.create(name='MTB')
        event = EventNotification.objects.create(
            event_type=event_type,
            event_date=timezone.localdate() + timedelta(days=1),
            sent_at=timezone.now(),
            start_time=time(20),
            subject='Event',
            message='Details',
        )
        EventAttendance.objects.create(
            notification=event, user=user, status='maybe', comment='Saved comment'
        )
        send_notification(
            user, 'Event', 'Details', link=reverse('events:vote_view', args=[event.pk])
        )
        self.client.force_login(user)
        response = self.client.get(reverse('notifications:notification_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '20:00')
        self.assertContains(response, 'notice-tag')
        self.assertContains(response, 'name="comment" value="Saved comment"')
        self.assertContains(
            response,
            'name="status" value="maybe" class="ui-btn ui-btn-secondary ui-btn-sm notice-answer is-selected"',
        )
        self.assertContains(response, 'name="status"', count=6)
