from django.apps import apps
from django.contrib import admin
from django.contrib.auth.models import Group, User
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from core.roles import MODERATOR_GROUP
from forum.models import Category
from .actions import SNAPSHOT_FIELDS
from .models import ActionEntry


@override_settings(SECURE_SSL_REDIRECT=False, DEMO_MODE=False)
class AdminActionJournalTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_superuser('journal-owner')
        self.moderator = User.objects.create_user('journal-moderator')
        self.moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
        self.client.force_login(self.admin_user)

    def test_create_change_and_bulk_delete(self):
        secret_text = 'Текст, который не должен дублироваться в журнале'
        data = {'title': secret_text, 'slug': 'journal-category', 'order': 2}
        self.assertEqual(
            self.client.post(reverse('admin:forum_category_add'), data).status_code, 302
        )
        category = Category.objects.get(slug=data['slug'])
        change_url = reverse('admin:forum_category_change', args=[category.pk])
        self.assertEqual(self.client.post(change_url, {**data, 'order': 8}).status_code, 302)
        change = ActionEntry.objects.get(action=ActionEntry.Action.CHANGE)
        self.assertEqual(change.changes, {'Порядок сортировки': [2, 8]})
        self.assertEqual(change.actor, self.admin_user)
        self.assertEqual(change.role, ActionEntry.Role.ADMIN)
        self.client.get(reverse('admin:forum_category_changelist'))
        detail = self.client.get(reverse('admin:journals_actionentry_change', args=[change.pk]))
        self.assertContains(detail, '2 → 8')
        self.assertNotContains(detail, secret_text)
        self.assertEqual(
            self.client.post(
                reverse('admin:forum_category_changelist'),
                {'action': 'delete_selected', '_selected_action': [category.pk], 'post': 'yes'},
            ).status_code,
            302,
        )
        self.assertFalse(Category.objects.filter(pk=category.pk).exists())
        self.assertEqual(ActionEntry.objects.get(action='delete').object_id, str(category.pk))
        self.assertEqual(ActionEntry.objects.filter(action='add').count(), 1)

    def test_moderator_role_is_recorded_but_journal_is_private(self):
        self.client.force_login(self.moderator)
        response = self.client.post(
            reverse('admin:auction_auctionlot_add'),
            {
                'name': 'Лот модератора',
                'initial_price': 10,
                'min_step': 1,
                'start_date': '2026-11-25T16:00',
                'end_date': '2099-11-25T17:00',
            },
        )
        self.assertEqual(response.status_code, 302)
        entry = ActionEntry.objects.get(action='add')
        self.assertEqual(entry.role, ActionEntry.Role.MODERATOR)
        self.assertEqual(
            self.client.get(reverse('admin:journals_actionentry_changelist')).status_code, 403
        )
        self.assertEqual(
            self.client.get(
                reverse('admin:journals_actionentry_change', args=[entry.pk])
            ).status_code,
            403,
        )
        self.moderator.delete()
        entry.refresh_from_db()
        self.assertIsNone(entry.actor)
        self.assertTrue(entry.actor_id_at_action)

    def test_snapshot_fields_match_models(self):
        for label, names in SNAPSHOT_FIELDS.items():
            model = apps.get_model(label)
            for name in names:
                self.assertIsNotNone(model._meta.get_field(name))

    def test_removing_actor_preserves_the_deletion_record(self):
        actor_id = self.admin_user.pk
        request = RequestFactory().post('/admin/auth/user/delete/')
        request.user = self.admin_user
        admin.site.get_model_admin(User).delete_model(request, self.admin_user)
        entry = ActionEntry.objects.get(action=ActionEntry.Action.DELETE)
        self.assertIsNone(entry.actor)
        self.assertEqual(entry.actor_id_at_action, actor_id)
        self.assertEqual(entry.object_id, str(actor_id))
