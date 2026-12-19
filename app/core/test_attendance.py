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
from .models import ModuleSettings, SiteSettings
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
            attendance_source=EventNotification.AttendanceSource.TEAMSPEAK,
        )
        if invited:
            event.sent_to_users.add(self.member)
        return event

    def test_disabled_skirmishes_excluded_from_totals(self):
        self.skirmish(1)
        modules = ModuleSettings.objects.create(pk=1, skirmishes=False)
        self.assertEqual(self.client.get(self.url).context['skirmish_count'], 0)
        modules.skirmishes = True
        modules.save()
        self.assertEqual(self.client.get(self.url).context['skirmish_count'], 1)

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

    def test_responses_and_presence_measure_different_things(self):
        for days, status, minutes in [
            (1, 'yes', 8),
            (2, 'yes', 10),
            (3, 'no', 0),
            (4, None, 12),
            (5, None, 0),
        ]:
            event = self.event(days)
            if status:
                EventAttendance.objects.create(notification=event, user=self.member, status=status)
            if minutes:
                EventPresence.objects.create(notification=event, user=self.member, minutes=minutes)
            finalize(event.pk)
        # Присутствие без приглашения учитывается, остальные даты не становятся пропусками напарника.
        EventPresence.objects.create(notification=event, user=self.partner, minutes=15)
        session = self.skirmish(1)
        Participant.objects.create(
            skirmish=session, user=self.member, minutes=40, attendance_override=False
        )
        Participant.objects.create(
            skirmish=session, user=self.partner, minutes=0, attendance_override=True
        )
        response = self.client.get(self.url)
        players = {p.pk: p for p in response.context['page']}
        me = players[self.member.pk]
        self.assertEqual((me.total_visits, me.missed, me.percent), (2, 4, 33))
        self.assertNotContains(response, '<th scope="col">«Буду»</th>', html=True)
        self.assertEqual((me.unanswered, me.no_shows), (2, 1))
        other = players[self.partner.pk]
        self.assertEqual(
            (other.total_visits, other.missed, other.percent, other.unanswered), (2, 0, 100, 0)
        )
        self.assertEqual(
            response.context['summary'], {'visits': 4, 'missed': 4, 'percent': 50, 'no_shows': 1}
        )
        SiteSettings.objects.update(
            statistics_visibility=SiteSettings.StatisticsVisibility.PERSONAL
        )
        self.assertEqual(
            self.client.get(self.url).context['summary'],
            {'visits': 2, 'missed': 4, 'percent': 33, 'no_shows': 1},
        )

    def test_date_bounds_and_selection_apply_to_final_visible_gatherings(self):
        selected = self.event(2)
        selected.subject = 'Бой за территорию'
        selected.save(update_fields=['subject'])
        finalize(selected.pk)
        finalize(self.event(1).pk)
        hidden = self.event(3, invited=False)
        finalize(hidden.pk)
        pending = self.event(4)
        session = self.skirmish(2)
        day = selected.event_date.isoformat()
        bounded = self.client.get(self.url, {'date_from': day, 'date_to': day})
        self.assertEqual(
            (bounded.context['event_count'], bounded.context['skirmish_count']), (1, 1)
        )
        options = dict(bounded.context['filters'].fields['gathering'].choices)
        self.assertIn(selected.subject, options[f'event-{selected.pk}'])
        self.assertNotIn(f'event-{hidden.pk}', options)
        self.assertNotIn(f'event-{pending.pk}', options)
        for key, counts in [(f'event-{selected.pk}', (1, 0)), (f'skirmish-{session.pk}', (0, 1))]:
            response = self.client.get(self.url, {'gathering': key, 'date_from': day})
            self.assertEqual(
                (response.context['event_count'], response.context['skirmish_count']), counts
            )
        for params in [
            {'gathering': f'event-{hidden.pk}'},
            {'date_from': '2026-03-02', 'date_to': '2026-03-01'},
            {'date_to': 'abc'},
        ]:
            response = self.client.get(self.url, params)
            self.assertTrue(response.context['filters'].errors)
            self.assertEqual(response.context['summary']['visits'], 0)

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
