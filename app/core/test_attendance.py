from datetime import time, timedelta

from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from events.models import EventAttendance, EventNotification, EventType
from events.utils import get_presence_report
from skirmishes.models import Participant, Skirmish
from teamspeak.attendance import finalize
from teamspeak.models import EventPresence
from .models import SiteSettings
from .roles import GUILD_GROUP


@override_settings(SECURE_SSL_REDIRECT=False)
class AttendanceStatsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.member = User.objects.create_user('Игрок')
        cls.partner = User.objects.create_user('Напарник')
        cls.group = Group.objects.get_or_create(name=GUILD_GROUP)[0]
        cls.group.user_set.add(cls.member, cls.partner)
        cls.kind = EventType.objects.create(
            name='ТВ', ts_channels='Гильдия', min_presence_minutes=10
        )

    def setUp(self):
        self.client.force_login(self.member)
        self.url = reverse('attendance_stats')
        self.now = timezone.now()

    def event(self, days, *, invited=True):
        event = EventNotification.objects.create(
            event_type=self.kind,
            event_date=timezone.localdate() - timedelta(days=days),
            start_time=time(12),
            sent_at=self.now - timedelta(days=days + 1),
        )
        if invited:
            event.sent_to_users.add(self.member)
        return event

    def skirmish(self, days, *, reviewed=True):
        start = self.now - timedelta(days=days)
        end = start + timedelta(hours=1)
        return Skirmish.objects.create(
            title='Сбор',
            code='1234',
            ts_channel='Гильдия',
            started_at=start,
            ended_at=end,
            reviewed_at=end if reviewed else None,
            min_minutes=10,
        )

    def test_only_final_attendance_counts_each_gathering_once(self):
        for days in (1, 2):
            event = self.event(days)
            EventAttendance.objects.create(notification=event, user=self.partner, status='yes')
            EventPresence.objects.create(notification=event, user=self.member, minutes=10)
            EventPresence.objects.create(notification=event, user=self.partner, minutes=9)
            finalize(event.pk)
        for days, minutes, override in [(1, 10, None), (2, 0, True), (3, 30, False)]:
            session = self.skirmish(days)
            Participant.objects.create(
                skirmish=session, user=self.member, minutes=minutes, attendance_override=override
            )
            Participant.objects.create(skirmish=session, user=self.partner, joined_at=self.now)
        pending = self.event(3)
        EventPresence.objects.create(notification=pending, user=self.member, minutes=60)
        Participant.objects.create(
            skirmish=self.skirmish(4, reviewed=False), user=self.member, minutes=40
        )
        response = self.client.get(self.url)
        self.assertEqual(response.context['event_count'], 2)
        self.assertEqual(response.context['skirmish_count'], 3)
        self.assertEqual(response.context['my_visits'], 4)
        rows = [
            (p.pk, p.event_visits, p.skirmish_visits, p.total_visits)
            for p in response.context['page']
        ]
        self.assertEqual(rows, [(self.member.pk, 2, 2, 4), (self.partner.pk, 0, 0, 0)])

    def test_final_threshold_survives_changes_to_type_in_both_reports(self):
        event = self.event(1)
        EventPresence.objects.create(notification=event, user=self.member, minutes=10)
        finalize(event.pk)
        EventType.objects.filter(pk=self.kind.pk).update(min_presence_minutes=45, ts_channels='')
        event.refresh_from_db()
        self.assertEqual(event.presence_threshold, 10)
        self.assertTrue(get_presence_report(event)[0]['present'])
        self.assertEqual(self.client.get(self.url).context['my_visits'], 1)

    def test_personal_statistics_only_include_the_viewer_even_on_other_pages(self):
        self.skirmish(1)
        admin = User.objects.create_superuser('Мастер')
        settings = SiteSettings.load()
        settings.statistics_visibility = SiteSettings.StatisticsVisibility.PERSONAL
        settings.save(update_fields=['statistics_visibility'])
        for viewer in (self.member, self.partner, admin):
            with self.subTest(viewer=viewer):
                self.client.force_login(viewer)
                response = self.client.get(self.url, {'period': '30', 'page': 2, 'user': admin.pk})
                self.assertContains(response, 'Моя статистика')
                self.assertEqual(response.context['page'].paginator.count, 1)
                self.assertEqual([p.pk for p in response.context['page']], [viewer.pk])

    def test_visibility_and_current_membership(self):
        hidden = self.event(1, invited=False)
        hidden.sent_to_users.add(self.partner)
        EventPresence.objects.create(notification=hidden, user=self.member, minutes=10)
        finalize(hidden.pk)
        self.assertContains(self.client.get(self.url), 'За этот период ещё нет итогов')
        self.member.user_permissions.add(Permission.objects.get(codename='view_eventnotification'))
        self.partner.is_active = False
        self.partner.save(update_fields=['is_active'])
        staff = User.objects.create_user('Администратор', is_superuser=True)
        response = self.client.get(self.url)
        self.assertEqual(response.context['my_visits'], 1)
        self.assertEqual({p.pk for p in response.context['page']}, {self.member.pk, staff.pk})
        self.member.groups.clear()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_period_uses_gathering_date_instead_of_the_review_date(self):
        for days in (29, 30):
            finalize(self.event(days).pk)
            session = self.skirmish(days)
            session.reviewed_at = self.now
            session.save(update_fields=['reviewed_at'])
        response = self.client.get(self.url, {'period': '30'})
        self.assertEqual(response.context['event_count'], 1)
        self.assertEqual(response.context['skirmish_count'], 1)
        response = self.client.get(self.url, {'period': 'all'})
        self.assertEqual(response.context['event_count'], 2)
        self.assertEqual(response.context['skirmish_count'], 2)
