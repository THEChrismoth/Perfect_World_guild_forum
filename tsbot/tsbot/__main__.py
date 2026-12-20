"""Запуск бота: python -m tsbot [run|setup].

run   — настроить сервер по channels.json и работать с сайтом (по умолчанию)
setup — только настроить сервер и выйти
"""

import json
import os
import signal
import sys
from functools import partial
from pathlib import Path

from .bot import Bot
from .external import login
from .query import QueryError, connect
from .setup import Setup, load_config
from .site_api import SiteApi


def log(message):
    print(message, flush=True)


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else 'run'
    if mode == 'run':
        Path('/tmp/connected').unlink(missing_ok=True)
    if path := os.getenv('TS_EXTERNAL_CONFIG'):
        config = json.loads(Path(path).read_text(encoding='utf-8'))
        connect_query = partial(login, config)
        query = connect_query()
        run_bot(connect_query, query, config, config, '/tmp')
        return

    password = os.environ.get('TS3_SERVERADMIN_PASSWORD', '')
    if not password:
        raise SystemExit('Не задан TS3_SERVERADMIN_PASSWORD в .env')
    config = load_config(os.environ.get('CHANNELS_CONFIG', '/app/channels.json'))

    connect_query = partial(
        connect,
        os.environ.get('TS3_HOST', 'teamspeak'),
        int(os.environ.get('TS3_QUERY_PORT', '10011')),
        password,
        os.environ.get('BOT_NICKNAME', 'Бот гильдии'),
        log=log,
    )
    try:
        query = connect_query()
    except QueryError as error:
        raise SystemExit(
            f'Не удалось войти в ServerQuery: {error}. Проверьте TS3_SERVERADMIN_PASSWORD'
        )

    ts_data_dir = Path(os.environ.get('TS3_DATA_DIR', '/ts3data'))
    guild = Setup(query, config, log=log).run(ts_data_dir / 'guild-group.json')
    if mode == 'setup':
        query.close()
        return

    run_bot(connect_query, query, config, guild, ts_data_dir)


def run_bot(connect_query, query, config, guild, ts_data_dir):
    token = os.environ.get('TSBOT_API_TOKEN', '')
    if not token:
        log(
            'TSBOT_API_TOKEN не задан — бот только настроил комнаты. Чтобы связать TeamSpeak с сайтом, '
            'задайте TSBOT_API_TOKEN в .env и выполните docker compose up -d'
        )
        query.close()
        return

    bot = Bot(
        connect_query,
        SiteApi(os.environ.get('SITE_URL', 'http://web:8000'), token),
        config,
        guild=guild,
        ts_data_dir=ts_data_dir,
        log=log,
    )
    bot.query = query
    log('Бот запущен: жду задач от сайта')
    if config.get('protocol') == 'voice':
        def stop(signum, frame):
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, stop)
    try:
        bot.run_forever()
    finally:
        if bot.query is not None:
            bot.query.close()


if __name__ == '__main__':
    main()
