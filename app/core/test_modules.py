from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings
from django.urls import reverse

from forum.models import Category, SubCategory, Topic
from notifications.models import Notification
from notifications.utils import send_notification, send_notification_to_all
from .models import ModuleSettings
from .roles import GUILD_GROUP


@override_settings(SECURE_SSL_REDIRECT=False)
class ModuleTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('owner')
        self.admin.groups.add(Group.objects.get_or_create(name=GUILD_GROUP)[0])
        self.client.force_login(self.admin)
        self.change = reverse('admin:core_modulesettings_change', args=[1])

    def test_switch_and_restore(self):
        category = Category.objects.create(title='Guild', slug='guild')
        section = SubCategory.objects.create(category=category, title='News', slug='news')
        topic = Topic.objects.create(title='Объявление', author=self.admin, subcategory=section)
        self.assertContains(self.client.get('/'), 'Арена Авроры')
        self.assertRedirects(self.client.get(reverse('admin:core_modulesettings_changelist')), self.change)
        self.assertEqual(self.client.post(self.change, {'_save': '1'}).status_code, 302)
        home = self.client.get('/')
        for label in ['Арена Авроры', 'Замесы', 'Форум', 'Разделы форума']:
            self.assertNotContains(home, label)
        for url in ['/forum/', '/arena/', '/skirmishes/', '/admin/forum/', '/admin/skirmishes/',
                    reverse('topic_detail', args=[topic.slug]), reverse('admin:forum_topic_changelist')]:
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.assertNotContains(self.client.get('/admin/'), 'Разделы форума')
        self.assertEqual(self.client.post(reverse('arena_preference'), {'looking_for_arena': 'on'}).status_code, 404)
        self.assertEqual(self.client.post('/skirmishes/start/').status_code, 404)
        self.assertEqual(self.client.post(self.change, {'forum': 'on', '_save': '1'}).status_code, 302)
        self.assertContains(self.client.get(reverse('topic_detail', args=[topic.slug])), 'Объявление')
        self.assertEqual(self.client.get('/arena/').status_code, 404)

    def test_staff_cannot_change_modules(self):
        ModuleSettings.objects.create(pk=1)
        self.admin.is_superuser = False
        self.admin.save()
        self.assertEqual(self.client.post(self.change, {}).status_code, 403)
        self.assertTrue(ModuleSettings.load().forum)

    @patch('notifications.utils.enqueue_push_for_users')
    def test_notifications(self, push):
        ModuleSettings.objects.create(pk=1, forum=False, skirmishes=False, arena=False)
        self.assertIsNone(send_notification(self.admin, 'Тема', 'Ответ', 'forum'))
        self.assertEqual(send_notification_to_all('Сбор', 'Код', link='/skirmishes/2/'), 0)
        self.assertIsNone(send_notification(self.admin, 'Поиск', 'Команда', link='/arena/?page=2'))
        push.assert_not_called()
        self.assertFalse(Notification.objects.exists())
        self.assertIsNotNone(send_notification(self.admin, 'Сайт', 'Обновление'))
        push.assert_called_once()

    def test_candidate_and_event_admin(self):
        ModuleSettings.objects.create(pk=1, forum=False)
        self.assertNotContains(self.client.get(reverse('admin:events_eventtype_add')), 'forum_subcategory')
        self.client.force_login(User.objects.create_user('candidate'))
        self.assertNotContains(self.client.get('/'), 'Последние обсуждения')

    def test_disabled_forum_hides_existing_images_from_guests(self):
        self.client.logout()
        url = '/media/forum/posts/image.png'
        with TemporaryDirectory() as root, self.settings(MEDIA_ROOT=root):
            file = Path(root, 'forum/posts/image.png')
            file.parent.mkdir(parents=True)
            file.write_bytes(b'image')
            modules = ModuleSettings.objects.create(pk=1, forum=False)
            self.assertEqual(self.client.get(url).status_code, 404)
            modules.forum = True
            modules.save()
            self.assertEqual(b''.join(self.client.get(url).streaming_content), b'image')

    def test_new_modules_and_actions(self):
        self.client.get(reverse('admin:core_modulesettings_changelist'))
        self.assertContains(self.client.get(self.change), 'class="gm-card"', count=6)
        self.client.post(self.change, {'skirmishes': 'on', 'forum': 'on', 'arena': 'on'})
        home = self.client.get('/')
        for label in ['Кос-лист', 'Предстоящие ивенты', 'Аукцион', 'Создать лот', 'Пригласить на ивент']:
            self.assertNotContains(home, label)
        self.assertContains(home, 'Замесы')
        for path in ['/auction/', '/koslist/', '/events/', '/admin/events/', '/admin/koslist/',
                     '/admin/auction/', '/auction/my-bids/', '/events/my-votes/']:
            self.assertEqual(self.client.get(path).status_code, 404, path)
        self.assertEqual(self.client.post('/events/vote/1/send/').status_code, 404)
        self.assertIsNone(send_notification(self.admin, 'Ставка', 'Торги', 'auction'))
        self.assertIsNone(send_notification(self.admin, 'Сбор', 'Приглашение', link='/events/vote/4/'))
        self.client.post(self.change, {'events': 'on', 'koslist': 'on', 'auction': 'on'})
        self.assertContains(self.client.get('/'), 'Кос-лист')
        self.assertEqual(self.client.get('/auction/').status_code, 200)
        self.assertEqual(self.client.get('/events/').status_code, 200)

    @override_settings(TSBOT_API_TOKEN='example')
    def test_disabled_events_do_not_process_attendance(self):
        ModuleSettings.objects.create(pk=1, events=False)
        headers = {'HTTP_AUTHORIZATION': 'Bearer example'}
        with patch('teamspeak.api.attendance.finalize_due') as finalize, patch(
            'teamspeak.api.attendance.record_presence'
        ) as record:
            self.assertEqual(self.client.get(reverse('tsbot_api:state'), **headers).status_code, 200)
            response = self.client.post(reverse('tsbot_api:presence'), {'clients': []},
                                        content_type='application/json', **headers)
            self.assertEqual(response.status_code, 200)
            finalize.assert_not_called()
            record.assert_not_called()
