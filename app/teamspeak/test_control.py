from django.test import TestCase, override_settings
from django.urls import reverse

from .models import BotControl, TsTask
from .tests import TOKEN, bot_headers


@override_settings(TSBOT_API_TOKEN=TOKEN)
class ControlTests(TestCase):
    def test_home_channel_only_for_voice_and_known_channels(self):
        from .panel import BotForm

        row = BotControl.current()
        row.report = dict(protocol='voice', channels={'1': 'Гостиная'})
        self.assertTrue(BotForm(row, {'home_channel': '1'}).is_valid())
        self.assertIn('home_channel', BotForm(row, {'home_channel': '2'}).errors)
        row.report['protocol'] = 'client'
        self.assertIn('home_channel', BotForm(row, {'home_channel': '1'}).errors)

    def test_acknowledgement_is_bound_to_revision(self):
        row = BotControl.current()
        row.options = dict(manage=False, rooms=False, attendance=False)
        row.revision = 2
        row.save()
        url = reverse('tsbot_api:control')
        self.assertEqual(self.client.get(url).status_code, 403)
        for revision, report in [(1, {}), (2, {'error': 'denied'}), (2, {})]:
            self.client.post(url, dict(revision=revision, report=report),
                             content_type='application/json', **bot_headers())
            self.assertEqual('grant_guild' in TsTask.allowed_types(), revision == 1 or bool(report))
        self.assertIsNone(TsTask.enqueue('create_room'))
        state = self.client.get(reverse('tsbot_api:state'), **bot_headers()).json()
        self.assertFalse(state['track_presence'])
        response = self.client.post(reverse('tsbot_api:presence'), {'clients': []},
                                    content_type='application/json', **bot_headers())
        self.assertEqual(response.json(), {'ok': True, 'marks': 0, 'skirmish_marks': 0})
        with override_settings(TS_SERVER_KEY='other'):
            self.assertIn('grant_guild', TsTask.allowed_types())

    def test_verified_classes_only(self):
        from .tests import make_member, UID_A, UID_B

        row = BotControl.current()
        row.applied = dict(classes=True, icons=True)
        row.save()
        member = make_member('Mage', UID_A, verified=True)
        member.profile.player_class = 'mag'
        member.profile.save()
        make_member('Other', UID_B)
        url = reverse('tsbot_api:classes')
        self.assertEqual(self.client.get(url).status_code, 403)
        result = self.client.get(url, **bot_headers()).json()
        self.assertEqual(result['members'], {UID_A: 'mag'})
        self.assertEqual(set(result['names']), set(result['icons']))
        member.groups.clear()
        self.assertEqual(self.client.get(url, **bot_headers()).json()['members'], {})

    def test_admin_controls_require_superuser_and_current_revision(self):
        from django.contrib.auth.models import User

        user = User.objects.create_user('admin', is_staff=True)
        self.client.force_login(user)
        url = reverse('admin:teamspeak_botcontrol_changelist')
        self.assertEqual(self.client.get(url).status_code, 403)
        user.is_superuser = True
        user.save()
        row = BotControl.current()
        row.report = {'channels': {'1': 'Гильдия'}, 'groups': {'7': 'Член гильдии'}}
        row.save()
        self.assertContains(self.client.get(url), 'Настройки бота')
        data = dict(revision=0, manage='on', sgid='6')
        self.assertEqual(self.client.post(url, data).status_code, 200)
        data['sgid'] = '7'
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.client.post(url, {'action': 'reconnect', 'revision': 0})
        row.refresh_from_db()
        self.assertEqual(row.action, 'save')
        self.assertEqual(row.options['sgid'], '7')
        self.client.post(url, {'action': 'reconnect', 'revision': 1})
        row.refresh_from_db()
        self.assertEqual(row.action, 'reconnect')

    def test_builtin_keeps_all_channels_when_enabling_classes(self):
        from .panel import BotForm

        row = BotControl.current()
        data = dict(attendance=True, classes=True, auto_groups=True, icons=True)
        row.report = {'protocol': 'builtin'}
        form = BotForm(row, data)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['channels'], [])
        row.report = {'protocol': 'voice'}
        self.assertIn('channels', BotForm(row, data).errors)

    def test_repeated_result_keeps_first_response(self):
        from .tests import UID_A

        task = TsTask.enqueue('grant_guild', uid=UID_A)
        url = reverse('tsbot_api:task_result', args=[task.pk])
        for ok in (True, False):
            response = self.client.post(url, {'ok': ok}, content_type='application/json', **bot_headers())
            self.assertEqual(response.status_code, 200)
        task.refresh_from_db()
        self.assertEqual(task.status, 'done')

    def test_class_history_is_not_queued_or_duplicated(self):
        from .tests import make_member, UID_A

        user = make_member('Guard', UID_A, verified=True)
        row = BotControl.current()
        row.applied = {'classes': True}
        row.save()
        url = reverse('tsbot_api:classes')

        def report(**changes):
            data = dict(revision=0, cursor=0, groups={'guard': '27'}, assignments={UID_A: '27'},
                        status={'remaining': 0}, actions=[
                            dict(type='create_class', sgid='27', code='guard'),
                            dict(type='class_icon', sgid='27', code='guard'),
                            dict(type='grant_class', sgid='27', uid=UID_A),
                        ])
            return self.client.post(url, {**data, **changes}, content_type='application/json', **bot_headers())

        self.assertFalse(report(revision=1).json()['accepted'])
        self.assertTrue(report().json()['accepted'])
        self.assertFalse(report().json()['accepted'])
        self.assertEqual(TsTask.objects.count(), 3)
        grant = TsTask.objects.get(type='grant_class')
        self.assertEqual(grant.user, user)
        self.assertEqual(grant.payload['class_name'], 'Гвардеец')
        self.assertEqual(self.client.get(reverse('tsbot_api:state'), **bot_headers()).json()['tasks'], [])
        self.assertTrue(report(cursor=1, assignments={}, actions=[
            dict(type='revoke_class', sgid='27', uid=UID_A),
        ]).json()['accepted'])
        self.assertEqual(TsTask.objects.get(type='revoke_class').user, user)
        for cursor in (2, 3):
            report(cursor=cursor, actions=[], assignments={}, status={'error': 'denied'})
        self.assertEqual(TsTask.objects.filter(type='sync', status='failed').count(), 1)

    def test_control_reports_once(self):
        row = BotControl.current()
        row.revision, row.action = 1, 'reconnect'
        row.save()
        for _ in range(2):
            self.client.post(reverse('tsbot_api:control'), dict(revision=1, report={}),
                             content_type='application/json', **bot_headers())
        self.assertEqual(TsTask.objects.filter(type='reconnect', status='done').count(), 1)

    def test_bot_journal_is_read_only_and_hides_confirmation_link(self):
        from django.contrib.auth.models import User

        task = TsTask.enqueue('verify_link', url='secret-test-link')
        url = reverse('admin:journals_botentry_changelist')
        self.client.force_login(User.objects.create_user('staff', is_staff=True))
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(User.objects.create_superuser('admin'))
        self.assertContains(self.client.get(url), 'Журнал действий бота TeamSpeak')
        detail = reverse('admin:journals_botentry_change', args=[task.pk])
        self.assertNotContains(self.client.get(detail), 'secret-test-link')
        self.assertEqual(self.client.post(detail, {'status': 'done'}).status_code, 403)

    def test_guild_icon_tracks_replacements_without_class_sync(self):
        import tempfile
        from django.contrib.staticfiles import finders
        from django.core.files import File
        from core.models import SiteSettings
        from .classes import icon

        row = BotControl.current()
        row.applied = dict(guild_icon=True, sgid='7')
        row.assignments = {'existing': '15'}
        row.save()
        url = reverse('tsbot_api:classes')

        def plan():
            return self.client.get(url, **bot_headers()).json()

        default = plan()['guild_icon']
        self.assertTrue(default)
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=tmp):
            site = SiteSettings.load()
            for code in ('guard', 'mag'):
                with open(finders.find(f'class_icon/{code}.png'), 'rb') as file:
                    site.favicon.save('same.png', File(file))
                self.assertEqual(plan()['guild_icon'], icon(code))
            site.favicon.delete()
            self.assertEqual(plan()['guild_icon'], default)
        self.assertEqual(plan()['names'], {})
        data = dict(revision=0, cursor=0, groups={}, assignments={}, status={},
                    actions=[dict(type='guild_icon', sgid='7')])
        self.client.post(url, data, content_type='application/json', **bot_headers())
        self.assertEqual(TsTask.objects.get(type='guild_icon').payload['sgid'], '7')
        row.refresh_from_db()
        self.assertEqual(row.assignments, {'existing': '15'})

    def test_guild_icon_requires_group_and_supported_connection(self):
        from .panel import BotForm

        row = BotControl.current()
        row.report = dict(protocol='client', groups={'7': 'Guild'})
        form = BotForm(row, dict(guild_icon=True))
        self.assertIn('sgid', form.errors)
        self.assertIn('guild_icon', form.errors)
