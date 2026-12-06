import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import PushSubscription
from .push_settings import encode_push_key, get_push_config, valid_push_endpoint


@override_settings(PUSH_ENABLED=True, PUSH_SUBJECT='mailto:admin@example.org', DEMO_MODE=False)
class WebPushSettingsTests(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.key_path = Path(directory) / 'secrets' / 'vapid.key'
        self.enterContext(override_settings(PUSH_KEY_FILE=self.key_path))
        self.output = StringIO()
        call_command('init_push_key', stdout=self.output)
        self.user = User.objects.create_user('member')
        self.other = User.objects.create_user('other')
        self.client.force_login(self.user)
        self.url = reverse('notifications:push_subscription')
        self.subscription = {
            'endpoint': 'https://fcm.googleapis.com/fcm/send/test',
            'keys': {
                'auth': encode_push_key(bytes(16)),
                'p256dh': encode_push_key(
                    ec.generate_private_key(ec.SECP256R1())
                    .public_key()
                    .public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
                ),
            },
        }

    def post(self, action, **fields):
        return self.client.post(
            self.url, {'action': action, **fields}, content_type='application/json'
        )

    def test_key_is_stable_and_private(self):
        config = get_push_config()
        call_command('init_push_key', stdout=self.output)
        self.assertEqual(get_push_config(), config)
        self.assertNotIn(config.private_key, self.output.getvalue())
        settings_page = self.client.get(reverse('notifications:push_settings'))
        self.assertContains(settings_page, config.public_key)
        self.assertNotContains(settings_page, config.private_key)
        self.assertIn('no-store', settings_page['Cache-Control'])

    def test_subscriptions_are_owned_and_subscribe_is_idempotent(self):
        own = self.subscription
        endpoint = own['endpoint']
        for _ in range(2):
            self.assertEqual(self.post('subscribe', subscription=own).json(), {'enabled': True})
        self.assertEqual(PushSubscription.objects.get().user, self.user)

        self.client.force_login(self.other)
        self.assertEqual(self.post('status', endpoint=endpoint).json(), {'enabled': False})
        self.assertEqual(self.post('unsubscribe', endpoint=endpoint).json(), {'enabled': False})
        self.assertEqual(self.post('subscribe', subscription=own).status_code, 409)
        self.assertEqual(PushSubscription.objects.get().user, self.user)

        self.client.force_login(self.user)
        self.assertEqual(self.post('status', endpoint=endpoint).json(), {'enabled': True})
        self.assertEqual(self.post('unsubscribe', endpoint=endpoint).json(), {'enabled': False})
        self.assertFalse(PushSubscription.objects.exists())

    def test_lost_key_is_not_silently_replaced(self):
        self.assertEqual(self.post('subscribe', subscription=self.subscription).status_code, 200)
        self.key_path.unlink()
        with self.assertRaises(CommandError):
            call_command('init_push_key', stdout=self.output)
        self.assertIsNone(get_push_config())
        self.assertFalse(self.key_path.exists())

    def test_https_contact_matches_the_vapid_signer(self):
        with self.settings(PUSH_SUBJECT='https://example.org/'):
            self.assertEqual(get_push_config().subject, 'https://example.org')
        with self.settings(PUSH_SUBJECT='https://example.org/contact'):
            self.assertIsNone(get_push_config())

    def test_contact_for_legacy_servers_and_local_docker(self):
        for setting in ('', 'auto'):
            for hosts, expected in (
                (['localhost', 'web'], 'mailto:postmaster@localhost'),
                (['localhost', 'guild.example.org', 'web'], 'https://guild.example.org'),
                (['гильдия.рф', 'web'], 'https://' + 'гильдия.рф'.encode('idna').decode('ascii')),
            ):
                with (
                    self.subTest(setting=setting, hosts=hosts),
                    self.settings(PUSH_SUBJECT=setting, ALLOWED_HOSTS=hosts),
                ):
                    call_command('init_push_key', stdout=self.output)
                    self.assertEqual(get_push_config().subject, expected)

    def test_demo_and_disabled_site_cannot_enroll(self):
        for config in ({'DEMO_MODE': True}, {'PUSH_ENABLED': False}):
            with self.settings(**config):
                self.assertIsNone(get_push_config())
                self.assertEqual(
                    self.post('subscribe', subscription=self.subscription).status_code, 503
                )
        self.assertFalse(PushSubscription.objects.exists())

    def test_endpoint_and_keys_are_checked_before_storage(self):
        for endpoint in (
            'https://127.0.0.1/x',
            'https://fcm.googleapis.com@127.0.0.1/x',
            'https://web.push.apple.com.example.org/x',
            'https://fcm.googleapis.com:443/x',
            'https://[invalid/x',
            'http://fcm.googleapis.com/x',
        ):
            with self.subTest(endpoint=endpoint):
                self.assertFalse(valid_push_endpoint(endpoint))
                self.assertEqual(
                    self.post(
                        'subscribe', subscription={**self.subscription, 'endpoint': endpoint}
                    ).status_code,
                    400,
                )
        self.assertTrue(valid_push_endpoint('https://web.push.apple.com/Q-test'))
        self.assertTrue(
            valid_push_endpoint('https://updates.push.services.mozilla.com/push/v2/test')
        )
        invalid_keys = {'p256dh': 'A' * 87, 'auth': self.subscription['keys']['auth']}
        self.assertEqual(
            self.post(
                'subscribe', subscription={**self.subscription, 'keys': invalid_keys}
            ).status_code,
            400,
        )
        self.assertFalse(PushSubscription.objects.exists())

    def test_subscription_api_requires_authentication_post_and_csrf(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        data = json.dumps({'action': 'subscribe', 'subscription': self.subscription})
        guest = Client()
        self.assertEqual(guest.post(self.url, data, 'application/json').status_code, 302)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(self.url, data, 'application/json').status_code, 403)
        client.get(reverse('notifications:push_settings'))
        token = client.cookies['csrftoken'].value
        added = client.post(self.url, data, 'application/json', headers={'X-CSRFToken': token})
        self.assertEqual(added.json(), {'enabled': True})

    def test_root_worker_is_public_javascript(self):
        response = Client().get(reverse('push_worker'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('application/javascript', response['Content-Type'])
        self.assertIn(b'notificationclick', b''.join(response.streaming_content))
