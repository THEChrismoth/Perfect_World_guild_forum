import datetime
import io
import json

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from auction.models import PointsTransaction
from events.models import EventAttendance, EventNotification, EventType
from profiles.forms import ProfileForm
from profiles.models import Profile
from . import attendance
from .models import GUILD_GROUP, EventPresence, TeamSpeakSettings, TsLink, TsRoom, TsTask

TOKEN = 'test-bot-token'
UID_A = 'A' * 27 + '='
UID_B = 'B' * 27 + '='
UID_C = 'C' * 27 + '='


def bot_headers():
    return {'HTTP_AUTHORIZATION': f'Bearer {TOKEN}'}


def make_member(username, uid=None, verified=False):
    user = User.objects.create_user(username, password='pass')
    user.groups.add(Group.objects.get_or_create(name=GUILD_GROUP)[0])
    if uid:
        user.profile.ts3_id = uid
        user.profile.save()
    if verified:
        TsLink.objects.create(
            user=user,
            uid=uid,
            status='verified',
            token=TsLink.new_token(),
            verified_at=timezone.now(),
        )
    return user


def bot_online():
    TeamSpeakSettings.objects.update_or_create(pk=1, defaults={'bot_last_seen': timezone.now()})


@override_settings(TSBOT_API_TOKEN=TOKEN, SECURE_SSL_REDIRECT=False)
class BotApiTests(TestCase):
    def test_token_required(self):
        self.assertEqual(self.client.get(reverse('tsbot_api:state')).status_code, 403)
        self.assertEqual(
            self.client.get(
                reverse('tsbot_api:state'), HTTP_AUTHORIZATION='Bearer wrong'
            ).status_code,
            403,
        )
        with override_settings(TSBOT_API_TOKEN=''):
            self.assertEqual(
                self.client.get(reverse('tsbot_api:state'), **bot_headers()).status_code, 403
            )

    @override_settings(TS_MODE='off')
    def test_disabled_rejects_requests_and_tasks(self):
        self.assertIsNone(TsTask.enqueue('verify_link'))
        response = self.client.get(reverse('tsbot_api:state'), **bot_headers())
        self.assertEqual(response.status_code, 403)

    def test_external_tasks_are_isolated(self):
        TsTask.enqueue('delete_room', cid=123)
        with override_settings(TS_MODE='external', TS_SERVER_KEY='other', TS_MANAGE=False, TS_ROOMS=False):
            self.assertIsNone(TsTask.enqueue('grant_guild'))
            self.assertIsNone(TsTask.enqueue('install_license'))
            verify = TsTask.enqueue('verify_link')
            data = self.client.get(reverse('tsbot_api:state'), **bot_headers()).json()
            self.assertEqual([t['id'] for t in data['tasks']], [verify.pk])
        self.assertEqual(TsTask.objects.get(type='delete_room').status, 'pending')

    @override_settings(TS_MODE='external', TS_SERVER_KEY='other')
    def test_independent_external_capabilities(self):
        with override_settings(TS_MANAGE=True, TS_ROOMS=False):
            self.assertEqual(TsTask.allowed_types(), {'verify_link', 'grant_guild', 'revoke_guild'})
            self.assertIsNone(TsTask.enqueue('create_room'))
        with override_settings(TS_MANAGE=False, TS_ROOMS=True):
            self.assertEqual(TsTask.allowed_types(), {'verify_link', 'create_room', 'delete_room'})
            self.assertIsNone(TsTask.enqueue('grant_guild'))

    def test_state_hands_out_tasks_once(self):
        task = TsTask.enqueue('grant_guild', uid=UID_A)

        data = self.client.get(reverse('tsbot_api:state'), **bot_headers()).json()

        self.assertEqual([t['id'] for t in data['tasks']], [task.pk])
        self.assertEqual(data['tasks'][0]['payload'], {'uid': UID_A})
        self.assertTrue(TeamSpeakSettings.load().bot_online)
        task.refresh_from_db()
        self.assertEqual(task.status, 'running')
        # Второй опрос не выдаёт ту же задачу повторно.
        self.assertEqual(
            self.client.get(reverse('tsbot_api:state'), **bot_headers()).json()['tasks'], []
        )

    def test_stale_running_task_requeued(self):
        task = TsTask.enqueue('grant_guild', uid=UID_A)
        TsTask.objects.filter(pk=task.pk).update(
            status='running', started_at=timezone.now() - datetime.timedelta(minutes=30)
        )

        data = self.client.get(reverse('tsbot_api:state'), **bot_headers()).json()

        self.assertEqual([t['id'] for t in data['tasks']], [task.pk])

    def test_task_result(self):
        task = TsTask.enqueue('grant_guild', uid=UID_A)
        url = reverse('tsbot_api:task_result', args=[task.pk])

        response = self.client.post(
            url,
            json.dumps({'ok': False, 'error': 'клиент не найден'}),
            content_type='application/json',
            **bot_headers(),
        )

        self.assertEqual(response.status_code, 200)
        task.refresh_from_db()
        self.assertEqual(task.status, 'failed')
        self.assertEqual(task.error, 'клиент не найден')

    def test_license_download(self):
        TeamSpeakSettings.objects.update_or_create(
            pk=1, defaults={'license_data': b'LICENSE-BYTES', 'license_name': 'licensekey.dat'}
        )

        response = self.client.get(reverse('tsbot_api:license'), **bot_headers())

        self.assertEqual(response.content, b'LICENSE-BYTES')


