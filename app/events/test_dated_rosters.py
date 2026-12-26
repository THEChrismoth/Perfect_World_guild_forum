from concurrent.futures import ThreadPoolExecutor
from datetime import time, timedelta
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connections, transaction
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from core.roles import PARTY_LEADER_GROUP
from .dated_rosters import (
    add_dated_member,
    get_dated_roster,
    move_dated_member,
    remove_dated_member,
    replace_dated_member,
    set_dated_reserve,
    set_dated_leader,
)
from .models import DatedRoster, EventNotification
from .services import save_party_roster, save_response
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


class DatedEditorTests(DatedSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.results = reverse('events:vote_results', args=[self.date.pk])
        self.change = reverse('events:dated_change', args=[self.date.pk])
        self.client.force_login(self.other)

    def post(self, action, player, version=1, **params):
        data = dict(action=action, player=player.pk, party=self.left.pk, version=version)
        return self.client.post(self.change, {**data, **params})

    def test_officer_edits_and_conflict(self):
        self.a.profile.player_class = 'var'
        self.a.profile.save()
        for player, status in ((self.a, 'yes'), (self.member, 'maybe')):
            self.date.attendances.create(user=player, status=status)
        page = self.client.get(self.results)
        for text in ('Состав на ивент', 'Постоянные отряды', 'Без отряда', 'Не ответил',
                     'data-status="yes"', 'data-status="maybe"', self.a.profile.get_icon_url()):
            self.assertContains(page, text)
        self.assertContains(page, 'aria-label="Действия · player0"')
        self.assertContains(page, 'aria-label="Добавить в отряд · player3"')
        self.assertContains(page, 'Подтвердить перевод', count=2)
        self.assertContains(page, 'aria-label="Занято мест"', count=2)
        self.assertEqual(self.client.get(self.change).status_code, 405)
        self.assertEqual(self.post('leader', self.member).status_code, 302)
        self.assertTrue(self.left.members.get(user=self.member).is_leader)
        stale = self.post('remove', self.a)
        self.assertContains(self.client.get(stale.url), 'Ваша правка не сохранена')
        self.assertEqual(self.left.members.count(), 2)
        self.post('move', self.member, 2, target=self.right.pk)
        self.assertFalse(self.right.members.get(user=self.member).is_leader)
        self.post('add', self.other, 3)
        self.assertTrue(self.left.members.filter(user=self.other).exists())
        self.post('remove', self.other, 4)
        self.assertFalse(self.left.members.filter(user=self.other).exists())
        self.client.force_login(self.member)
        self.assertContains(self.client.get('/'), f'{self.results}#dated-party-{self.right.number}')
        self.assertContains(self.client.get(self.results), 'Лидер не назначен')
        self.assertEqual(self.first.leader, self.a)

    def test_access_and_temporary_leader(self):
        self.client.force_login(self.member)
        page = self.client.get(self.results)
        self.assertContains(page, 'Пати-лидер')
        self.assertNotContains(page, self.change)
        self.assertNotContains(page, 'id="dated-party-2"')
        self.assertEqual(self.post('remove', self.member).status_code, 403)
        set_dated_leader(*self.args, self.member.pk, **self.officer)
        page = self.client.get(self.results)
        self.assertContains(page, self.change)
        self.assertNotContains(page, 'Назначить лидером')
        self.assertNotContains(page, 'Подтвердить перевод')
        self.assertNotContains(page, 'aria-label="Действия · player2"')
        self.assertContains(page, 'aria-label="Действия · player0"')
        self.assertEqual(self.post('leader', self.a, 2).status_code, 403)
        self.assertEqual(self.post('add', self.other, 2, party=self.right.pk).status_code, 403)
        self.post('remove', self.a, 2)
        self.assertFalse(self.left.members.filter(user=self.a).exists())
        self.client.force_login(self.a)
        self.assertNotContains(self.client.get('/'), '#dated-party-')
        self.assertNotContains(self.client.get(self.results), self.change)
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(self.results).status_code, 404)

    def test_leader_can_expand_only_own_party_on_one_date(self):
        from journals.models import ActionEntry

        another = self.invite(2)
        self.left.capacity = 2
        self.left.save(update_fields=['capacity'])
        self.post('reserve', self.other)
        self.client.force_login(self.a)
        page = self.client.get(self.results)
        self.assertContains(page, f'<option value="{self.left.pk}">Отряд 1 · 2/2 · +1 место</option>')
        denied = self.post('add', self.other, 2, party=self.right.pk, expand='1')
        self.assertEqual(denied.status_code, 403)
        self.post('add', self.other, 2, expand='1')
        self.date.sent_to_users.add(self.b)
        self.post('add', self.b, 2, expand='1')
        self.left.refresh_from_db()
        self.assertEqual(self.left.capacity, 3)
        self.assertEqual(self.left.members.count(), 3)
        self.assertTrue(self.left.members.filter(user=self.other).exists())
        log = ActionEntry.objects.filter(actor=self.a, action=ActionEntry.Action.ROSTER).latest('pk')
        self.assertEqual(log.changes['Вместимость'], [2, 3])
        self.post('add', self.b, 3, expand='1')
        self.left.refresh_from_db()
        self.assertEqual(self.left.capacity, 4)
        self.kind.refresh_from_db()
        self.assertEqual(self.kind.party_size, 3)
        self.assertEqual(another.dated_roster.parties.get(number=self.left.number).capacity, 3)
        self.assertFalse(self.first.members.filter(user=self.other).exists())

    def test_expansion_rolls_back_and_only_applies_when_full(self):
        self.left.capacity = 2
        self.left.save(update_fields=['capacity'])
        self.post('add', self.b, expand='1')
        self.left.refresh_from_db()
        self.assertEqual(self.left.capacity, 2)
        self.post('add', self.other, party=self.right.pk, expand='1')
        self.post('move', self.other, 2, party=self.right.pk, target=self.left.pk, expand='1')
        self.left.refresh_from_db()
        self.right.refresh_from_db()
        self.assertEqual(self.left.capacity, 3)
        self.assertEqual(self.right.capacity, 3)
        self.assertTrue(self.left.members.filter(user=self.other).exists())

    def test_confirmed_free_player_enters_reserve_on_existing_date(self):
        another = self.invite(2)
        self.date.attendances.create(user=self.other, status='yes')
        save_response(self.date.pk, self.member, 'yes', '')
        page = self.client.get(self.results)
        self.assertEqual(page.context['reserve_players'], [self.other])
        self.assertEqual(page.context['available_players'], [])
        self.assertFalse(self.roster.members.filter(user=self.other).exists())
        self.assertFalse(get_dated_roster(another.pk, actor=self.other).reserve_ids)
        self.client.force_login(self.a)
        self.assertContains(self.client.get(self.results), 'Резерв · 1')
        self.post('add', self.other)
        self.assertTrue(self.left.members.filter(user=self.other).exists())
        self.assertNotContains(self.client.get(self.results), 'Резерв · 1')
        save_response(self.date.pk, self.other, 'no', '')
        self.assertTrue(self.left.members.filter(user=self.other).exists())
        self.assertContains(self.client.get(self.results), 'Нужна замена')
        self.post('remove', self.other, 2)
        self.assertEqual(self.client.get(self.results).context['available_players'], [self.other])

    def test_automatic_reserve_follows_answer_and_respects_release(self):
        def check(status, expected):
            save_response(self.date.pk, self.other, status, 'Комментарий')
            page = self.client.get(self.results)
            self.assertEqual(page.context['reserve_players'], [self.other] if expected else [])
            self.assertEqual(page.context['available_players'], [] if expected else [self.other])

        check('maybe', False)
        check('yes', True)
        check('no', False)
        check('yes', True)
        check('maybe', False)
        check('yes', True)
        self.post('release', self.other)
        check('yes', False)
        check('no', False)
        check('yes', True)
        self.assertFalse(self.roster.members.filter(user=self.other).exists())

    def test_automatic_reserve_priority_and_personal_status(self):
        self.date.sent_to_users.add(self.b)
        for player in (self.member, self.b):
            player.profile.player_class = 'var'
            player.profile.save()
        save_response(self.date.pk, self.member, 'yes', '')
        save_response(self.date.pk, self.b, 'yes', 'Не показывать лидеру')
        self.client.force_login(self.b)
        self.assertContains(self.client.get(self.results), 'Вы в резерве на эту дату.')
        self.client.force_login(self.a)
        page = self.client.get(self.results, {'replace': self.member.pk})
        self.assertTrue(page.context['replacements'][0].preferred)
        self.assertContains(page, 'попадёт в резерв')
        self.assertNotContains(page, 'Не показывать лидеру')
        self.post('replace', self.member, target=self.b.pk)
        self.assertTrue(self.left.members.filter(user=self.b).exists())
        self.assertEqual(get_dated_roster(self.date.pk, actor=self.a).reserve_ids, {self.member.pk})

    def test_reserve_and_replacement(self):
        from journals.models import ActionEntry

        for player in (self.member, self.other):
            player.profile.player_class = 'var'
            player.profile.save()
        vote = self.date.attendances.create(user=self.member, status='yes')
        self.date.attendances.create(user=self.other, status='yes', comment='<запасной>')
        self.post('reserve', self.other, party='')
        save_party_roster(self.second, self.b, [self.other], actor=self.other)
        self.assertIsNone(self.roster.members.get(user=self.other).party_id)
        self.date.sent_to_users.add(self.b)
        self.assertContains(self.client.get(self.results), '&lt;запасной&gt;')
        self.post('release', self.other, 2)
        self.assertFalse(self.roster.members.filter(user=self.other).exists())
        self.post('reserve', self.other, 3)
        self.client.force_login(self.a)
        vote.status = 'no'
        vote.save()
        page = self.client.get(self.results)
        self.assertContains(page, 'Нужна замена')
        self.assertContains(page, 'Резерв · 1')
        self.assertNotContains(page, 'запасной')
        self.assertTrue(self.left.members.filter(user=self.member).exists())
        page = self.client.get(self.results, {'replace': self.member.pk})
        self.assertEqual(page.context['replacements'], [self.other, self.b])
        self.assertEqual(self.post('release', self.other, 4).status_code, 403)
        params = dict(target=self.other.pk)
        foreign = self.post('replace', self.member, 4, party=self.right.pk, **params)
        self.assertEqual(foreign.status_code, 403)
        self.assertEqual(self.post('replace', self.a, 4, **params).status_code, 403)
        self.post('replace', self.member, 4, **params)
        self.assertTrue(self.left.members.filter(user=self.other).exists())
        self.assertFalse(self.roster.members.filter(user=self.member).exists())
        self.assertTrue(self.first.members.filter(user=self.member).exists())
        self.assertTrue(self.second.members.filter(user=self.other).exists())
        self.assertTrue(self.date.roster_entries.filter(user=self.member).exists())
        log = ActionEntry.objects.filter(actor=self.a, action=ActionEntry.Action.ROSTER).latest('pk')
        self.assertEqual(log.changes['Замена'], [self.member.pk, self.other.pk])
        self.assertEqual(log.changes['Дата'][1], self.date.event_date.isoformat())

    def test_reserve_from_party_and_back(self):
        self.post('reserve', self.member)
        self.assertIsNone(self.roster.members.get(user=self.member).party_id)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.roster.members.create(user=self.member, party=self.right)
        self.post('add', self.member, 2)
        self.assertEqual(self.roster.members.get(user=self.member).party_id, self.left.pk)
        self.assertFalse(self.roster.removed_players.filter(pk=self.member.pk).exists())

    def test_replacement_rechecks_availability_and_rolls_back(self):
        self.post('reserve', self.other)
        vote = self.date.attendances.create(user=self.other, status='no')
        page = self.client.get(self.results, {'replace': self.member.pk})
        self.assertEqual(page.context['replacements'], [])
        for target in (self.other, self.member, self.a, self.b):
            self.post('replace', self.member, 2, target=target.pk)
        vote.delete()
        with patch('events.dated_rosters.record_action', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                replace_dated_member(*self.args, self.member.pk, self.other.pk,
                                     actor=self.other, version=2)
        self.roster.refresh_from_db()
        self.assertEqual(self.roster.version, 2)
        self.assertIsNone(self.roster.members.get(user=self.other).party_id)
        self.assertTrue(self.left.members.filter(user=self.member).exists())

    def test_closed_and_legacy(self):
        EventNotification.objects.filter(pk=self.date.pk).update(points_processed_at=timezone.now())
        page = self.client.get(self.results)
        self.assertContains(page, 'Только просмотр')
        self.assertNotContains(page, self.change)
        self.post('remove', self.member)
        self.assertEqual(self.left.members.count(), 2)
        self.roster.delete()
        self.assertContains(self.client.get(self.results), 'временный состав не создавался')


class DatedRosterTests(DatedSetup, TestCase):
    def test_permanent_editor_fills_third_place_and_invalidates_open_form(self):
        self.client.force_login(self.a)
        form = self.client.get(self.url).context['form']
        response = self.client.post(self.url, {
            'version': form.initial['version'], 'members': [self.member.pk, self.other.pk],
        })
        self.assertEqual(response.status_code, 302)
        updated = get_dated_roster(self.date.pk, actor=self.a)
        left, _ = updated.parties.all()
        self.assertEqual(left.members.count(), 3)
        self.assertFalse(left.members.get(user=self.other).is_leader)
        self.assertFalse(self.date.roster_entries.filter(user=self.other).exists())
        self.assertEqual(self.date.sent_to_users.count(), 3)
        with self.assertRaisesMessage(ValidationError, 'Состав изменился'):
            remove_dated_member(*self.args, self.member.pk, **self.officer)
        save_party_roster(self.first, self.a, [self.member, self.other], actor=self.a)
        self.roster.refresh_from_db()
        self.assertEqual(self.roster.version, 2)

    def test_resave_repairs_missing_player_but_respects_manual_removal(self):
        self.first.members.create(user=self.other)
        for _ in range(2):
            save_party_roster(self.first, self.a, [self.member, self.other], actor=self.other)
        self.assertEqual(self.roster.members.count(), 3)
        remove_dated_member(*self.args, self.other.pk, actor=self.other, version=2)
        save_party_roster(self.first, self.a, [self.member, self.other], actor=self.other)
        self.assertFalse(self.roster.members.filter(user=self.other).exists())
        add_dated_member(*self.args, self.other.pk, actor=self.other, version=3)
        self.assertFalse(self.roster.removed_players.filter(pk=self.other.pk).exists())

    def test_sync_preserves_dated_assignments_and_checks_leadership(self):
        second = self.invite(2)
        set_dated_leader(*self.args, self.member.pk, **self.officer)
        save_party_roster(self.first, self.a, [self.member, self.other], actor=self.a)
        self.assertFalse(self.roster.members.filter(user=self.other).exists())
        self.assertTrue(second.dated_roster.members.filter(user=self.other).exists())
        move_dated_member(*self.args, self.right.pk, self.a.pk, actor=self.other, version=2)
        save_party_roster(self.first, self.a, [self.member, self.other], actor=self.other)
        self.assertEqual(self.roster.members.get(user=self.a).party, self.right)
        self.assertTrue(self.left.members.get(user=self.member).is_leader)
        self.assertTrue(self.left.members.filter(user=self.other).exists())

    def test_sync_skips_full_closed_and_uninvited_dates(self):
        closed = self.invite(2)
        processed = self.invite(3)
        limited = self.invite(4)
        limited.sent_to_users.remove(self.other)
        self.left.capacity = 2
        self.left.save()
        EventNotification.objects.filter(pk=closed.pk).update(
            event_date=timezone.localdate() - timedelta(days=1)
        )
        EventNotification.objects.filter(pk=processed.pk).update(points_processed_at=timezone.now())
        save_party_roster(self.first, self.a, [self.member, self.other], actor=self.a)
        for date in (self.date, closed, processed, limited):
            self.assertEqual(DatedRoster.objects.get(notification=date).version, 1)
            self.assertFalse(date.dated_roster.members.filter(user=self.other).exists())
        self.assertTrue(self.first.members.filter(user=self.other).exists())

    def test_sync_and_permanent_change_roll_back_together(self):
        with patch('events.dated_rosters.record_action', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                save_party_roster(self.first, self.a, [self.member, self.other], actor=self.other)
        self.assertFalse(self.first.members.filter(user=self.other).exists())
        self.assertFalse(self.roster.members.filter(user=self.other).exists())
        self.roster.refresh_from_db()
        self.assertEqual(self.roster.version, 1)

    def test_resave_skips_player_removed_before_tracking(self):
        self.left.members.filter(user=self.member).delete()
        save_party_roster(self.first, self.a, [self.member, self.other])
        self.assertFalse(self.roster.members.filter(user=self.member).exists())
        self.assertTrue(self.roster.members.filter(user=self.other).exists())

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
    def test_two_parties_claim_one_reserve(self):
        db = connections['default']
        if db.vendor == 'sqlite' and db.is_in_memory_db():
            self.skipTest('Для параллельных транзакций нужна файловая SQLite или PostgreSQL.')
        move_dated_member(*self.args, self.right.pk, self.member.pk, **self.officer)
        set_dated_reserve(self.date.pk, self.other.pk, reserve=True, actor=self.other, version=2)
        barrier = Barrier(2)

        def submit(pair):
            party, player = pair
            try:
                barrier.wait(timeout=10)
                replace_dated_member(
                    self.date.pk, party.pk, player.pk, self.other.pk, actor=self.other, version=3
                )
                return 'saved'
            except ValidationError as error:
                return error.code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, [(self.left, self.a), (self.right, self.member)]))
        self.assertCountEqual(results, ['saved', 'stale_roster'])
        self.assertIsNotNone(self.roster.members.get(user=self.other).party_id)
        self.assertEqual(self.roster.members.count(), 2)
        self.assertTrue(self.first.members.filter(user=self.member).exists())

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
