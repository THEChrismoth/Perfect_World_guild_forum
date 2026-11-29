"""Проверять настройки Web Push и данные подписок браузеров."""

import base64
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

PUSH_ENDPOINT_HOSTS = frozenset({'fcm.googleapis.com', 'updates.push.services.mozilla.com'})
APPLE_PUSH_SUFFIX = '.push.apple.com'
PUSH_ENDPOINT_LENGTH = 2048
VALID_KEY = re.compile(r'[A-Za-z0-9_-]+')
VALID_HOST = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]+|xn--[a-z0-9-]+)')


@dataclass(frozen=True)
class PushConfig:
    """Хранить контакт VAPID и пару ключей для одной установки."""

    public_key: str
    private_key: str = field(repr=False)
    subject: str


def encode_push_key(value):
    """Закодировать байты ключа в base64url без дополнения."""
    return base64.urlsafe_b64encode(value).decode('ascii').rstrip('=')


def _decode_key(value, size):
    expected_length = (size * 8 + 5) // 6
    if (
        not isinstance(value, str)
        or len(value) != expected_length
        or not VALID_KEY.fullmatch(value)
    ):
        raise ValueError
    decoded = base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))
    if encode_push_key(decoded) != value:
        raise ValueError
    return decoded


def valid_subscription_keys(p256dh, auth):
    """Проверить открытый ключ P-256 и 16-байтовый секрет подписки."""
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), _decode_key(p256dh, 65))
        _decode_key(auth, 16)
    except ValueError:
        return False
    return True


def valid_push_endpoint(endpoint):
    """Разрешить только HTTPS-адреса известных служб доставки браузеров."""
    if (
        not isinstance(endpoint, str)
        or len(endpoint) > PUSH_ENDPOINT_LENGTH
        or not endpoint.startswith('https://')
        or not re.fullmatch(r'[!-~]+', endpoint)
        or '\\' in endpoint
        or '#' in endpoint
    ):
        return False
    try:
        parsed = urlsplit(endpoint)
    except ValueError:
        return False
    # Разрешённый адрес — только домен провайдера, без пользователя и номера порта.
    host = parsed.netloc
    if not parsed.path or parsed.path == '/':
        return False
    if not VALID_HOST.fullmatch(host):
        return False
    return host in PUSH_ENDPOINT_HOSTS or host.endswith(APPLE_PUSH_SUFFIX)


def valid_push_subject(subject):
    """Проверить, что VAPID содержит контактный email или домен HTTPS."""
    if subject.startswith('mailto:'):
        try:
            validate_email(subject.removeprefix('mailto:'))
        except ValidationError:
            return False
        return True
    return subject.startswith('https://') and bool(
        VALID_HOST.fullmatch(subject.removeprefix('https://').removesuffix('/'))
    )


def get_push_subject():
    """Выбрать контакт VAPID из настройки или разрешённых доменов установки."""
    subject = settings.PUSH_SUBJECT
    if subject and subject != 'auto':
        return subject.removesuffix('/') if valid_push_subject(subject) else ''
    local = not settings.ALLOWED_HOSTS and settings.DEBUG
    for host in settings.ALLOWED_HOSTS:
        if host in ('localhost', '127.0.0.1', '[::1]', '::1'):
            local = True
        else:
            try:
                domain = host.strip('.').lower().encode('idna').decode('ascii')
            except UnicodeError:
                continue
            if VALID_HOST.fullmatch(domain):
                return f'https://{domain}'
    return 'mailto:postmaster@localhost' if local else ''


def get_push_config():
    """Вернуть проверенные настройки для включённого Web Push либо None."""
    if not settings.PUSH_ENABLED or settings.DEMO_MODE:
        return None
    subject = get_push_subject()
    if not subject:
        return None

    try:
        with Path(settings.PUSH_KEY_FILE).open('r', encoding='ascii') as key_file:
            private_key = key_file.read(128).strip()
        key_number = int.from_bytes(_decode_key(private_key, 32), 'big')
        key = ec.derive_private_key(key_number, ec.SECP256R1())
    except (OSError, ValueError):
        return None

    public_key = key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return PushConfig(encode_push_key(public_key), private_key, subject)