@override_settings(TSBOT_API_TOKEN=TOKEN, SECURE_SSL_REDIRECT=False)
class LinkFlowTests(TestCase):
    def setUp(self):
        self.user = make_member('Аквилон', uid=UID_A)
        self.client.force_login(self.user)
        bot_online()

    def test_request_confirm_grant(self):
        self.client.post(reverse('teamspeak:request_access'))

        link = TsLink.objects.get(user=self.user)
        self.assertEqual(link.status, 'pending')
        verify = TsTask.objects.get(type='verify_link')
        self.assertEqual(verify.payload['uid'], UID_A)
        self.assertIn(reverse('teamspeak:confirm', args=[link.token]), verify.payload['url'])
        self.assertTrue(verify.payload['url'].startswith('http'))

        # Чужой аккаунт не может подтвердить ссылку.
        stranger = make_member('Чужой')
        self.client.force_login(stranger)
        self.assertEqual(
            self.client.get(reverse('teamspeak:confirm', args=[link.token])).status_code, 404
        )

        self.client.force_login(self.user)
        self.client.get(reverse('teamspeak:confirm', args=[link.token]))
        self.client.get(reverse('teamspeak:confirm', args=[link.token]))
        link.refresh_from_db()
        self.assertTrue(link.verified)
        self.assertEqual(TsTask.objects.filter(type='grant_guild', payload__uid=UID_A).count(), 1)

    def test_pending_link_expires_on_removal_and_rejoin_requires_new_link(self):
        guild = Group.objects.get(name=GUILD_GROUP)
        self.client.post(reverse('teamspeak:request_access'), {'uid': UID_B})
        old_token = TsLink.objects.get(user=self.user).token

        self.user.groups.remove(guild)
        self.assertFalse(TsLink.objects.filter(user=self.user).exists())
        self.user.groups.add(guild)
        old_url = reverse('teamspeak:confirm', args=[old_token])
        self.assertEqual(self.client.get(old_url).status_code, 404)
        self.assertFalse(TsTask.objects.filter(type='grant_guild').exists())

        self.client.post(reverse('teamspeak:request_access'), {'uid': UID_B})
        new_link = TsLink.objects.get(user=self.user)
        self.client.get(reverse('teamspeak:confirm', args=[new_link.token]))
        grant = TsTask.objects.get(user=self.user, type='grant_guild')
        self.assertEqual(grant.payload['uid'], UID_B)

    def test_reopen_confirm_link_after_failed_grant(self):
        self.client.post(reverse('teamspeak:request_access'))
        link = TsLink.objects.get(user=self.user)
        url = reverse('teamspeak:confirm', args=[link.token])
        self.client.get(url)
        TsTask.objects.filter(user=self.user, type='grant_guild').update(status='failed')
        self.client.get(url)
        self.client.get(url)
        grants = TsTask.objects.filter(user=self.user, type='grant_guild', payload__uid=UID_A)
        self.assertEqual(list(grants.values_list('status', flat=True)), ['pending', 'failed'])
        grants.update(status='done')
        self.client.get(url)
        self.assertEqual(grants.count(), 2)

    def test_legacy_pending_link_requires_current_membership(self):
        self.user.groups.clear()
        link = TsLink.objects.create(user=self.user, uid=UID_B, token=TsLink.new_token())
        response = self.client.get(reverse('teamspeak:confirm', args=[link.token]))

        self.assertEqual(response.status_code, 403)
        link.refresh_from_db()
        self.assertFalse(link.verified)
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.ts3_id, UID_A)
        self.assertFalse(TsTask.objects.filter(type='grant_guild').exists())
        self.user.groups.add(Group.objects.get(name=GUILD_GROUP))
        self.assertFalse(TsLink.objects.filter(pk=link.pk).exists())

    def test_not_guild_member_rejected(self):
        outsider = User.objects.create_user('Гость', password='pass')
        outsider.profile.ts3_id = UID_B
        outsider.profile.save()
        self.client.force_login(outsider)

        self.client.post(reverse('teamspeak:request_access'))

        self.assertFalse(TsTask.objects.exists())

    def test_bot_offline_rejected(self):
        TeamSpeakSettings.objects.filter(pk=1).update(
            bot_last_seen=timezone.now() - datetime.timedelta(hours=1)
        )

        self.client.post(reverse('teamspeak:request_access'))

        self.assertFalse(TsTask.objects.exists())

    def test_profile_reports_result_for_confirmed_uid_and_server(self):
        self.client.post(reverse('teamspeak:request_access'))
        link = TsLink.objects.get(user=self.user)
        self.client.get(reverse('teamspeak:confirm', args=[link.token]))
        grant = TsTask.objects.get(type='grant_guild', user=self.user)
        url = reverse('profile_view', args=[self.user.username])
        self.assertContains(self.client.get(url), 'Ожидается выдача группы гильдии')
        grant.status = 'done'
        grant.save(update_fields=['status'])
        for server_key, uid in [('another-server', UID_A), (grant.server_key, UID_B)]:
            TsTask.objects.create(type='revoke_guild', user=self.user, status='done',
                                  server_key=server_key, payload={'uid': uid})
        self.assertContains(self.client.get(url), 'Бот выдал вам группу гильдии')
        revoke = TsTask.enqueue('revoke_guild', user=self.user, uid=UID_A)
        revoke.status = 'done'
        revoke.save(update_fields=['status'])
        self.assertContains(self.client.get(url), 'Бот снял группу гильдии')

    def test_profile_card_shown_to_owner(self):
        response = self.client.get(reverse('profile_view', args=[self.user.username]))

        self.assertContains(response, 'Получить доступ в TS3')
        self.assertContains(response, 'локальный')
        self.assertContains(response, UID_A)  # Свой ID — уже в поле ввода

        other = make_member('Другой')
        self.client.force_login(other)
        response = self.client.get(reverse('profile_view', args=[self.user.username]))
        self.assertNotContains(response, 'Получить доступ в TS3')
        self.assertNotContains(response, UID_A)

    def test_entered_uid_saved_to_profile_after_confirm(self):
        self.user.profile.ts3_id = None
        self.user.profile.save()

        self.client.post(reverse('teamspeak:request_access'), {'uid': UID_C})
        link = TsLink.objects.get(user=self.user)
        self.assertEqual(TsTask.objects.get(type='verify_link').payload['uid'], UID_C)

        self.client.get(reverse('teamspeak:confirm', args=[link.token]))
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.ts3_id, UID_C)  # ID сохранился в профиле
        link.refresh_from_db()
        self.assertTrue(link.verified)  # Сохранение ID в профиль не сбросило привязку

    def test_uid_linked_to_other_account_rejected(self):
        other = make_member('Другой', uid=UID_B, verified=True)

        self.client.post(reverse('teamspeak:request_access'), {'uid': UID_B})

        self.assertFalse(TsLink.objects.filter(user=self.user).exists())
        self.assertTrue(TsLink.objects.filter(user=other, status='verified').exists())

    def test_manual_uid_validated(self):
        self.client.post(reverse('teamspeak:request_access'), {'uid': 'мой ник'})
        self.assertFalse(TsTask.objects.exists())

        self.client.post(reverse('teamspeak:request_access'), {'uid': UID_C})
        self.assertEqual(TsTask.objects.get(type='verify_link').payload['uid'], UID_C)


