from datetime import date, timedelta

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone


class AttendanceSourceMigrationTests(TransactionTestCase):
    def test_existing_minutes_identify_report_without_reopening_closed_events(self):
        before = [('events', '0010_final_attendance_threshold'), ('teamspeak', '0001_initial')]
        after = [('events', '0011_attendance_source')]
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        try:
            old = executor.loader.project_state(before).apps
            kind = old.get_model('events', 'EventType').objects.create(name='Сбор', slug='gather')
            dates = old.get_model('events', 'EventNotification').objects
            today = timezone.localdate()
            marked = dates.create(event_type=kind, event_date=today)
            silent = dates.create(event_type=kind, event_date=today - timedelta(days=1))
            now = timezone.now()
            closed = dates.create(
                event_type=kind, event_date=today - timedelta(days=2), points_processed_at=now
            )
            player = old.get_model('auth', 'User').objects.create(username='member')
            old.get_model('teamspeak', 'EventPresence').objects.create(
                notification=marked, user=player, minutes=2
            )
            executor = MigrationExecutor(connection)
            executor.migrate(after)
            dates = (
                executor.loader.project_state(after)
                .apps.get_model('events', 'EventNotification')
                .objects
            )
            self.assertEqual(dates.get(pk=marked.pk).attendance_source, 'ts')
            self.assertEqual(dates.get(pk=silent.pk).attendance_source, '')
            self.assertEqual(dates.get(pk=closed.pk).points_processed_at, now)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())


class FinalAttendanceThresholdMigrationTests(TransactionTestCase):
    def test_only_closed_dates_inherit_their_event_type_threshold(self):
        before = [('events', '0009_event_admin_labels')]
        after = [('events', '0010_final_attendance_threshold')]
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        try:
            old = executor.loader.project_state(before).apps
            types = old.get_model('events', 'EventType')
            dates = old.get_model('events', 'EventNotification')
            zero = types.objects.create(name='Без минимума', slug='zero', min_presence_minutes=0)
            timed = types.objects.create(name='Сбор', slug='timed', min_presence_minutes=15)
            now = timezone.now()
            day = timezone.localdate()
            closed = dates.objects.create(event_type=timed, event_date=day, points_processed_at=now)
            open_date = dates.objects.create(event_type=timed, event_date=day + timedelta(days=1))
            no_minimum = dates.objects.create(
                event_type=zero, event_date=day, points_processed_at=now
            )

            executor = MigrationExecutor(connection)
            executor.migrate(after)
            migrated = executor.loader.project_state(after).apps.get_model(
                'events', 'EventNotification'
            )
            thresholds = dict(migrated.objects.values_list('pk', 'final_min_minutes'))
            self.assertEqual(thresholds[closed.pk], 15)
            self.assertEqual(thresholds[no_minimum.pk], 0)
            self.assertIsNone(thresholds[open_date.pk])
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())


class PermanentRosterMigrationTests(TransactionTestCase):
    def test_legacy_rosters_and_invitations_are_preserved(self):
        before = [('events', '0006_fill_empty_slugs')]
        after = [('events', '0008_dated_invitations')]
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        try:
            old = executor.loader.project_state(before).apps
            Type = old.get_model('events', 'EventType')
            Event = old.get_model('events', 'Event')
            Party = old.get_model('events', 'Party')
            Member = old.get_model('events', 'PartyMember')
            Invitation = old.get_model('events', 'EventNotification')
            User = old.get_model('auth', 'User')
            user = User.objects.create(username='migration-player')
            kind = Type.objects.create(name='Legacy', slug='legacy')
            missing = Type.objects.create(name='Missing', slug='missing', parties_count=2)
            first = Event.objects.create(event_type=kind, notes='First')
            second = Event.objects.create(event_type=kind, notes='Second')
            Party.objects.create(event=first, number=1, leader=user)
            party = Party.objects.create(event=second, number=1)
            Member.objects.create(party=party, user=user)
            draft = Invitation.objects.create(
                event_type=kind, event_date=date(2030, 1, 1), subject='Draft', message=''
            )
            sent = Invitation.objects.create(
                event_type=kind, event_date=date(2030, 1, 2), subject='Sent', message=''
            )
            sent.sent_to_users.add(user)
            Invitation.objects.filter(pk=sent.pk).update(sent_at=timezone.now())
            executor = MigrationExecutor(connection)
            executor.migrate(after)
            new = executor.loader.project_state(after).apps
            NewEvent = new.get_model('events', 'Event')
            NewParty = new.get_model('events', 'Party')
            NewMember = new.get_model('events', 'PartyMember')
            NewInvitation = new.get_model('events', 'EventNotification')
            roster = NewEvent.objects.get(event_type_id=kind.pk)
            self.assertIn('First', roster.notes)
            self.assertIn('Second', roster.notes)
            self.assertEqual(
                list(
                    NewParty.objects.filter(event=roster)
                    .order_by('number')
                    .values_list('number', flat=True)
                ),
                [1, 2],
            )
            self.assertTrue(NewParty.objects.filter(event=roster, leader_id=user.pk).exists())
            self.assertTrue(NewMember.objects.filter(party__event=roster, user_id=user.pk).exists())
            self.assertEqual(NewParty.objects.filter(event__event_type_id=missing.pk).count(), 2)
            self.assertIsNone(NewInvitation.objects.get(pk=draft.pk).sent_at)
            self.assertIsNotNone(NewInvitation.objects.get(pk=sent.pk).sent_at)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
