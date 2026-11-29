"""Запись сводок ошибок без копирования журналов сервера или данных запроса."""

import logging
import re

from django.db import DatabaseError, transaction
from django.db.models import F
from django.db.models.functions import Greatest
from django.utils import timezone

logger = logging.getLogger(__name__)
_ROUTE_NAME = re.compile(r'[a-zA-Z0-9_.:-]{1,160}')
_EXCEPTION_NAME = re.compile(r'[a-zA-Z_][a-zA-Z0-9_]{0,47}')

_SOURCES = {
    'http': 'site',
    'mail_send': 'mail',
    'captcha_network': 'captcha',
    'captcha_config': 'captcha',
    'backup_create': 'backup',
    'backup_upload': 'backup',
    'backup_rotate': 'backup',
    'teamspeak_task': 'teamspeak',
    'scheduler_tick': 'scheduler',
    'scheduler_auction': 'scheduler',
    'web_push_delivery': 'web_push',
}


def record_issue(issue, *, location=''):
    """Увеличить счётчик и вернуть повторившуюся ошибку к разбору.

    Args:
        issue: Код из ErrorEntry.Issue.
        location: Статическое имя маршрута или фиксированная метка операции.
            Не передавать URL запроса, пользовательский ввод или текст исключения.
    """
    from .models import ErrorEntry

    now = timezone.now()
    try:
        # Вложенная транзакция защищает вызывающую операцию от ошибки записи журнала.
        with transaction.atomic():
            entry, created = ErrorEntry.objects.get_or_create(
                issue=issue,
                location=location,
                defaults={'source': _SOURCES[issue], 'first_seen': now, 'last_seen': now},
            )
            if not created:
                ErrorEntry.objects.filter(pk=entry.pk).update(
                    occurrences=F('occurrences') + 1,
                    last_seen=Greatest('last_seen', now),
                    resolved_at=None,
                    resolved_by=None,
                )
    except DatabaseError:
        logger.warning('Не удалось записать сводку ошибки в журнал админ-панели')


class HttpErrorHandler(logging.Handler):
    """Принять событие Django только для HTTP 5xx и сохранить безопасную сводку."""

    def emit(self, record):
        from .models import ErrorEntry

        status = getattr(record, 'status_code', None)
        if not isinstance(status, int) or not 500 <= status < 600:
            return
        match = getattr(getattr(record, 'request', None), 'resolver_match', None)
        route = match.view_name if match else ''
        # Имя маршрута берётся из URLconf. Путь и параметры запроса не записываются.
        location = str(status)
        if route and _ROUTE_NAME.fullmatch(route):
            location += f' · {route[:100]}'
        if record.exc_info and record.exc_info[0]:
            exception_name = record.exc_info[0].__name__
            if _EXCEPTION_NAME.fullmatch(exception_name):
                location += f' · {exception_name}'
        record_issue(ErrorEntry.Issue.HTTP, location=location)
