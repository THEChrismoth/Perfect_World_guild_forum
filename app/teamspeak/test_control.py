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
