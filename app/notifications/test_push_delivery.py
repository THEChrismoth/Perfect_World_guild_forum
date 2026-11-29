import hashlib
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from requests import Response

from events.models import EventNotification, EventType
from events.utils import send_event_notification
from journals.models import ErrorEntry
from .models import Notification, PushDelivery, PushSubscription
from .push_delivery import MAX_ATTEMPTS, PushResult, process_push_deliveries, send_web_push
from .push_settings import PushConfig, encode_push_key
from .utils import send_notification, send_notification_to_group


def _encode_public_key(key):
    return encode_push_key(
        key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    )


class PushDeliveryTests(TestCase):
    def setUp(self):
        server_key = ec.generate_private_key(ec.SECP256R1())
        server_key_bytes = server_key.private_numbers().private_value.to_bytes(32, 'big')
        self.config = PushConfig(
            public_key=_encode_public_key(server_key),
            private_key=encode_push_key(server_key_bytes),
            subject='mailto:push@example.test',
        )
        self.user = User.objects.create_user(username='player')
        endpoint = 'https://fcm.googleapis.com/fcm/send/device-test'
        self.subscription = PushSubscription.objects.create(
            user=self.user,
            endpoint=endpoint,
            endpoint_hash=hashlib.sha256(endpoint.encode()).hexdigest(),
            p256dh=_encode_public_key(ec.generate_private_key(ec.SECP256R1())),
            auth=encode_push_key(b'a' * 16),
        )

    def enqueue(self, title='Новость'):
        with patch('notifications.push_queue.get_push_config', return_value=self.config):
            send_notification(self.user, title, 'Подробности на сайте')

    def test_queue_rolls_back_and_coalesces_only_new_notifications(self):
        with transaction.atomic():
            self.enqueue()
            self.assertEqual(PushDelivery.objects.count(), 1)
            transaction.set_rollback(True)

        self.assertFalse(Notification.objects.exists())
        self.assertFalse(PushDelivery.objects.exists())
        with patch('notifications.push_delivery.webpush') as outbound:
            self.enqueue('Новости')
            first = PushDelivery.objects.get()
            self.enqueue('Ещё новости')
            pending = PushDelivery.objects.get()
            outbound.assert_not_called()

        self.assertEqual(Notification.objects.count(), 2)
        self.assertEqual(pending.pk, first.pk)
        self.assertNotEqual(pending.generation, first.generation)
        self.assertEqual(pending.subscription, self.subscription)

    def test_event_and_group_notifications_use_the_shared_queue(self):
        self.user.groups.add(Group.objects.create(name='Член гильдии'))
        other = User.objects.create_user(username='other')
        other.groups.add(Group.objects.get(name='Член гильдии'))
        event_type = EventType.objects.create(name='Сбор')
        invitation = EventNotification.objects.create(
            event_type=event_type, event_date=timezone.localdate() + timedelta(days=1)
        )
        with patch('notifications.push_queue.get_push_config', return_value=self.config):
            self.assertEqual(send_event_notification(invitation.pk), 2)
            self.assertEqual(send_notification_to_group('Член гильдии', 'Встреча', 'Текст'), 2)
        self.assertEqual(PushDelivery.objects.get().subscription, self.subscription)
        self.assertEqual(Notification.objects.count(), 4)

    @override_settings(DEMO_MODE=True, PUSH_ENABLED=True)
    def test_demo_preserves_site_alert_without_push(self):
        send_notification(self.user, 'Демо', 'Текст')
        self.assertTrue(Notification.objects.exists())
        self.assertFalse(PushDelivery.objects.exists())

    def test_new_notification_during_send_can_be_claimed_only_after_release(self):
        self.enqueue()

        def send(subscription, config, *, ttl):
            self.assertEqual(subscription.pk, self.subscription.pk)
            self.assertLessEqual(ttl, 3600)
            self.enqueue('Во время отправки')
            self.assertEqual(process_push_deliveries(config), 0)
            return PushResult.SENT, None

        with patch('notifications.push_delivery.send_web_push', side_effect=send):
            self.assertEqual(process_push_deliveries(self.config), 1)
        self.assertEqual(PushDelivery.objects.get().attempts, 0)

        with patch(
            'notifications.push_delivery.send_web_push', return_value=(PushResult.SENT, None)
        ):
            self.assertEqual(process_push_deliveries(self.config), 1)
        self.assertFalse(PushDelivery.objects.exists())

    def test_retry_waits_for_provider_and_records_only_fixed_failure(self):
        self.enqueue()
        with patch(
            'notifications.push_delivery.send_web_push', return_value=(PushResult.RETRY, '600')
        ):
            self.assertEqual(process_push_deliveries(self.config), 1)
            self.assertEqual(process_push_deliveries(self.config), 0)
            self.assertFalse(ErrorEntry.objects.exists())

            pending = PushDelivery.objects.get()
            self.assertGreater(pending.available_at, timezone.now() + timedelta(minutes=9))
            self.assertEqual(pending.attempts, 1)
            past = timezone.now() - timedelta(seconds=2)
            PushDelivery.objects.update(
                available_at=past, leased_until=past, attempts=MAX_ATTEMPTS - 1
            )
            self.assertEqual(process_push_deliveries(self.config), 1)

        self.assertTrue(PushSubscription.objects.filter(pk=self.subscription.pk).exists())
        self.assertFalse(PushDelivery.objects.exists())
        error = ErrorEntry.objects.get()
        self.assertEqual(error.issue, ErrorEntry.Issue.WEB_PUSH_DELIVERY)
        self.assertEqual(error.location, 'Повторные попытки не помогли')

    def test_new_generation_survives_worker_stopping_at_attempt_limit(self):
        self.enqueue()
        PushDelivery.objects.update(
            attempts=MAX_ATTEMPTS,
            leased_until=timezone.now() + timedelta(minutes=1),
            lease_token=uuid4(),
        )
        self.enqueue('После захвата последней попытки')
        with patch(
            'notifications.push_delivery.send_web_push', return_value=(PushResult.SENT, None)
        ) as send:
            self.assertEqual(process_push_deliveries(self.config), 0)
            PushDelivery.objects.update(leased_until=timezone.now() - timedelta(seconds=1))
            self.assertEqual(process_push_deliveries(self.config), 1)
            send.assert_called_once()
        self.assertFalse(PushDelivery.objects.exists())

    def test_expired_subscription_and_its_delivery_are_removed(self):
        self.enqueue()
        with patch(
            'notifications.push_delivery.send_web_push', return_value=(PushResult.EXPIRED, None)
        ):
            self.assertEqual(process_push_deliveries(self.config), 1)
        self.assertFalse(PushSubscription.objects.exists())
        self.assertFalse(PushDelivery.objects.exists())

    def test_inactive_user_is_skipped_at_enqueue_and_send(self):
        self.enqueue()
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])

        with patch('notifications.push_delivery.send_web_push') as send:
            self.assertEqual(process_push_deliveries(self.config), 0)
        send.assert_not_called()
        self.enqueue('После деактивации')
        self.assertFalse(PushDelivery.objects.exists())

    def test_transport_encrypts_payload_and_never_follows_redirect(self):
        with patch('requests.Session.send') as transport:
            response = Response()
            response.status_code = 302
            response.headers['Location'] = 'https://example.test/other'
            response._content_consumed = True
            transport.return_value = response
            self.assertEqual(
                send_web_push(self.subscription, self.config, ttl=180), (PushResult.REJECTED, None)
            )

        self.assertEqual(transport.call_count, 1)
        (prepared,) = transport.call_args.args
        self.assertEqual(prepared.url, self.subscription.endpoint)
        self.assertEqual(prepared.headers['Content-Encoding'], 'aes128gcm')
        self.assertTrue(prepared.headers['Authorization'].startswith('vapid '))
        self.assertEqual(prepared.headers['TTL'], '180')
        self.assertNotIn('/notifications/'.encode(), prepared.body)
        self.assertEqual(transport.call_args.kwargs['timeout'], (3, 5))
        self.assertFalse(transport.call_args.kwargs['allow_redirects'])

    def test_transport_reads_provider_retry_and_expired_status(self):
        for status, retry_header, expected in (
            (429, '450', (PushResult.RETRY, '450')),
            (410, None, (PushResult.EXPIRED, None)),
            (202, None, (PushResult.SENT, None)),
        ):
            with self.subTest(status=status), patch('requests.Session.send') as transport:
                response = Response()
                response.status_code = status
                response._content_consumed = True
                if retry_header:
                    response.headers['Retry-After'] = retry_header
                transport.return_value = response
                self.assertEqual(send_web_push(self.subscription, self.config, ttl=180), expected)

    def test_worker_leaves_database_queue_alone_when_disabled(self):
        self.enqueue()
        with (
            patch(
                'notifications.management.commands.run_push_worker.get_push_config',
                return_value=None,
            ),
            patch('notifications.push_delivery.send_web_push') as send,
        ):
            call_command('run_push_worker', once=True)
        send.assert_not_called()
        self.assertTrue(PushDelivery.objects.exists())
