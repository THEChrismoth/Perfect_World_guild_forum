from django.test import TestCase, override_settings
from django.urls import reverse

from .models import BotControl, TsTask
from .tests import TOKEN, bot_headers


@override_settings(TSBOT_API_TOKEN=TOKEN)
class ControlTests(TestCase):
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
