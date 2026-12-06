"""Подготовить отдельный ключ VAPID для этой установки."""

import os
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ec
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from notifications.models import PushSubscription
from notifications.push_settings import encode_push_key, get_push_config, get_push_subject


class Command(BaseCommand):
    help = 'Создаёт постоянный ключ Web Push без вывода секрета, если доставка включена'

    def handle(self, *args, **options):
        if not settings.PUSH_ENABLED or settings.DEMO_MODE:
            return
        if not get_push_subject():
            raise CommandError('Укажите контакт Web Push в WEB_PUSH_SUBJECT (mailto: или HTTPS).')

        target = Path(settings.PUSH_KEY_FILE)
        try:
            if not target.exists():
                if PushSubscription.objects.exists():
                    raise CommandError(
                        'Восстановите прежний ключ Web Push для существующих подписок.'
                    )
                if self._create_key(target):
                    self.stdout.write(
                        'Создан ключ Web Push. Сохраните его отдельно от базы данных.'
                    )
        except OSError:
            raise CommandError('Не удалось записать файл ключа Web Push.') from None
        if get_push_config() is None:
            raise CommandError('Не удалось прочитать действительный ключ Web Push.')

    @staticmethod
    def _create_key(target):
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        private_number = ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value
        secret = encode_push_key(private_number.to_bytes(32, 'big'))
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output:
            staged = Path(output.name)
        try:
            staged.write_text(secret + '\n', encoding='ascii')
            # Ссылка публикует готовый ключ атомарно и сохраняет ключ при параллельном старте.
            os.link(staged, target)
        except FileExistsError:
            return False
        finally:
            staged.unlink(missing_ok=True)
        return True
