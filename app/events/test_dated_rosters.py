from concurrent.futures import ThreadPoolExecutor
from datetime import time, timedelta
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connections, transaction
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone

from core.roles import PARTY_LEADER_GROUP
from .dated_rosters import (
    add_dated_member,
    get_dated_roster,
    move_dated_member,
    remove_dated_member,
    set_dated_leader,
)
from .models import DatedRoster, EventNotification
from .services import save_party_roster
from .test_leaders import RosterSetup
from .utils import send_event_notification


class DatedSetup(RosterSetup):
    def invite(self, days):
        date = EventNotification.objects.create(
            event_type=self.kind,
            event_date=timezone.localdate() + timedelta(days=days),
            start_time=time(20),
        )
        date.recipient_groups.add(self.group)
        self.assertEqual(send_event_notification(date.pk), 3)
        return date

    def setUp(self):
        super().setUp()
        save_party_roster(self.first, self.a, [self.member])
        self.group = Group.objects.create(name='Участники сбора')
        self.group.user_set.add(self.a, self.member, self.other)
        self.other.user_permissions.add(Permission.objects.get(codename='change_party'))
        self.date = self.invite(1)
        self.roster = get_dated_roster(self.date.pk, actor=self.other)
        self.left, self.right = self.roster.parties.all()
        self.args = self.date.pk, self.left.pk
        self.officer = dict(actor=self.other, version=1)