@override_settings(TSBOT_API_TOKEN=TOKEN, SECURE_SSL_REDIRECT=False)
class RoomTests(TestCase):
    def setUp(self):
        self.user = make_member('Аквилон', uid=UID_A, verified=True)
        self.client.force_login(self.user)
        bot_online()

    def test_create_and_delete_room(self):
        self.client.post(reverse('teamspeak:room_create'), {'name': '  Комната   Аквилона '})

        room = TsRoom.objects.get(owner=self.user)
        self.assertEqual(room.name, 'Комната Аквилона')
        task = TsTask.objects.get(type='create_room')
        self.assertEqual(
            task.payload, {'room_id': room.pk, 'name': 'Комната Аквилона', 'owner_uid': UID_A}
        )

        self.client.post(
            reverse('tsbot_api:task_result', args=[task.pk]),
            json.dumps({'ok': True, 'data': {'cid': 42}}),
            content_type='application/json',
            **bot_headers(),
        )
        room.refresh_from_db()
        self.assertEqual((room.status, room.channel_id), ('active', 42))

        self.client.post(reverse('teamspeak:room_delete', args=[room.pk]))
        delete_task = TsTask.objects.get(type='delete_room')
        self.assertEqual(delete_task.payload['cid'], 42)
        self.client.post(
            reverse('tsbot_api:task_result', args=[delete_task.pk]),
            json.dumps({'ok': True}),
            content_type='application/json',
            **bot_headers(),
        )
        self.assertFalse(TsRoom.objects.exists())

    def test_room_limit(self):
        self.client.post(reverse('teamspeak:room_create'), {'name': 'Первая'})
        self.client.post(reverse('teamspeak:room_create'), {'name': 'Вторая'})

        self.assertEqual(TsRoom.objects.count(), 1)

    def test_unverified_cannot_create(self):
        TsLink.objects.filter(user=self.user).update(status='pending')

        self.client.post(reverse('teamspeak:room_create'), {'name': 'Комната'})

        self.assertFalse(TsRoom.objects.exists())


