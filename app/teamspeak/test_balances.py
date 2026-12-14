from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep
from unittest import skipUnless

from django.contrib.auth.models import User
from django.db import connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from auction.models import AuctionBid, AuctionLot, PointsTransaction
from events.models import EventAttendance, EventNotification, EventType
from .attendance import finalize
from .models import EventPresence


@skipUnless(connection.vendor == 'postgresql', 'Блокировки профиля проверяются на PostgreSQL.')
class AttendanceBalanceTests(TransactionTestCase):
    def setUp(self):
        self.player = User.objects.create_user('Игрок')
        self.profile = self.player.profile
        self.profile.add_points(100)
        self.lot = AuctionLot.objects.create(name='Лот', initial_price=40)
        AuctionBid.objects.create(
            lot=self.lot, bidder=self.player, bid_amount=40, is_frozen=True, status='frozen'
        )
        event_type = EventType.objects.create(name='Ивент', points_present=10, points_absent=80)
        self.event = EventNotification.objects.create(
            event_type=event_type,
            event_date=timezone.localdate(),
            sent_at=timezone.now(),
            attendance_source=EventNotification.AttendanceSource.TEAMSPEAK,
        )
        EventAttendance.objects.create(notification=self.event, user=self.player, status='yes')

    def finish_during_checkout(self):
        backend_pid = Queue()

        def finish_event():
            try:
                connection.ensure_connection()
                backend_pid.put(connection.connection.info.backend_pid)
                return finalize(self.event.pk)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                success, message = self.lot.process_auction_end()
                self.assertTrue(success, message)
                future = pool.submit(finish_event)
                pid = backend_pid.get(timeout=10)
                # Фиксируем оплату, когда ивент уже ждёт её транзакцию.
                with connection.cursor() as cursor:
                    deadline = monotonic() + 10
                    while monotonic() < deadline:
                        cursor.execute('SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))', [pid])
                        if cursor.fetchone()[0]:
                            break
                        if future.done():
                            self.fail(f'Ивент завершился до фиксации оплаты: {future.result()}')
                        sleep(0.01)
                    else:
                        self.fail('Ивент не дождался блокировки профиля')
            self.assertTrue(future.result(timeout=10))
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.spent_points, 40)
        self.assertEqual(self.lot.transactions.get(transaction_type='debit').amount, 40)

    def test_event_reward_preserves_auction_debit(self):
        EventPresence.objects.create(notification=self.event, user=self.player, minutes=30)
        self.finish_during_checkout()
        self.assertEqual(self.profile.activity_points, 70)
        self.assertEqual(self.profile.earned_points, 110)
        reward = PointsTransaction.objects.get(lot=None, transaction_type='credit')
        self.assertEqual(reward.amount, 10)

    def test_event_penalty_uses_balance_after_checkout(self):
        self.finish_during_checkout()
        self.assertEqual(self.profile.activity_points, 0)
        self.assertEqual(self.profile.earned_points, 40)
        penalty = PointsTransaction.objects.get(lot=None, transaction_type='debit')
        self.assertEqual(penalty.amount, 60)
