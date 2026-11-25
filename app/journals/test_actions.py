from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings
from django.urls import reverse

from auction.models import AuctionLot
from core.models import SiteSettings
from core.roles import GUILD_GROUP, MODERATOR_GROUP
from reception.models import Application
from skirmishes.services import confirm_results, correct_attendance, finish_skirmish, start_skirmish

from .models import ActionEntry


@override_settings(SECURE_SSL_REDIRECT=False, DEMO_MODE=False)
class ManagementActionsTests(TestCase):
    def setUp(self):
        self.moderator = User.objects.create_user('journal-manager')
        guild, _ = Group.objects.get_or_create(name=GUILD_GROUP)
        self.moderator.groups.add(guild, Group.objects.get(name=MODERATOR_GROUP))
        self.player = User.objects.create_user('journal-player')
        self.player.groups.add(guild)
        self.client.force_login(self.moderator)

    def test_rejection_saves_status_without_private_reason(self):
        application = Application.objects.create(user=self.player)
        endpoint = reverse('admin:reception_application_decision', args=[application.pk])
        reason = 'Приватное объяснение решения'
        self.assertEqual(
            self.client.post(endpoint, {'decision': 'reject', 'reason': reason}).status_code, 302
        )
        self.client.post(endpoint, {'decision': 'reject', 'reason': reason})
        event = ActionEntry.objects.get(action=ActionEntry.Action.APPLICATION_REJECT)
        self.assertEqual(event.role, ActionEntry.Role.MODERATOR)
        self.assertTrue(event.changes)
        self.assertNotIn(reason, str(event.changes))

    def test_auction_closes_once_and_scheduler_is_not_an_actor(self):
        lot = AuctionLot.objects.create(name='Лот для ручного завершения', initial_price=50)
        self.assertTrue(lot.process_auction_end(ended_by_user=self.moderator)[0])
        self.assertFalse(lot.process_auction_end(ended_by_user=self.moderator)[0])
        automatic = AuctionLot.objects.create(name='Лот планировщика', initial_price=50)
        self.assertTrue(automatic.process_auction_end()[0])
        entry = ActionEntry.objects.get(action=ActionEntry.Action.AUCTION_FINISH)
        self.assertEqual(entry.object_id, str(lot.pk))

    def test_skirmish_actions_are_recorded_only_when_state_changes(self):
        SiteSettings.load()
        SiteSettings.objects.update(skirmish_ts_channel='Гильдия / Замесы')
        skirmish, _ = start_skirmish(self.moderator)
        start_skirmish(self.moderator)
        finish_skirmish(skirmish.pk, self.moderator)
        finish_skirmish(skirmish.pk, self.moderator)
        correct_attendance(skirmish.pk, self.moderator, self.player, True, 'Причина')
        correct_attendance(skirmish.pk, self.moderator, self.player, True, 'Причина')
        confirm_results(skirmish.pk, self.moderator)
        confirm_results(skirmish.pk, self.moderator)
        self.assertCountEqual(
            ActionEntry.objects.values_list('action', flat=True),
            ['skirmish_start', 'skirmish_finish', 'attendance', 'skirmish_confirm'],
        )

    def test_points_and_audit_roll_back_together(self):
        from unittest.mock import patch

        profile = self.player.profile
        url = reverse('admin:update_activity_points')
        data = {'profile_id': profile.pk, 'field': 'current', 'value': 42}
        with patch('profiles.admin_views.record_action', side_effect=RuntimeError('Сбой журнала')):
            self.assertFalse(
                self.client.post(url, data, content_type='application/json').json()['success']
            )
        profile.refresh_from_db()
        self.assertEqual(profile.activity_points, 0)
        self.assertTrue(
            self.client.post(url, data, content_type='application/json').json()['success']
        )
        entry = ActionEntry.objects.get(action=ActionEntry.Action.POINTS)
        self.assertIn([0, 42], entry.changes.values())