@override_settings(SECURE_SSL_REDIRECT=False)
class SyncSignalTests(TestCase):
    def test_clear_guild_invalidates_pending_links_and_keeps_verified_identity(self):
        pending = make_member('Новобранец')
        TsLink.objects.create(user=pending, uid=UID_A, token=TsLink.new_token())
        verified = make_member('Ветеран', uid=UID_B, verified=True)
        guild = Group.objects.get(name=GUILD_GROUP)

        guild.user_set.clear()
        self.assertFalse(TsLink.objects.filter(user=pending).exists())
        self.assertTrue(TsLink.objects.get(user=verified).verified)
        self.assertEqual(TsTask.objects.get(type='revoke_guild').user, verified)
        guild.user_set.add(verified)
        self.assertEqual(TsTask.objects.get(type='grant_guild').user, verified)

    def test_removing_other_group_preserves_pending_link(self):
        user = make_member('Новобранец')
        link = TsLink.objects.create(user=user, uid=UID_A, token=TsLink.new_token())
        other = Group.objects.create(name='Стражи')
        user.groups.add(other)
        user.groups.remove(other)

        self.assertTrue(TsLink.objects.filter(pk=link.pk, status='pending').exists())
        self.assertFalse(TsTask.objects.exists())

    def test_removed_from_guild_revokes(self):
        user = make_member('Аквилон', uid=UID_A, verified=True)

        user.groups.remove(Group.objects.get(name=GUILD_GROUP))

        self.assertTrue(TsTask.objects.filter(type='revoke_guild', payload__uid=UID_A).exists())

    def test_added_to_guild_grants(self):
        user = User.objects.create_user('Новичок')
        TsLink.objects.create(user=user, uid=UID_B, status='verified', token=TsLink.new_token())

        user.groups.add(Group.objects.get_or_create(name=GUILD_GROUP)[0])

        self.assertTrue(TsTask.objects.filter(type='grant_guild', payload__uid=UID_B).exists())

    def test_changed_ts3_id_revokes_old(self):
        user = make_member('Аквилон', uid=UID_A, verified=True)

        user.profile.ts3_id = UID_B
        user.profile.save()

        self.assertFalse(TsLink.objects.filter(user=user).exists())
        self.assertTrue(TsTask.objects.filter(type='revoke_guild', payload__uid=UID_A).exists())