class DatedRosterTests(DatedSetup, TestCase):
    def test_send_filters_and_preserves_both_copies(self):
        self.assertEqual(self.left.number, self.first.number)
        self.assertEqual(self.right.members.count(), 0)
        save_party_roster(self.first, None, [])
        self.kind.party_size = 6
        self.kind.save()
        roster = get_dated_roster(self.date.pk, actor=self.a)
        left, right = roster.parties.all()
        self.assertEqual(left.capacity, 3)
        self.assertEqual([m.user for m in left.members.all()], [self.a, self.member])
        self.assertTrue(left.members.all()[0].is_leader)
        move_dated_member(*self.args, right.pk, self.member.pk, **self.officer)
        self.assertEqual(send_event_notification(self.date.pk), 0)
        self.assertEqual(right.members.get().user, self.member)
        self.assertFalse(self.first.members.exists())
        self.assertEqual(self.date.roster_entries.get(user=self.member).party_number, left.number)

    def test_leader_rights_are_local_and_rechecked(self):
        another = self.invite(2)
        version = set_dated_leader(*self.args, self.member.pk, **self.officer)
        self.assertFalse(self.member.groups.filter(name=PARTY_LEADER_GROUP).exists())
        self.first.refresh_from_db()
        self.assertEqual(self.first.leader, self.a)
        self.assertTrue(self.date.roster_entries.get(user=self.a).is_leader)
        with self.assertRaises(PermissionDenied):
            add_dated_member(*self.args, self.other.pk, actor=self.a, version=version)
        with self.assertRaises(PermissionDenied):
            add_dated_member(
                another.pk, another.dated_roster.parties.first().pk, self.other.pk,
                actor=self.member, version=1,
            )
        with self.assertRaises(ValidationError):
            move_dated_member(
                *self.args, another.dated_roster.parties.first().pk, self.a.pk,
                actor=self.other, version=version,
            )
        leader = dict(actor=self.member, version=version)
        with self.assertRaises(PermissionDenied):
            remove_dated_member(*self.args, self.member.pk, **leader)
        with self.assertRaises(PermissionDenied):
            set_dated_leader(*self.args, self.a.pk, **leader)
        with self.assertRaises(PermissionDenied):
            move_dated_member(*self.args, self.right.pk, self.a.pk, **leader)
        with self.assertRaises(PermissionDenied):
            add_dated_member(self.date.pk, self.right.pk, self.other.pk, **leader)
        version = add_dated_member(*self.args, self.other.pk, **leader)
        remove_dated_member(*self.args, self.other.pk, actor=self.member, version=version)
        self.assertEqual(self.roster.members.count(), 2)

    def test_replay_and_duplicate_player(self):
        version = remove_dated_member(*self.args, self.member.pk, **self.officer)
        version = add_dated_member(*self.args, self.member.pk, actor=self.other, version=version)
        with self.assertRaisesMessage(ValidationError, 'Состав изменился'):
            remove_dated_member(*self.args, self.member.pk, **self.officer)
        with self.assertRaises(ValidationError):
            add_dated_member(
                self.date.pk, self.right.pk, self.member.pk, actor=self.other, version=version
            )
        self.assertEqual(self.roster.members.get(user=self.member).party, self.left)

    def test_database_constraints(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.roster.members.create(party=self.right, user=self.a)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.roster.members.filter(user=self.member).update(is_leader=True)

    def test_capacity_includes_leader_and_failed_transfer_keeps_source(self):
        self.kind.party_size = 2
        self.kind.save()
        date = self.invite(2)
        left, right = date.dated_roster.parties.all()
        with self.assertRaises(ValidationError):
            add_dated_member(date.pk, left.pk, self.other.pk, **self.officer)
        version = add_dated_member(date.pk, right.pk, self.other.pk, **self.officer)
        with self.assertRaises(ValidationError):
            move_dated_member(
                date.pk, right.pk, left.pk, self.other.pk, actor=self.other, version=version
            )
        self.assertEqual(right.members.get().user, self.other)

    def test_uninvited_and_revoked_permissions(self):
        with self.assertRaises(PermissionDenied):
            get_dated_roster(self.date.pk, actor=self.b)
        with self.assertRaises(ValidationError):
            add_dated_member(*self.args, self.b.pk, **self.officer)
        self.assertTrue(self.other.has_perm('events.change_party'))
        self.other.user_permissions.clear()
        with self.assertRaises(PermissionDenied):
            remove_dated_member(*self.args, self.member.pk, **self.officer)

    def test_history_and_points_close_edits(self):
        move_dated_member(*self.args, self.right.pk, self.a.pk, **self.officer)
        EventNotification.objects.filter(pk=self.date.pk).update(
            event_date=timezone.localdate() - timedelta(days=1)
        )
        with self.assertRaises(ValidationError):
            remove_dated_member(self.date.pk, self.right.pk, self.a.pk, actor=self.other, version=2)
        history = get_dated_roster(self.date.pk, actor=self.other)
        self.assertEqual(history.members.get(user=self.a).party, self.right)
        self.assertFalse(history.members.get(user=self.a).is_leader)
        future = self.invite(3)
        EventNotification.objects.filter(pk=future.pk).update(points_processed_at=timezone.now())
        with self.assertRaises(ValidationError):
            add_dated_member(
                future.pk, future.dated_roster.parties.first().pk, self.other.pk, **self.officer
            )

    def test_legacy_invitation_without_roster(self):
        legacy = EventNotification.objects.create(
            event_type=self.kind, event_date=timezone.localdate(), sent_at=timezone.now()
        )
        legacy.sent_to_users.add(self.other)
        self.assertEqual(send_event_notification(legacy.pk), 0)
        self.assertIsNone(get_dated_roster(legacy.pk, actor=self.other))
        with self.assertRaises(ValidationError):
            add_dated_member(legacy.pk, self.left.pk, self.other.pk, **self.officer)
        self.assertFalse(DatedRoster.objects.filter(notification=legacy).exists())

    def test_journal_error_rolls_back_transfer_and_version(self):
        with patch('events.dated_rosters.record_action', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                move_dated_member(*self.args, self.right.pk, self.a.pk, **self.officer)
        self.roster.refresh_from_db()
        self.assertEqual(self.roster.version, 1)
        self.assertEqual(self.roster.members.get(is_leader=True).party, self.left)


class ConcurrentDatedRosterTests(DatedSetup, TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_only_one_editor_can_commit_same_version(self):
        barrier = Barrier(2)

        def submit(party):
            try:
                barrier.wait(timeout=10)
                add_dated_member(self.date.pk, party.pk, self.other.pk, **self.officer)
                return 'saved'
            except ValidationError as error:
                return error.code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, [self.left, self.right]))
        self.assertCountEqual(results, ['saved', 'stale_roster'])
        self.assertEqual(self.roster.members.filter(user=self.other).count(), 1)
