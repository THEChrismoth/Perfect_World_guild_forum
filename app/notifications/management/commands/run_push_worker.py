import signal
from threading import Event

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections

from notifications.push_delivery import BATCH_SIZE, process_push_deliveries
from notifications.push_settings import get_push_config


POLL_SECONDS = 5


class Command(BaseCommand):
    help = 'Доставлять поставленные в очередь браузерные пуши.'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true', help='Обработать одну порцию очереди.')

    def handle(self, *args, **options):
        """Дожидаться новых записей, пока контейнер планировщика запущен."""
        stopping = Event()
        if not options['once']:
            signal.signal(signal.SIGTERM, lambda *_: stopping.set())
            signal.signal(signal.SIGINT, lambda *_: stopping.set())
        database_failed = False

        while not stopping.is_set():
            claimed = 0
            config = get_push_config()
            if config is not None:
                close_old_connections()
                try:
                    claimed = process_push_deliveries(config, should_stop=stopping.is_set)
                    database_failed = False
                except DatabaseError:
                    if options['once']:
                        raise CommandError('Очередь пуш-уведомлений недоступна.') from None
                    if not database_failed:
                        self.stderr.write('Очередь пуш-уведомлений недоступна. Повторю попытку.')
                    database_failed = True
            if options['once']:
                return
            if claimed < BATCH_SIZE:
                stopping.wait(POLL_SECONDS)