class TsIdValidationTests(TestCase):
    def test_format(self):
        user = User.objects.create_user('x')
        base = {'main_set': 'pa'}
        self.assertTrue(ProfileForm({**base, 'ts3_id': UID_A}, instance=user.profile).is_valid())
        form = ProfileForm({**base, 'ts3_id': 'мой ник в тс'}, instance=user.profile)
        self.assertFalse(form.is_valid())
        self.assertIn('Идентификаторы', str(form.errors['ts3_id']))


@override_settings(SECURE_SSL_REDIRECT=False)
class AttendanceTests(TestCase):
    def setUp(self):
        self.present = make_member('Пришёл', uid=UID_A, verified=True)
        self.promised = make_member('Обещал', uid=UID_B, verified=True)
        self.silent = make_member('Молчал', uid=UID_C, verified=True)
        for user in (self.present, self.promised, self.silent):
            user.profile.activity_points = 20
            user.profile.save()

        self.event_type = EventType.objects.create(
            name='МТВ',
            ts_channels='Гильдия / МТВ / ГВГ',
            points_present=10,
            points_absent=5,
            min_presence_minutes=2,
        )
        self.start = timezone.now().replace(second=0, microsecond=0) - datetime.timedelta(
            minutes=30
        )
        local = timezone.localtime(self.start)
        self.notification = EventNotification.objects.create(
            event_type=self.event_type,
            event_date=local.date(),
            start_time=local.time(),
            duration_minutes=60,
            subject='МТВ',
            message='Сбор',
            sent_at=self.start - datetime.timedelta(days=1),
        )
        self.notification.sent_to_users.set([self.present, self.promised, self.silent])
        EventAttendance.objects.create(
            notification=self.notification, user=self.promised, status='yes'
        )
        EventAttendance.objects.create(
            notification=self.notification, user=self.present, status='yes'
        )

    def report(self, minutes_after_start, path):
        now = self.start + datetime.timedelta(minutes=minutes_after_start)
        return attendance.record_presence([{'uid': UID_A, 'path': path}], now)

    def test_path_matching(self):
        rules = ['Гильдия / МТВ / ГВГ']
        self.assertTrue(attendance.path_matches(['Гильдия', 'МТВ / ГВГ'], rules))
        self.assertTrue(attendance.path_matches(['Гильдия', 'МТВ / ГВГ', 'Пати 3'], rules))
        self.assertFalse(attendance.path_matches(['Гильдия', 'КХ', 'Пати 3'], rules))
        self.assertFalse(attendance.path_matches(['Гостиная'], rules))

    def test_minutes_counted_once_per_minute(self):
        path = ['Гильдия', 'МТВ / ГВГ', 'Пати 2']
        self.report(5, path)
        attendance.record_presence(
            [{'uid': UID_A, 'path': path}], self.start + datetime.timedelta(minutes=5, seconds=30)
        )
        self.report(6, path)
        self.report(7, ['Гостиная'])  # Вышел из каналов ивента — не считается

        self.assertEqual(EventPresence.objects.get(user=self.present).minutes, 2)

    def test_no_presence_outside_event(self):
        self.assertEqual(self.report(120, ['Гильдия', 'МТВ / ГВГ']), 0)

    def finish(self):
        return attendance.finalize_due(self.start + datetime.timedelta(minutes=61))

    def test_points_and_penalty_for_promised(self):
        self.report(1, ['Гильдия', 'МТВ / ГВГ', 'Пати 1'])
        self.report(2, ['Гильдия', 'МТВ / ГВГ', 'Пати 1'])

        self.assertEqual(self.finish(), 1)

        points = {
            u.username: User.objects.get(pk=u.pk).profile.activity_points
            for u in (self.present, self.promised, self.silent)
        }
        self.assertEqual(points, {'Пришёл': 30, 'Обещал': 15, 'Молчал': 20})
        self.assertTrue(
            PointsTransaction.objects.filter(
                user=self.present, transaction_type='credit', amount=10
            ).exists()
        )
        self.assertTrue(
            PointsTransaction.objects.filter(
                user=self.promised, transaction_type='debit', amount=5
            ).exists()
        )
        # Повторно не начисляется.
        self.assertEqual(self.finish(), 0)
        self.assertEqual(User.objects.get(pk=self.present.pk).profile.activity_points, 30)

    def test_silent_bot_waits_for_officer_and_manual_settlement_runs_once(self):
        from django.contrib.auth.models import Permission
        from journals.models import ActionEntry

        self.notification.duration_minutes = 10
        self.notification.save(update_fields=['duration_minutes'])
        self.assertEqual(self.finish(), 0)
        self.assertFalse(PointsTransaction.objects.exists())
        self.client.force_login(self.present)
        results = reverse('events:vote_results', args=[self.notification.pk])
        review = reverse('events:attendance_review', args=[self.notification.pk])
        self.assertContains(self.client.get(results), 'Ожидает проверки')
        self.assertEqual(self.client.get(reverse('attendance_stats')).context['event_count'], 0)
        data = {'present': [self.present.pk], 'confirmed': 'on'}
        self.assertEqual(self.client.post(review, data).status_code, 403)
        self.silent.user_permissions.add(
            Permission.objects.get(codename='change_eventnotification')
        )
        self.client.force_login(self.silent)
        self.assertContains(self.client.get(review), self.promised.username)
        self.assertEqual(self.client.post(review, {'present': [self.present.pk]}).status_code, 200)
        self.assertEqual(
            self.client.post(review, {'present': ['999999'], 'confirmed': 'on'}).status_code, 200
        )
        self.assertFalse(PointsTransaction.objects.exists())
        self.assertRedirects(self.client.post(review, data), results)
        self.assertRedirects(self.client.post(review, data), results)
        self.assertEqual(self.finish(), 0)
        self.assertEqual(PointsTransaction.objects.count(), 2)
        self.assertEqual(Profile.objects.get(user=self.present).activity_points, 30)
        self.assertEqual(Profile.objects.get(user=self.promised).activity_points, 15)
        self.assertEqual(EventPresence.objects.get(notification=self.notification).minutes, 0)
        self.assertTrue(ActionEntry.objects.filter(actor=self.silent, action='attendance').exists())
        self.client.force_login(self.present)
        self.assertEqual(self.client.get(reverse('attendance_stats')).context['my_visits'], 1)
        self.assertContains(self.client.get(results), 'Явку подтвердил офицер')

    def test_review_is_closed_before_end_and_after_valid_empty_snapshot(self):
        self.client.force_login(User.objects.create_superuser('officer'))
        url = reverse('events:attendance_review', args=[self.notification.pk])
        results = reverse('events:vote_results', args=[self.notification.pk])
        self.assertRedirects(self.client.post(url, {'confirmed': 'on'}), results)
        self.assertEqual(attendance.record_presence([], self.start), 0)
        self.assertEqual(self.finish(), 1)
        self.assertRedirects(self.client.post(url, {'confirmed': 'on'}), results)
        self.assertEqual(Profile.objects.get(user=self.promised).activity_points, 15)

    def test_scope_all_invited(self):
        attendance.record_presence([], self.start)
        EventAttendance.objects.create(
            notification=self.notification, user=self.silent, status='no'
        )
        self.event_type.penalty_scope = 'all'
        self.event_type.save()
        self.finish()
        all_points = {
            u.username: User.objects.get(pk=u.pk).profile.activity_points
            for u in (self.promised, self.silent)
        }
        self.assertEqual(all_points, {'Обещал': 15, 'Молчал': 15})

    def test_scope_not_declined_skips_declined(self):
        attendance.record_presence([], self.start)
        EventAttendance.objects.create(
            notification=self.notification, user=self.silent, status='no'
        )
        self.event_type.penalty_scope = 'not_declined'
        self.event_type.save()
        self.finish()
        self.assertEqual(User.objects.get(pk=self.silent.pk).profile.activity_points, 20)
        self.assertEqual(User.objects.get(pk=self.promised.pk).profile.activity_points, 15)

    def test_penalty_not_below_zero(self):
        attendance.record_presence([], self.start)
        self.promised.profile.activity_points = 2
        self.promised.profile.save()
        self.finish()
        self.assertEqual(User.objects.get(pk=self.promised.pk).profile.activity_points, 0)

    def test_missing_profile_keeps_settlement_open(self):
        self.report(1, ['Гильдия', 'МТВ / ГВГ'])
        self.report(2, ['Гильдия', 'МТВ / ГВГ'])
        self.promised.profile.delete()
        with self.assertRaises(Profile.DoesNotExist):
            self.finish()
        self.notification.refresh_from_db()
        self.assertIsNone(self.notification.points_processed_at)
        self.assertFalse(PointsTransaction.objects.exists())

    def test_draft_is_not_tracked_or_finalized(self):
        self.notification.sent_at = None
        self.notification.save(update_fields=['sent_at'])
        self.assertEqual(self.report(1, ['Гильдия', 'МТВ / ГВГ']), 0)
        self.assertEqual(self.finish(), 0)
        self.assertFalse(
            attendance.finalize(self.notification.pk, self.start + datetime.timedelta(minutes=61))
        )
        self.assertFalse(
            PointsTransaction.objects.filter(
                user__in=[self.present, self.promised, self.silent]
            ).exists()
        )

    def test_presence_api(self):
        with override_settings(TSBOT_API_TOKEN=TOKEN):
            response = self.client.post(
                reverse('tsbot_api:presence'),
                json.dumps({'clients': [{'uid': UID_A, 'path': ['Гильдия', 'МТВ / ГВГ']}]}),
                content_type='application/json',
                **bot_headers(),
            )
        self.assertEqual(response.json()['marks'], 1)


