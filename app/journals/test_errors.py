import logging
import smtplib
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.db import OperationalError
from django.http import HttpResponseNotFound
from django.test import Client, TestCase, override_settings
from django.urls import include, path, reverse

from core.mail import send_site_mail
from core.roles import MODERATOR_GROUP
from teamspeak.models import TsTask
from teamspeak.tasks import apply_task_result

from .errors import record_issue
from .models import ErrorEntry


def failing_view(request):
    raise RuntimeError('private-exception-data')


urlpatterns = [
    path('check-failure/', failing_view, name='journal_check_failure'),
    path('check-not-found/', lambda request: HttpResponseNotFound(), name='journal_check_404'),
    path('', include('config.urls')),
]


@override_settings(SECURE_SSL_REDIRECT=False, DEMO_MODE=False, ROOT_URLCONF=__name__)
class ErrorJournalTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser('journal-owner')
        self.client.force_login(self.owner)

    def test_real_http_error_saves_only_route_and_exception_type(self):
        client = Client(raise_request_exception=False)
        client.force_login(self.owner)
        with patch.object(logging.getLogger('django.request'), 'propagate', False):
            response = client.post(
                '/check-failure/?secret=private-query-data',
                {'password': 'private-body-data'},
            )
            self.assertEqual(response.status_code, 500)
            self.assertEqual(client.get('/check-not-found/').status_code, 404)
        entry = ErrorEntry.objects.get()
        self.assertEqual(entry.issue, ErrorEntry.Issue.HTTP)
        self.assertEqual(entry.location, '500 · journal_check_failure · RuntimeError')

    def test_resolution_and_recurrence(self):
        record_issue(ErrorEntry.Issue.MAIL_SEND)
        entry = ErrorEntry.objects.get()
        url = reverse('admin:journals_errorentry_changelist')
        self.assertContains(self.client.get(url), 'Не удалось отправить письмо')
        response = self.client.post(
            url,
            {'action': 'mark_resolved', '_selected_action': [entry.pk], 'index': 0},
        )
        self.assertEqual(response.status_code, 302)
        entry.refresh_from_db()
        self.assertEqual(entry.resolved_by, self.owner)
        first_seen = entry.first_seen
        record_issue(ErrorEntry.Issue.MAIL_SEND)
        entry.refresh_from_db()
        self.assertEqual(entry.first_seen, first_seen)
        self.assertEqual(entry.occurrences, 2)
        self.assertIsNone(entry.resolved_at)
        self.assertIsNone(entry.resolved_by)

    def test_moderator_cannot_resolve_or_read_errors(self):
        record_issue(ErrorEntry.Issue.BACKUP_CREATE)
        entry = ErrorEntry.objects.get()
        moderator = User.objects.create_user('journal-moderator')
        moderator.groups.add(Group.objects.get(name=MODERATOR_GROUP))
        self.client.force_login(moderator)
        url = reverse('admin:journals_errorentry_changelist')
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(
            self.client.post(
                url, {'action': 'mark_resolved', '_selected_action': entry.pk}
            ).status_code,
            403,
        )
        self.assertIsNone(ErrorEntry.objects.get(pk=entry.pk).resolved_at)

    def test_integration_errors_use_fixed_summaries_and_keep_original_result(self):
        with patch(
            'core.mail.EmailMessage.send', side_effect=smtplib.SMTPException('private-smtp')
        ):
            with self.assertRaises(smtplib.SMTPException):
                send_site_mail('private-subject', 'private-letter', ['private@example.com'])
        task = TsTask(type='grant_guild', status='failed', error='private-ts-query')
        apply_task_result(task)
        mail = ErrorEntry.objects.get(issue=ErrorEntry.Issue.MAIL_SEND)
        teamspeak = ErrorEntry.objects.get(issue=ErrorEntry.Issue.TEAMSPEAK_TASK)
        self.assertEqual(mail.location, '')
        self.assertEqual(teamspeak.location, 'Выдать группу гильдии')

    def test_unavailable_error_journal_does_not_hide_original_error(self):
        with patch(
            'journals.models.ErrorEntry.objects.get_or_create', side_effect=OperationalError
        ):
            with self.assertLogs('journals.errors', 'WARNING'):
                record_issue(ErrorEntry.Issue.BACKUP_CREATE)
        self.assertFalse(ErrorEntry.objects.exists())
