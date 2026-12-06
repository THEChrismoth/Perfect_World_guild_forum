"""Отправка писем с настройками SMTP из админ-панели (Настройки сайта → Почта).

Если почта не настроена, письма печатаются в консоль (в Docker — в логи контейнера web):
так удобно при разработке.
"""

import smtplib

from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from journals.errors import record_issue
from journals.models import ErrorEntry

from .models import SiteSettings


def get_mail_connection(site_settings=None):
    """Выбрать настроенный SMTP или консольный backend при отсутствии почтовых настроек."""
    site_settings = site_settings or SiteSettings.load()
    if not site_settings.email_configured:
        return get_connection('django.core.mail.backends.console.EmailBackend')
    return get_connection(
        'django.core.mail.backends.smtp.EmailBackend',
        host=site_settings.email_host,
        port=site_settings.email_port,
        username=site_settings.email_host_user,
        password=site_settings.get_email_password(),
        use_tls=site_settings.email_security == 'tls',
        use_ssl=site_settings.email_security == 'ssl',
        timeout=20,
    )


def send_site_mail(subject, message, recipients, site_settings=None):
    """Отправить письмо через почтовое соединение сайта.

    Args:
        subject: Тема письма.
        message: Текст письма.
        recipients: Список адресов получателей.
        site_settings: Настройки сайта; по умолчанию загружаются из базы.

    Raises:
        smtplib.SMTPException: SMTP-сервер отклонил отправку или авторизацию.
        OSError: Почтовое соединение не удалось установить или использовать.
    """
    site_settings = site_settings or SiteSettings.load()
    from_email = site_settings.sender or settings.DEFAULT_FROM_EMAIL
    try:
        EmailMessage(
            subject=subject,
            body=message,
            from_email=from_email,
            to=recipients,
            connection=get_mail_connection(site_settings),
        ).send()
    except (smtplib.SMTPException, OSError):
        record_issue(ErrorEntry.Issue.MAIL_SEND)
        raise