@override_settings(SECURE_SSL_REDIRECT=False)
class LicenseAdminTests(TestCase):
    def test_upload_creates_install_task(self):
        admin = User.objects.create_superuser('admin', password='pass')
        self.client.force_login(admin)
        url = reverse(
            'admin:teamspeak_teamspeaksettings_change', args=[TeamSpeakSettings.load().pk]
        )

        self.client.post(
            url,
            {
                'server_address': 'myguild.ru',
                'rooms_per_member': '1',
                'max_clients': '64',
                'license_upload': SimpleUploadedFile('licensekey.dat', b'KEY-DATA'),
            },
        )

        settings_obj = TeamSpeakSettings.load()
        self.assertEqual(bytes(settings_obj.license_data), b'KEY-DATA')
        task = TsTask.objects.get(type='install_license')
        self.assertEqual(task.payload, {'max_clients': 64})


class TsAddressCommandTests(TestCase):
    def test_sets_and_prints_address(self):
        out = io.StringIO()
        call_command('ts_address', 'ts.myguild.ru', stdout=out)
        self.assertEqual(TeamSpeakSettings.load().server_address, 'ts.myguild.ru')
        self.assertEqual(out.getvalue().strip(), 'ts.myguild.ru')

    def test_prints_without_changing(self):
        TeamSpeakSettings.objects.create(server_address='ts.myguild.ru')
        out = io.StringIO()
        call_command('ts_address', stdout=out)
        self.assertEqual(out.getvalue().strip(), 'ts.myguild.ru')
