from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless

from django.contrib.auth.models import User
from django.db import connection, connections
from django.test import TransactionTestCase

from core.roles import GUILD_GROUP
from journals.models import ActionEntry
from notifications.models import Notification
from . import services
from .models import Application


@skipUnless(connection.vendor == 'postgresql', 'Проверка блокировки заявки требует PostgreSQL.')
class DecisionConcurrencyTests(TransactionTestCase):
    def test_only_one_final_decision_takes_effect(self):
        candidate = User.objects.create_user('Кандидат')
        approver = User.objects.create_user('Первый модератор')
        reviewer = User.objects.create_user('Второй модератор')
        application = Application.objects.create(user=candidate, status='voting')
        ready = Barrier(2)

        def decide(approve):
            try:
                # Оба модератора открыли заявку, пока голосование ещё шло.
                copy = Application.objects.get(pk=application.pk)
                ready.wait(timeout=10)
                if approve:
                    return services.approve(copy, approver, add_to_guild=True)
                return services.reject(copy, reviewer, reason='Отказ')
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            accepted, rejected = pool.map(decide, (True, False), timeout=30)

        self.assertCountEqual([accepted, rejected], [True, False])
        application.refresh_from_db()
        self.assertEqual(application.status, 'approved' if accepted else 'rejected')
        self.assertEqual(application.reviewed_by_id, approver.pk if accepted else reviewer.pk)
        self.assertEqual(application.admin_comment, '' if accepted else 'Отказ')
        self.assertEqual(candidate.groups.filter(name=GUILD_GROUP).exists(), accepted)
        notice = Notification.objects.get(user=candidate)
        self.assertEqual(notice.notification_type, 'success' if accepted else 'error')
        entry = ActionEntry.objects.get(module='reception', object_id=str(application.pk))
        self.assertEqual(entry.actor_id, application.reviewed_by_id)
        expected_action = (
            ActionEntry.Action.APPLICATION_APPROVE
            if accepted
            else ActionEntry.Action.APPLICATION_REJECT
        )
        self.assertEqual(entry.action, expected_action)
