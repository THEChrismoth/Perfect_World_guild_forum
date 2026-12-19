from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from core.roles import GUILD_GROUP
from .models import EventAttendance, EventNotification, EventType, PartyMember
from .services import save_party_roster


class RosterSetup:
    def setUp(self):
        self.kind = EventType.objects.create(name='Рейд', parties_count=2, party_size=3)
        self.first, self.second = self.kind.roster.parties.all()
        group = Group.objects.get_or_create(name=GUILD_GROUP)[0]
        self.users = [User.objects.create_user(f'player{i}') for i in range(4)]
        group.user_set.add(*self.users)
        self.a, self.b, self.member, self.other = self.users
        self.first = save_party_roster(self.first, self.a, [])
        self.second = save_party_roster(self.second, self.b, [])
        self.url = reverse('events:party_edit', args=[self.first.pk])


class LeaderTests(RosterSetup, TestCase):
    def test_party_icons_for_leader_and_member(self):
        save_party_roster(self.first, self.a, [self.member])
        for user, code in ((self.a, 'var'), (self.member, 'guard')):
            user.profile.player_class = code
            user.profile.save()
        self.client.force_login(self.other)
        page = self.client.get(self.kind.get_absolute_url())
        self.assertContains(page, 'class="ev-muted ev-member-class"', count=2)
        for user in (self.a, self.member):
            self.assertContains(page, f'src="{user.profile.get_icon_url()}"')
            self.assertContains(page, user.profile.get_player_class_display())

    def test_officer_move_and_stale_editors(self):
        from journals.models import ActionEntry

        save_party_roster(self.first, self.a, [self.member])
        move = reverse('events:party_move', args=[self.first.pk])
        data = {'player': self.member.pk, 'target': self.second.pk}
        self.client.force_login(self.a)
        previous = self.client.get(self.url).context['form'].initial['version']
        self.assertEqual(self.client.post(move, data).status_code, 403)
        officer = User.objects.create_superuser('chief')
        self.client.force_login(officer)
        admin_url = reverse('admin:events_party_change', args=[self.second.pk])
        version = self.client.get(admin_url).context['form'].initial['version']
        self.assertEqual(self.client.get(move).status_code, 405)
        self.assertRedirects(self.client.post(move, data), self.kind.get_absolute_url())
        self.assertEqual(PartyMember.objects.get(user=self.member).party, self.second)
        self.assertEqual(ActionEntry.objects.filter(actor=officer, action=ActionEntry.Action.ROSTER).count(), 2)
        stale = self.client.post(admin_url, {'leader': self.b.pk, 'version': version})
        self.assertContains(stale, 'Состав уже изменён')
        self.client.force_login(self.a)
        stale = self.client.post(self.url, {'members': [self.other.pk], 'version': previous})
        self.assertContains(stale, 'Состав уже изменён')
        self.assertContains(self.client.post(self.url, {'members': [self.other.pk]}), 'Обновите страницу')
        self.assertFalse(self.first.members.exists())
        self.assertEqual(self.second.members.get().user, self.member)

    def test_transfer_rollback_and_event_boundaries(self):
        from .services import move_party_member

        officer = User.objects.create_superuser('officer')
        save_party_roster(self.first, self.a, [self.member])
        save_party_roster(self.second, self.b, [self.other, officer])
        foreign = EventType.objects.create(name='Иной').roster.parties.first()
        for destination in (self.first, self.second, foreign):
            with self.assertRaises(ValidationError):
                move_party_member(self.first, destination.pk, self.member.pk, officer)
            self.assertEqual(self.first.members.get().user, self.member)
        with self.assertRaises(ValidationError):
            move_party_member(self.first, self.second.pk, self.a.pk, officer)

    def test_membership_tracks_all_assignments_and_recovers_on_update(self):
        from django.core.management import call_command
        from core.roles import PARTY_LEADER_GROUP

        group = Group.objects.get(name=PARTY_LEADER_GROUP)
        self.assertCountEqual(group.user_set.all(), [self.a, self.b])
        group.delete()
        call_command('migrate', verbosity=0, interactive=False)
        group = Group.objects.get(name=PARTY_LEADER_GROUP)
        self.assertCountEqual(group.user_set.all(), [self.a, self.b])
        kind = EventType.objects.create(name='Второй рейд')
        party = kind.roster.parties.first()
        save_party_roster(party, self.a, [])
        save_party_roster(self.first, self.other, [])
        self.assertCountEqual(group.user_set.all(), [self.a, self.b, self.other])
        save_party_roster(party, None, [])
        self.assertCountEqual(group.user_set.all(), [self.b, self.other])
        self.kind.is_active = False
        self.kind.save()
        self.assertFalse(group.user_set.exists())
        self.kind.is_active = True
        self.kind.save()
        self.second.delete()
        self.assertCountEqual(group.user_set.all(), [self.other])

    def test_only_own_party_and_fixed_leader(self):
        self.client.force_login(self.a)
        self.assertEqual(self.client.get(reverse('events:party_edit', args=[self.second.pk])).status_code, 403)
        form = self.client.get(self.url).context['form']
        self.assertCountEqual(form.fields['members'].queryset, [self.member, self.other])
        response = self.client.post(self.url, {'leader': self.b.pk, 'members': [self.member.pk],
                                               'version': form.initial['version']})
        self.assertEqual(response.status_code, 302)
        self.first.refresh_from_db()
        self.assertEqual(self.first.leader, self.a)
        self.assertEqual(self.first.members.get().user, self.member)
        from journals.models import ActionEntry
        self.assertTrue(ActionEntry.objects.filter(actor=self.a, action=ActionEntry.Action.ROSTER).exists())
        self.assertContains(self.client.post(self.url, {'members': [self.b.pk]}), 'уже занят')
        save_party_roster(self.first, self.other, [])
        self.assertEqual(self.client.post(self.url, {'members': [self.member.pk]}).status_code, 403)
        with self.assertRaises(PermissionDenied):
            save_party_roster(self.first, self.a, [], actor=self.a)

    def test_answers_scoped_by_date_role_and_invitation(self):
        url = self.kind.get_absolute_url()
        save_party_roster(self.first, self.a, [self.member])
        save_party_roster(self.second, self.b, [self.other])
        for days, status in enumerate(['yes', 'no']):
            date = EventNotification.objects.create(
                event_type=self.kind, event_date=timezone.localdate() + timedelta(days=days),
                sent_at=timezone.now(),
            )
            date.sent_to_users.add(self.a, self.member)
            EventAttendance.objects.create(notification=date, user=self.member, status=status)
            EventAttendance.objects.create(notification=date, user=self.b, status='maybe')
            EventAttendance.objects.create(notification=date, user=self.other, status='yes')
        self.client.force_login(self.member)
        self.assertNotContains(self.client.get(url), 'roster-answers')
        self.assertEqual(self.client.get(url, {'answers': 1}).status_code, 403)
        self.client.force_login(self.a)
        page = self.client.get(url)
        self.assertEqual(page.context['answers'], {self.member.pk: 'yes'})
        self.assertContains(page, 'data-counts', count=1)
        self.assertNotContains(page, f'data-answer="{self.b.pk}"')
        self.assertNotContains(page, f'data-answer="{self.other.pk}"')
        self.assertEqual(self.client.get(url, {'answers': 1}).json(), {str(self.member.pk): 'yes'})
        params = {'date': date.pk, 'answers': 1}
        self.assertEqual(self.client.get(url, params).json(), {str(self.member.pk): 'no'})
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(url, params).status_code, 404)
        self.client.force_login(User.objects.create_superuser('officer'))
        self.assertContains(self.client.get(url), 'data-counts', count=2)
        self.assertEqual(len(self.client.get(url, params).json()), 3)

    def test_editor_and_report_do_not_expose_another_party(self):
        date = EventNotification.objects.create(
            event_type=self.kind, event_date=timezone.localdate(), sent_at=timezone.now(),
        )
        date.sent_to_users.add(*self.users)
        for user in self.users:
            EventAttendance.objects.create(notification=date, user=user, status='yes')
        save_party_roster(self.first, self.a, [self.member])
        self.client.force_login(self.a)
        report = reverse('events:vote_results', args=[date.pk])
        page = self.client.get(report)
        self.assertEqual(page.context['stats']['yes_count'], 2)
        self.assertEqual(page.context['invited_count'], 2)
        self.assertCountEqual([r['user'] for r in page.context['presence_rows']], [self.a, self.member])
        self.assertEqual(set(self.client.get(self.url).context['answers']),
                         {self.a.pk, self.member.pk, self.other.pk})
        save_party_roster(self.second, self.b, [self.other])
        updated = self.client.get(self.url, {'answers': '1'}).json()
        self.assertEqual(set(updated), {str(self.a.pk), str(self.member.pk)})
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(report).context['invited_count'], 1)
        self.client.force_login(User.objects.create_superuser('admin'))
        self.assertEqual(self.client.get(report).context['invited_count'], 4)

    def test_separate_events(self):
        save_party_roster(self.first, self.a, [self.member], actor=self.a)
        kind = EventType.objects.create(name='Осада', party_size=3)
        save_party_roster(kind.roster.parties.first(), self.a, [self.member])
        self.assertEqual(PartyMember.objects.filter(user=self.member).count(), 2)


class ConcurrentLeaders(RosterSetup, TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_officer_and_leader_cannot_overwrite_each_other(self):
        from .services import roster_version

        version = roster_version(self.first, [])
        officer = User.objects.create_superuser('officer')
        barrier = Barrier(2)

        def submit(actor, player):
            try:
                barrier.wait(timeout=10)
                save_party_roster(self.first, self.a, [player], actor=actor, version=version)
                return True
            except ValidationError as error:
                self.assertIn('Состав уже изменён', str(error))
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, [officer, self.a], [self.member, self.other]))
        self.assertCountEqual(results, [True, False])
        self.assertEqual(self.first.members.count(), 1)

    @skipUnlessDBFeature('has_select_for_update')
    def test_only_first_saved_roster_gets_player(self):
        barrier = Barrier(2)

        def submit(party, user):
            try:
                barrier.wait(timeout=10)
                save_party_roster(party, user, [self.member], actor=user)
                return True
            except ValidationError:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, [self.first, self.second], [self.a, self.b]))
        self.assertCountEqual(results, [True, False])
        self.assertEqual(PartyMember.objects.filter(user=self.member).count(), 1)
