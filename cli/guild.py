#!/usr/bin/env python3
"""Управление сайтом гильдии на сервере: установка, запуск, обновление, логи, резервные копии.

Работает из любой папки — папку сайта находит по своему расположению.
Только стандартная библиотека и Python 3.8+, чтобы запускаться системным Python сервера.

Первая установка: install.sh в корне репозитория (он вызывает guild setup).
Установить команду guild в систему: sudo python3 cli/guild.py install
Список команд: guild help
"""

import argparse
import getpass
import hashlib
import tempfile
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path

# Настоящий путь к скрипту, даже если guild запущен через ссылку из /usr/local/bin.
SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parent.parent
ENV_FILE = ROOT / '.env'
# Данные незавершенной установки: по ним guild setup продолжает с места остановки.
SETUP_STATE = ROOT / '.guild-setup.json'
DEPLOYED_REVISION = ROOT / '.guild-deployed-revision'
LINK = Path('/usr/local/bin/guild')
LOG = Path('/var/log/guild-install.log')

TS_PORT = 9987
# Порты, которые открывают контейнеры caddy и teamspeak.
PORTS = {('tcp', 80), ('tcp', 443), ('udp', 443), ('udp', TS_PORT), ('tcp', 30033)}
# Публичные DNS: проверяем записи так, как их видит интернет, а не кеш сервера и /etc/hosts.
RESOLVERS = ('1.1.1.1', '8.8.8.8')
RESERVED_LOGINS = {'admin', 'administrator', 'root', 'guild'}

if sys.stdout.isatty():
    BOLD, GREEN, YELLOW, RED, RESET = '\033[1m', '\033[32m', '\033[33m', '\033[31m', '\033[0m'
else:
    BOLD = GREEN = YELLOW = RED = RESET = ''
OK, FAIL = f'{GREEN}✓{RESET}', f'{RED}✗{RESET}'


class GuildError(Exception):
    """Ошибка, после которой команда завершается с понятным сообщением."""


def info(message):
    """Напечатать шаг выполнения команды."""
    print(f'{GREEN}==>{RESET} {BOLD}{message}{RESET}', flush=True)


def warn(message):
    """Напечатать предупреждение в stderr."""
    sys.stdout.flush()  # Чтобы предупреждение не обогнало уже напечатанное
    print(f'{YELLOW}{message}{RESET}', file=sys.stderr, flush=True)


def run(*args, check=True, capture=False, input=None):
    """Запустить программу в папке сайта.

    Args:
        *args: Исполняемый файл и аргументы без промежуточной оболочки.
        check: Завершить guild с кодом дочернего процесса при его ошибке.
        capture: Вернуть вывод программы вместо печати в терминал.
        input: Текст, передаваемый программе на stdin.

    Returns:
        subprocess.CompletedProcess с кодом завершения и запрошенным выводом.

    Raises:
        SystemExit: Программа завершилась с ошибкой при check=True.
        OSError: Исполняемый файл недоступен или процесс не удалось запустить.
    """
    result = subprocess.run(
        args, cwd=ROOT, capture_output=capture, input=input, encoding='utf-8', errors='replace'
    )
    if check and result.returncode != 0:
        if capture and result.stderr:
            print(result.stderr, end='', file=sys.stderr)
        raise SystemExit(result.returncode)
    return result


def compose(*args, **kwargs):
    """Запустить docker compose с аргументами."""
    return run('docker', 'compose', *args, **kwargs)


def git(*args, **kwargs):
    """Запустить git в папке сайта."""
    return run('git', '-C', str(ROOT), *args, **kwargs)


def manage(*args, capture=False, check=True):
    """Запустить manage.py в контейнере web."""
    # Без терминала (например, из cron) docker compose exec нужно запускать с -T.
    tty = [] if sys.stdin.isatty() and not capture else ['-T']
    return compose('exec', *tty, 'web', 'python', 'manage.py', *args, capture=capture, check=check)


def version_string():
    """Вернуть версию сайта: тег релиза (или коммит) и дату."""
    version = git('describe', '--tags', '--always', check=False, capture=True).stdout.strip()
    date = git(
        'log', '-1', '--format=%cd', '--date=format:%d.%m.%Y', check=False, capture=True
    ).stdout.strip()
    return f'{version} от {date}' if version else 'неизвестна'


def read_env():
    """Вернуть значения из .env в виде словаря."""
    values = {}
    for line in ENV_FILE.read_text(encoding='utf-8').splitlines():
        key, sep, value = line.partition('=')
        if sep and not key.lstrip().startswith('#'):
            values[key.strip()] = value.strip()
    return values


def site_domains():
    """Вернуть домены сайта из DOMAIN в .env."""
    return [d.strip() for d in read_env().get('DOMAIN', '').split(',') if d.strip()]


def ensure_push_defaults():
    """Дополнить существующий .env настройками Web Push из установленной версии."""
    template = (ROOT / '.env.example').read_bytes()
    # При переходе на прежний релиз используем только параметры его шаблона.
    defaults = dict(
        re.findall(rb'^(WEB_PUSH_(?:ENABLED|SUBJECT))=([^\r\n]*)', template, re.MULTILINE)
    )
    if not defaults:
        return False
    original = ENV_FILE.read_bytes()
    defined = set(re.findall(rb'^[ \t]*(?:export[ \t]+)?(\w+)[ \t]*=', original, re.MULTILINE))
    missing = [key + b'=' + value for key, value in defaults.items() if key not in defined]
    if not missing:
        return False
    newline = b'\r\n' if b'\r\n' in original else b'\n'
    addition = b'' if not original or original.endswith(b'\n') else newline
    addition += newline.join(missing) + newline
    # При прерывании после записи .env следующему update нужно применить настройки.
    DEPLOYED_REVISION.unlink(missing_ok=True)
    with ENV_FILE.open('ab') as config:
        config.write(addition)
    info('Добавлены настройки Web Push в .env')
    return True


def docker_ready():
    """Проверить, что установлены Docker и docker compose."""
    return (
        bool(shutil.which('docker'))
        and run('docker', 'compose', 'version', check=False, capture=True).returncode == 0
    )


def require_setup():
    """Проверить, что установлен Docker и создан .env."""
    if not shutil.which('docker'):
        raise GuildError(
            'Docker не установлен. Установите сайт командой из README или: curl -fsSL https://get.docker.com | sh'
        )
    if not docker_ready():
        raise GuildError('Не найден docker compose. Обновите Docker.')
    if not ENV_FILE.exists():
        raise GuildError(f'Нет файла {ENV_FILE}. Запустите установку: sudo guild setup')


def require_root(command):
    """Проверить, что команда запущена от root."""
    if os.geteuid() != 0:
        raise GuildError(f'Команде нужны права root. Запустите: sudo python3 {SCRIPT} {command}')


def find_ts_key():
    """Вернуть ключ администратора TeamSpeak из логов бота или None."""
    if current_ts(read_env()) != 'builtin':
        return None
    lines = compose(
        'logs', '--no-log-prefix', 'tsbot', check=False, capture=True
    ).stdout.splitlines()
    # Бот печатает ключ строкой ниже заголовка (tsbot/tsbot/setup.py).
    keys = [
        lines[i + 1].strip()
        for i, line in enumerate(lines[:-1])
        if 'Ключ администратора TeamSpeak' in line
    ]
    return keys[-1] if keys else None


def ts_address():
    """Вернуть адрес TeamSpeak из настроек сайта."""
    result = manage('ts_address', capture=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else ''


# Обычные команды. Каждая получает разобранные аргументы argparse.


def cmd_start(args):
    """Запустить сайт с текущими настройками и при необходимости пересобрать образы."""
    ensure_push_defaults()
    if args.build:
        info('Собираю и запускаю сайт из текущих файлов')
        build_site()
    else:
        info('Запускаю сайт')
        compose('up', '-d')


def cmd_stop(args):
    """Остановить сайт."""
    info('Останавливаю сайт')
    compose('down')


def cmd_restart(args):
    """Перезапустить все сервисы или выбранные."""
    info(f'Перезапускаю {", ".join(args.services) or "все сервисы"}')
    compose('restart', *args.services)


def cmd_status(args):
    """Показать, какие сервисы запущены."""
    compose('ps')


def cmd_logs(args):
    """Показать логи в реальном времени."""
    compose('logs', '-f', f'--tail={args.tail}', *args.services, check=False)


def latest_release():
    """Скачать теги и возвращает последний релиз (vX.Y.Z) или None."""
    git('fetch', '--tags', '--force', '--quiet')
    tags = git('tag', '--list', 'v*', '--sort=-v:refname', capture=True).stdout.split()
    return tags[0] if tags else None


def head():
    """Вернуть хеш текущего коммита."""
    return git('rev-parse', 'HEAD', capture=True).stdout.strip()


def web_ready():
    """Проверить ответ страницы входа в запущенном контейнере после миграций."""
    probe = (
        "import http.client, sys\n"
        "conn = http.client.HTTPConnection('127.0.0.1', 8000, timeout=5)\n"
        "conn.request('GET', '/login/', headers={'Host': 'web', 'X-Forwarded-Proto': 'https'})\n"
        "sys.exit(0 if conn.getresponse().status == 200 else 1)"
    )
    result = compose('exec', '-T', 'web', 'python', '-c', probe, capture=True, check=False)
    return result.returncode == 0


def build_site(*options, revision=None, check=True):
    """Собрать и запустить сервисы, затем сохранить развёрнутую ревизию.

    Args:
        *options: Дополнительные аргументы для docker compose up.
        revision: Хеш выбранного коммита. По умолчанию берётся из рабочей копии Git.
        check: Завершить CLI при ошибке Compose. Установщик отключает это для повторной попытки.

    Returns:
        Результат запуска Docker Compose.
    """
    # Даже принудительная сборка той же ревизии может прерваться после замены части сервисов.
    DEPLOYED_REVISION.unlink(missing_ok=True)
    if revision is None and (ROOT / '.git').exists() and shutil.which('git'):
        # start --build также работает в папке с исходниками без истории Git.
        current = git('rev-parse', '--verify', 'HEAD', check=False, capture=True)
        if current.returncode == 0:
            revision = current.stdout.strip()
    result = compose('up', '-d', '--build', *options, check=check)
    if result.returncode != 0:
        return result
    if not wait('Ответ сайта после миграций', web_ready, 300):
        raise GuildError('Сайт не ответил за 5 минут. Проверьте журнал командой guild logs web.')
    if revision:
        DEPLOYED_REVISION.write_bytes(revision.encode('ascii') + b'\n')
    return result


TS_PROFILES = {'builtin': 'teamspeak', 'external': 'ts-external', 'off': ''}
TS_SERVICES = {'builtin': ('tsbot', 'teamspeak'), 'external': ('tsbot-external',)}
TS_NAMES = {'builtin': 'встроенный сервер', 'external': 'внешний TS3', 'off': 'отключено'}


def compose_profiles(env):
    """Получить профили Compose без кавычек и пробелов."""
    return [p.strip() for p in env.get('COMPOSE_PROFILES', '').strip('"\'').split(',') if p.strip()]


def current_ts(env):
    """Определить режим в том числе для установок до появления TS_MODE."""
    profiles = compose_profiles(env)
    return next((mode for mode, profile in TS_PROFILES.items() if profile and profile in profiles), 'off')


def choose_ts(args, current=None):
    """Запросить режим, сохранив настройки при обновлении без терминала."""
    preset = getattr(args, 'ts_mode', None)
    if not current and not preset and getattr(args, 'accept_ts_license', False):
        return 'builtin'
    if current and not preset and not sys.stdin.isatty():
        return None
    if current:
        label = TS_NAMES[current]
        if current == 'external':
            try:
                protocol = read_ts_config(read_env()).get('protocol', 'raw')
                label += ' / ' + {'voice': 'автономный бот', 'web': 'WebQuery', 'client': 'ClientQuery',
                                  'ssh': 'ServerQuery SSH', 'raw': 'ServerQuery Raw'}[protocol]
            except (GuildError, OSError, ValueError, KeyError):
                warn('Не удалось определить способ подключения. Выберите 2 для перенастройки.')
        info(f'TeamSpeak сейчас: {label}. Enter — сохранить настройки.')
    if preset:
        return preset
    choices = dict(zip('123', TS_NAMES))
    answer = ask(
        'TeamSpeak: 1 — поднять контейнер TS3, 2 — удалённый сервер, 3 — отключить',
        default='0' if current else '1',
        validate=lambda x: None if x in choices or (current and x == '0') else 'Выберите 1, 2 или 3',
    )
    return choices.get(answer)


def probe_voice(command, config):
    """Дождаться выдачи прав, сохраняя голосовое подключение внутри контейнера."""
    with subprocess.Popen(
        [*command, '--interactive'], cwd=ROOT, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, encoding='utf-8',
    ) as process:
        with process.stdin as requests:
            requests.write(json.dumps(config) + '\n')
            requests.flush()
            for line in process.stdout:
                result = json.loads(line)
                if 'select' in result:
                    select_ts_options(config, result['select'])
                    reply = {k: config[k] for k in ('channels', 'parent', 'sgid') if k in config}
                elif 'permission_error' in result:
                    info('Бот подключён к TeamSpeak и остаётся онлайн.')
                    info(f"Ник бота: {config['nickname']}  UID: {result['bot_uid']}")
                    warn(result['permission_error'])
                    reply = {}
                    if 'paths' in result:
                        for cid in result['missing']:
                            print(f"  {cid} — {' / '.join(result['paths'][cid])}")
                        if confirm('Изменить выбор каналов явки?', False):
                            config['channels'] = select_ts_channels(result['paths'])
                            reply['channels'] = config['channels']
                    else:
                        input('Выдайте боту права в TS3 и нажмите Enter для повторной проверки (Ctrl+C — отмена). ')
                else:
                    if process.wait() == 0:
                        return result
                    break
                requests.write(json.dumps(reply) + '\n')
                requests.flush()
    raise GuildError('Не удалось завершить проверку подключения автономного бота')


def probe_ts(config):
    """Проверить подключение из Docker, передав пароль через stdin."""
    if config.get('protocol') in ('ssh', 'voice'):
        image = external_image()
        options = []
    else:
        image = 'python:3.13-alpine'
        options = ['-v', f'{ROOT / "tsbot"}:/app:ro', '-w', '/app']
    command = ['docker', 'run', '--rm', '-i', *options, image, 'python', '-B', '-m', 'tsbot.external']
    if config.get('protocol') == 'voice' and not config.get('action') and sys.stdin.isatty():
        return probe_voice(command, config)
    result = run(*command, input=json.dumps(config), capture=True, check=False)
    if result.returncode:
        raise GuildError(result.stderr.strip() or 'Ошибка проверки TeamSpeak')
    return json.loads(result.stdout)


@lru_cache(maxsize=1)
def external_image():
    """Собрать образ внешнего бота один раз за сеанс настройки."""
    info('Подготавливаю контейнер для проверки подключения')
    return run('docker', 'build', '-q', '--target', 'external', './tsbot',
               capture=True).stdout.strip().splitlines()[-1]


def select_server(config):
    """Выбрать доступный сервер по номеру или голосовому порту."""
    servers = probe_ts(dict(config, action='list'))['servers']
    if not servers:
        warn('Список серверов недоступен или пуст. Используйте голосовой порт.')
        return {'voice_port': int(ask('Голосовой порт TS3', default='9987', validate=validate_port))}
    for index, server in enumerate(servers, 1):
        print(f"  {index}. {server['name']} — порт {server['port']}, "
              f"онлайн {server['online']}/{server['limit']}")
    index = 1
    if len(servers) > 1:
        index = int(ask('Номер сервера', validate=lambda x: None
                        if x in {str(i) for i in range(1, len(servers) + 1)}
                        else 'Выберите номер из списка'))
    selected = servers[index - 1]
    info(f"Выбран сервер {selected['name']} (ID {selected['id']})")
    return {'sid': selected['id']}


def read_ts_config(env):
    filename = env.get('TS_CONFIG_FILE', '')
    if not re.fullmatch(r'ts-[a-f0-9]{24}\.json', filename):
        raise GuildError('Некорректный TS_CONFIG_FILE в .env')
    return json.loads((ROOT / 'secrets' / filename).read_text(encoding='utf-8'))


def check_voice_bot(service):
    """Проверить свежесть связи без второго подключения с тем же ником."""
    result = compose('exec', '-T', service, 'python', '-c',
                     'import os,time; exit(int(time.time()-os.stat("/tmp/voice-online").st_mtime>15))',
                     capture=True, check=False)
    if result.returncode:
        raise GuildError(f'Нет свежего подтверждения связи. Проверьте guild logs {service}')
    info('Автономный бот на связи с сервером и сайтом. Права записи проверяются при выполнении задач.')


def cmd_ts_check(args):
    """Проверить подключение TeamSpeak без изменения настроек и очереди задач."""
    env = read_env()
    mode = current_ts(env)
    info(f'TeamSpeak: {TS_NAMES[mode]}')
    if mode == 'off':
        return
    if mode == 'external':
        config = read_ts_config(env)
        info(f"Протокол: {config.get('protocol', 'raw')}, порт {config['port']}")
        if config.get('protocol') == 'voice':
            return check_voice_bot('tsbot-external')
        data = probe_ts(config)
        if data.get('warning'):
            warn(data['warning'])
        if config.get('protocol') == 'client' and (config['manage'] or config.get('rooms')):
            warn('Проверены команды и чтение данных. Права записи проверяются при выполнении задач.')
        info(f"Каналы явки: {', '.join(config['channels'])}")
        if config.get('sgid'):
            info(f"Группа: {data['groups'][config['sgid']]}")
    else:
        # Для локальных тестов Compose может заменить только бота у встроенного сервера.
        if compose('exec', '-T', 'tsbot', 'test', '-f', '/tmp/voice-online', capture=True, check=False).returncode == 0:
            return check_voice_bot('tsbot')
        result = compose('exec', '-T', 'tsbot', 'python', '-m', 'tsbot.external',
                         '--builtin', capture=True, check=False)
        if result.returncode:
            raise GuildError(result.stderr.strip() or 'Не удалось проверить встроенный сервер')
        data = json.loads(result.stdout)
    info(f"TeamSpeak доступен. Каналов: {len(data['paths'])}")
    for name, value in data.get('rights', {}).items():
        print(f'  {name} = {value}')


def voice_identity(host, port):
    """Сохранить отдельную идентичность для каждого голосового адреса между настройками."""
    directory = ROOT / 'secrets'
    directory.mkdir(mode=0o700, exist_ok=True)
    key = hashlib.sha256(f'{host.lower()}:{port}'.encode()).hexdigest()
    path = directory / f'voice-{key}.key'
    if not path.exists():
        identity = probe_ts({'protocol': 'voice', 'action': 'identity'})['identity']
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                       'w', encoding='utf-8') as file:
            file.write(identity)
    return path.read_text(encoding='utf-8')


def parse_voice_address(address):
    """Разобрать имя TS3, домен или IP с необязательным голосовым портом."""
    if len(address) > 200:
        raise ValueError('Адрес слишком длинный')
    port = None
    if address.startswith('['):
        match = re.fullmatch(r'\[([^\]]+)\](?::(.*))?', address)
        if not match:
            raise ValueError('Для IPv6 с портом используйте [адрес]:порт')
        host, port = match.groups()
        ipaddress.IPv6Address(host)
    elif address.count(':') > 1:
        host = address
        ipaddress.IPv6Address(host)
    else:
        host, sep, suffix = address.partition(':')
        port = suffix if sep else None
        if not re.fullmatch(r'[\w-]+(?:\.[\w-]+)*\.?', host) or host.startswith('-'):
            raise ValueError('Укажите имя TeamSpeak, домен или IP без ссылки')
        if re.fullmatch(r'[0-9.]+', host) and '.' in host:
            ipaddress.IPv4Address(host)
    if port is not None and validate_port(port):
        raise ValueError('Укажите порт от 1 до 65535 после двоеточия')
    return host, int(port) if port else TS_PORT, port is not None


def validate_voice_address(address):
    """Проверить адрес до запроса пароля."""
    try:
        parse_voice_address(address)
    except ipaddress.AddressValueError:
        return 'Проверьте IP. Для IPv6 с портом используйте [адрес]:порт'
    except ValueError as error:
        return str(error)


def external_ts():
    """Запросить параметры и проверить выбранные объекты на внешнем сервере."""
    if not sys.stdin.isatty():
        raise GuildError('Для настройки внешнего TS3 нужен терминал')
    methods = {'1': 'ssh', '2': 'raw', '3': 'web', '4': 'client', '5': 'voice'}
    print('  1 — ServerQuery по SSH (логин и пароль)\n'
          '  2 — ServerQuery Raw (логин и пароль)\n'
          '  3 — WebQuery (API-ключ сервера)\n'
          '  4 — ClientQuery (плагин обычного клиента TS3)\n'
          '  5 — автономный бот в Docker (голосовой порт TS3, без ClientQuery)')
    choice = ask('Подключение бота', default='1',
                 validate=lambda x: None if x in methods else 'Выберите способ от 1 до 5')
    protocol = methods[choice]
    default = {'ssh': '10022', 'raw': '10011', 'web': '10443', 'client': '25639'}.get(protocol)
    if protocol == 'client':
        info('Оставьте в клиенте TS3 одну вкладку с нужным сервером. Включите ClientQuery, '
             'подпишитесь на каналы и укажите адрес плагина, доступный из Docker.')
    if protocol in ('raw', 'client'):
        warn('Соединение без шифрования. Используйте закрытую сеть или защищённый туннель.')
    if protocol == 'web':
        tls = not confirm('Использовать HTTP без шифрования вместо HTTPS? Только для защищённой сети', False)
        if not tls:
            warn('HTTP передаёт ключ открытым текстом. Используйте только в защищённой сети.')
            default = '10080'
    if protocol == 'voice':
        address = ask('Адрес TS3 (имя, домен или IP, порт необязателен, например ts.example.org:9999)',
                      validate=validate_voice_address)
        host, port, direct = parse_voice_address(address)
    else:
        host = ask('Хост подключения бота', validate=lambda x: None
                   if re.fullmatch(r'[\w:][\w.:-]*', x) else 'Укажите имя хоста или IP без порта')
        port = int(ask('Порт подключения бота', default=default, validate=validate_port))
    config = {'host': host, 'port': port, 'protocol': protocol}
    if protocol == 'web':
        config['tls'] = tls
    if protocol == 'ssh':
        key = probe_ts(dict(config, action='key'))
        info(f"Отпечаток SSH: {key['fingerprint']}")
        if not confirm('Отпечаток совпадает с полученным от администратора TS3?', False):
            raise GuildError('Ключ SSH не подтверждён')
        config['ssh_key'] = key['key']
    if protocol == 'voice':
        config['direct'] = direct
        if not direct and '.' not in host and ':' not in host and host.lower() != 'localhost':
            info('Короткое имя будет проверено через myTeamSpeak. Для локального хоста укажите порт.')
            config['nickname_lookup'] = True
        config['nickname'] = ask('Ник автономного бота', default='ClanerBot')
        config['voice_password'] = getpass.getpass('Пароль сервера TS3 (ввод скрыт, Enter — без пароля): ')
        config['identity'] = voice_identity(host, port)
    elif protocol in ('web', 'client'):
        source = 'WebQuery сервера' if protocol == 'web' else 'плагина ClientQuery'
        config['api_key'] = getpass.getpass(f'API-ключ {source}: ').strip()
        if not re.fullmatch(r'[!-~]+', config['api_key']):
            raise GuildError('Нужен API-ключ без пробелов и управляющих символов')
    else:
        config['login'] = ask('Логин ServerQuery', validate=lambda x: None if x else 'Укажите логин')
        config['password'] = getpass.getpass('Пароль ServerQuery: ')
        if not config['password']:
            raise GuildError('Нужен пароль ServerQuery')
    if protocol not in ('client', 'voice'):
        config.update(select_server(config))
    config['manage'] = confirm('Разрешить выдачу и отзыв группы?', False)
    config['rooms'] = confirm('Разрешить создание и удаление личных комнат?', False)
    if protocol in ('client', 'voice') and (config['manage'] or config['rooms']):
        warn('Выдайте права отдельной учётной записи бота. Фактические права записи '
             'можно проверить только при выполнении задач.')
    data = probe_ts(config)
    if protocol != 'voice':
        select_ts_options(config, data)
        probe_ts(config)
    return config


def select_ts_channels(paths):
    """Выбрать каналы явки из списка доступных путей."""
    for cid, path in paths.items():
        print(f"  {cid} — {' / '.join(path)}")
    selected = ask('ID каналов явки с подканалами через запятую',
                   validate=lambda x: None if all(i.strip() in paths for i in x.split(','))
                   else 'Выберите ID из списка')
    return [i.strip() for i in selected.split(',')]


def select_ts_options(config, data):
    """Записать выбранные каналы и группу для окончательной проверки."""
    if data.get('warning'):
        warn(data['warning'])
    config['server_uid'] = data['server_uid']
    if config['protocol'] == 'voice':
        info(f"UID автономного бота: {data['bot_uid']}. Выдайте ему права подписки на каналы и личных сообщений.")
    paths = data['paths']
    if not paths or (config['manage'] or config['rooms']) and not data['groups']:
        raise GuildError('Нет доступных каналов или групп')
    config['channels'] = select_ts_channels(paths)
    if config['rooms']:
        config['parent'] = ask('ID раздела личных комнат',
                               validate=lambda x: None if x in paths else 'Нет такого канала')
    if config['manage'] or config['rooms']:
        warn('Выбирайте только группу участников без административных прав.')
        for sgid, name in data['groups'].items():
            print(f'  {sgid} — {name}')
        question = 'ID группы для выдачи участникам' if config['manage'] else 'ID группы для прав входа в комнаты'
        config['sgid'] = ask(question,
                             validate=lambda x: None if x in data['groups'] else 'Нет такой группы')


def validate_port(value):
    if not re.fullmatch('[0-9]{1,5}', value) or not 1 <= int(value) <= 65535:
        return 'Укажите число от 1 до 65535'


def ts_values(mode, env):
    """Подготовить профиль Compose и отдельные настройки бота."""
    profiles = [p for p in compose_profiles(env) if p not in TS_PROFILES.values()]
    if TS_PROFILES[mode]:
        profiles.append(TS_PROFILES[mode])
    values = {
        'COMPOSE_PROFILES': ','.join(profiles), 'TS_MODE': mode,
        'TS_MANAGE': '1' if mode == 'builtin' else '0', 'TS_SERVER_KEY': mode,
        'TS_ROOMS': '1' if mode == 'builtin' else '0',
        'TS_CONFIG_FILE': '', 'TS_VOICE_ADDRESS': '',
        'TSBOT_API_TOKEN': secrets.token_hex(32) if mode != 'off' else '',
    }
    if mode == 'builtin':
        values['TS3SERVER_LICENSE'] = 'accept'
        if not env.get('TS3_SERVERADMIN_PASSWORD'):
            values['TS3_SERVERADMIN_PASSWORD'] = secrets.token_hex(16)
    elif mode == 'external':
        config = external_ts()
        public_address = None
        if config.get('protocol') == 'voice':
            public_address = config['host']
            if config.get('direct'):
                if ':' in public_address:
                    public_address = f'[{public_address}]'
                public_address += f":{config['port']}"
        values['TS_VOICE_ADDRESS'] = ask(
            'Адрес для игроков', default=public_address,
            validate=lambda x: None if re.fullmatch(r'[\w.\-:\[\]]{1,200}', x) else 'Проверьте адрес',
        )
        values['TS_SERVER_KEY'] = hashlib.sha256(config['server_uid'].encode()).hexdigest()
        values['TS_MANAGE'] = str(int(config['manage']))
        values['TS_ROOMS'] = str(int(config.get('rooms', config['manage'])))
        filename = f'ts-{secrets.token_hex(12)}.json'
        directory = ROOT / 'secrets'
        directory.mkdir(mode=0o700, exist_ok=True)
        with os.fdopen(os.open(directory / filename, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                       'w', encoding='utf-8') as file:
            json.dump(config, file)
        values['TS_CONFIG_FILE'] = filename
    return values


def replace_env(content):
    """Атомарно заменить настройки установки."""
    with tempfile.NamedTemporaryFile(dir=ROOT, prefix='.env.', delete=False) as file:
        file.write(content)
    os.replace(file.name, ENV_FILE)


def switch_ts(mode, revision):
    """Применить режим и убрать прежние сервисы после проверки нового."""
    original = ENV_FILE.read_bytes()
    env = read_env()
    old = current_ts(env)
    if mode == 'builtin':
        ask_ts_license(env.get('TS3SERVER_LICENSE') == 'accept')
    values = ts_values(mode, env)
    lines = [line for line in original.decode().splitlines()
             if re.sub(r'^\s*(export\s+)?', '', line).partition('=')[0].strip() not in values]
    lines.extend(f'{key}={value}' for key, value in values.items())
    DEPLOYED_REVISION.unlink(missing_ok=True)
    replace_env(('\n'.join(lines) + '\n').encode())
    try:
        build_site(revision=revision)
        require_ts_ready(mode)
    except (SystemExit, Exception, KeyboardInterrupt):
        replace_env(original)
        DEPLOYED_REVISION.unlink(missing_ok=True)
        warn('Не удалось переключить TeamSpeak. Восстанавливаю прежний режим.')
        restored = compose('up', '-d', check=False)
        if mode != old and mode != 'off':
            remove_ts(mode)
        if restored.returncode:
            raise GuildError('Восстановлен .env, но прежние сервисы не запустились. Проверьте guild status.')
        require_ts_ready(old)
        if values['TS_CONFIG_FILE']:
            (ROOT / 'secrets' / values['TS_CONFIG_FILE']).unlink(missing_ok=True)
        info(f'Восстановлен прежний режим TeamSpeak — {TS_NAMES[old]}')
        raise
    for previous in inactive_ts_modes(mode):
        remove_ts(previous)
    info(f'TeamSpeak — {TS_NAMES[mode]}. Настройки применены.')
    filename = env.get('TS_CONFIG_FILE', '')
    if re.fullmatch(r'ts-[a-f0-9]{24}\.json', filename):
        (ROOT / 'secrets' / filename).unlink(missing_ok=True)


def remove_ts(mode):
    """Удалить только контейнеры выбранного профиля, оставив том TeamSpeak."""
    services = TS_SERVICES[mode]
    result = compose('--profile', TS_PROFILES[mode], 'rm', '-sf', *services, check=False)
    if result.returncode or ts_services().intersection(services):
        raise GuildError(f'Не удалось убрать контейнеры {", ".join(services)}. Повторите guild update.')


def ts_services():
    """Найти контейнеры текущего проекта, включая остановленные и неактивные профили."""
    result = compose('--profile', 'teamspeak', '--profile', 'ts-external', 'ps', '--all',
                     '--format', '{{.Service}}', capture=True)
    return set(result.stdout.split())


def inactive_ts_modes(mode):
    """Найти лишние контейнеры по именам сервисов в текущем проекте."""
    services = ts_services()
    return [key for key, names in TS_SERVICES.items() if key != mode and services.intersection(names)]


def require_ts_ready(mode):
    """Сверить режим сайта и дождаться нового авторизованного опроса от выбранного бота."""
    expected = read_env().get('TS_SERVER_KEY', mode)
    probe = (
        "import os,sys; "
        "sys.exit((os.getenv('TS_MODE','builtin'),os.getenv('TS_SERVER_KEY','builtin')) != tuple(sys.argv[1:]))"
    )
    if compose('exec', '-T', 'web', 'python', '-c', probe, mode, expected,
               capture=True, check=False).returncode:
        raise GuildError('Не удалось подтвердить режим TeamSpeak и сервер в контейнере web.')
    if mode == 'off':
        return
    service = TS_SERVICES[mode][0]
    first = None

    def ready():
        nonlocal first
        result = compose('exec', '-T', service, 'python', '-c',
                         'import os; print(os.stat("/tmp/connected").st_mtime_ns)',
                         capture=True, check=False)
        if result.returncode or not result.stdout.strip().isdigit():
            return False
        stamp = int(result.stdout)
        if first is None:
            first = stamp
        return stamp > first

    if not wait('Связь бота с TeamSpeak и сайтом', ready, 120):
        logs = compose('logs', '--tail', '30', service, capture=True, check=False)
        if 'Сайт ответил 403' in logs.stdout:
            raise GuildError(f'Сайт отклонил авторизацию {service} (HTTP 403). Проверьте токен бота.')
        raise GuildError(f'Бот {service} не подтвердил связь с сайтом и TeamSpeak за 2 минуты.')


def ts_mode_matches(env, mode):
    """Сверить режим с активными профилями TeamSpeak."""
    active = set(compose_profiles(env)).intersection(TS_PROFILES.values())
    return env.get('TS_MODE', mode) == mode and active == ({TS_PROFILES[mode]} if mode != 'off' else set())


def reconcile_ts():
    """Убрать оставшиеся после прерванного переключения контейнеры только при рабочем режиме."""
    if not ENV_FILE.exists():
        return
    env = read_env()
    mode = current_ts(env)
    if not env.get('TS_MODE'):
        return
    if not ts_mode_matches(env, mode):
        raise GuildError('Режим TeamSpeak и профили Compose расходятся. Выберите режим в guild update.')
    stale = inactive_ts_modes(mode)
    if stale:
        warn('Обнаружены контейнеры прежнего режима TeamSpeak. Проверяю действующее подключение.')
        require_ts_ready(mode)
        for previous in stale:
            remove_ts(previous)


def cmd_update(args):
    """Обновить сайт до последнего релиза (или до master с --dev) и запустить сервисы."""
    if git('diff', '--quiet', 'HEAD', '--', check=False).returncode != 0:
        warn(
            'В папке сайта есть изменённые файлы — если они мешают обновлению, git сообщит об этом.'
        )

    before = head()
    info('Проверяю обновления')
    release = None if args.dev else latest_release()

    if args.dev or release is None:
        if release is None and not args.dev:
            warn('Релизов пока нет — обновляю до текущей версии master.')
        if git('symbolic-ref', '--quiet', 'HEAD', check=False, capture=True).returncode != 0:
            git('checkout', '--quiet', 'master')
        if git('pull', '--ff-only', check=False).returncode != 0:
            raise GuildError(
                f'Не удалось скачать обновления. Если вы меняли файлы сайта, отложите изменения: git -C {ROOT} stash'
            )
    else:
        target = git('rev-parse', f'{release}^{{commit}}', capture=True).stdout.strip()
        newer = git('merge-base', '--is-ancestor', target, before, check=False).returncode == 0
        if target != before and newer:
            info(
                f'У вас версия новее последнего релиза {release}. Обновить её из master: guild update --dev'
            )
        elif target != before:
            if git('checkout', '--quiet', '--detach', release, check=False).returncode != 0:
                raise GuildError(
                    f'Не удалось перейти на {release}. Если вы меняли файлы сайта, отложите изменения: git -C {ROOT} stash'
                )

    after = head()
    ensure_push_defaults()
    mode = None
    if getattr(args, 'ts_mode', None) or (sys.stdin.isatty() and ENV_FILE.exists()):
        env = read_env()
        current = current_ts(env)
        mode = choose_ts(args, current)
        if mode == current and mode != 'external' and ts_mode_matches(env, current):
            mode = None
    try:
        deployed = DEPLOYED_REVISION.read_bytes().strip()
    except FileNotFoundError:
        deployed = None
    if not mode and before == after and not args.force and deployed == after.encode('ascii'):
        reconcile_ts()
        info(
            f'Установлена последняя версия ({version_string()}). Пересобрать всё равно: guild update --force'
        )
        return

    if before != after:
        print(f'\n{BOLD}Что нового:{RESET}')
        git('log', '--format=  - %s', f'{before}..{after}')
        print()

    info('Собираю и перезапускаю сайт')
    if mode:
        switch_ts(mode, after)
    else:
        build_site('--remove-orphans', revision=after)
        reconcile_ts()
    info('Удаляю старые образы')
    run('docker', 'image', 'prune', '-f', check=False, capture=True)
    info(f'Готово, версия {version_string()}')


def cmd_backup(args):
    """Сделать резервную копию сейчас."""
    info('Делаю резервную копию')
    manage('backup_now')


def cmd_restore(args):
    """Показать список копий или восстанавливает выбранную."""
    options = []
    if args.from_yandex:
        options.append('--from-yandex')
    if args.no_media:
        options.append('--no-media')
    manage('restore_backup', *([args.file] if args.file else []), *options)
    # Без файла команда только показывает список копий.
    if args.file:
        info('Перезапускаю сайт')
        compose('restart', 'web', 'scheduler')


def cmd_admin(args):
    """Добавить администратора сайта."""
    manage('createsuperuser')


def cmd_manage(args):
    """Запустить любую команду Django."""
    if not args.command:
        raise GuildError('Укажите команду Django, например: guild manage check_auctions')
    manage(*args.command)


def cmd_shell(args):
    """Открыть консоль Django."""
    manage('shell')


def cmd_ts_key(args):
    """Показать ключ администратора TeamSpeak из логов бота."""
    if current_ts(read_env()) != 'builtin':
        info('Ключ администратора доступен только для встроенного сервера.')
        return
    key = find_ts_key()
    if not key:
        warn(
            'Ключа нет в логах бота: администратор TeamSpeak уже назначен или бот ещё не запускался. Логи: guild logs tsbot'
        )
        return
    print(
        'Ключ администратора TeamSpeak — введите его в клиенте: Права → Использовать ключ привилегий'
    )
    print(f'    {key}')


def cmd_info(args):
    """Показать адреса сайта и TeamSpeak и ключ TeamSpeak, если он ещё не использован."""
    domains = site_domains()
    site = f'https://{domains[0]}' if domains else '(DOMAIN не задан в .env)'
    print(f'{BOLD}Сайт гильдии{RESET}, версия {version_string()}, папка {ROOT}\n')
    print(f'  Сайт:               {site}')
    print(f'  Админ-панель:       {site}/admin/')
    mode = current_ts(read_env())
    print(f'  TeamSpeak:          {TS_NAMES[mode]}')
    if mode != 'off':
        print(f'  Адрес TeamSpeak:    {ts_address() or "(сайт не запущен)"}')
    key = find_ts_key()
    if key:
        print(f'  Ключ TeamSpeak:     {key}  (Права → Использовать ключ привилегий)')
    print(f'  Пароль шифрования копий — BACKUP_ENCRYPTION_PASSWORD в {ENV_FILE}')


def cmd_version(args):
    """Показать установленную версию."""
    print(f'Версия: {version_string()}')


def cmd_install(args):
    """Создать ссылку /usr/local/bin/guild на этот скрипт."""
    if not os.access(LINK.parent, os.W_OK):
        raise GuildError(
            f'Нет прав на запись в {LINK.parent}. Запустите: sudo python3 {SCRIPT} install'
        )
    SCRIPT.chmod(SCRIPT.stat().st_mode | 0o111)
    if LINK.is_symlink() or LINK.exists():
        LINK.unlink()
    LINK.symlink_to(SCRIPT)
    info('Команда guild установлена. Список команд: guild help')


def cmd_uninstall(args):
    """Удалить ссылку /usr/local/bin/guild, если она указывает на этот скрипт."""
    if not LINK.is_symlink() or LINK.resolve() != SCRIPT:
        raise GuildError(f'Команда guild из этой папки не установлена в {LINK}')
    if not os.access(LINK.parent, os.W_OK):
        raise GuildError(f'Нет прав на запись в {LINK.parent}. Запустите: sudo guild uninstall')
    LINK.unlink()
    info(
        f'Команда guild удалена. Сайт продолжает работать, управлять им можно через python3 {SCRIPT}'
    )


# Установка: guild setup. Сначала все проверки и вопросы, потом долгие шаги.


def ask(question, default=None, preset=None, option='', validate=None):
    """Запросить значение у пользователя.

    Args:
        question: Текст вопроса.
        default: Значение по Enter или при отсутствии терминала.
        preset: Готовое значение из командной строки, пропускающее вопрос.
        option: Имя параметра командной строки для подсказки.
        validate: Функция проверки, возвращающая текст ошибки или None.

    Returns:
        Подтверждённое значение из preset, default или пользовательского ввода.

    Raises:
        GuildError: Готовое значение некорректно или обязательный ввод недоступен.
    """
    if preset is not None:
        error = validate(preset) if validate else None
        if error:
            raise GuildError(f'{option}: {error}')
        return preset
    if not sys.stdin.isatty():
        if default is not None:
            return default
        raise GuildError(f'Нет терминала для вопроса «{question}» — укажите {option}')
    while True:
        suffix = f' [{default}]' if default else ''
        value = input(f'{question}{suffix}: ').strip() or (default or '')
        error = validate(value) if validate else None
        if not error:
            return value
        print(f'  {FAIL} {error}')


def confirm(question, assume_yes):
    """Задать вопрос да/нет. При --yes отвечает «да», без терминала — «нет»."""
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        return False
    return input(f'{question} [y/N]: ').strip().lower() in ('y', 'yes', 'д', 'да')


DOMAIN_RE = re.compile(r'^(?=.{1,253}$)((?!-)[a-z0-9-]{1,63}(?<!-)\.)+[a-z0-9-]{2,63}$')


def to_ascii(domain):
    """Перевести домен в нижний регистр и punycode: гильдия.рф -> xn--....xn--p1ai."""
    domain = domain.strip().lower().rstrip('.')
    try:
        return domain.encode('idna').decode('ascii')
    except UnicodeError:
        return domain


def split_domains(value):
    """Разбить список доменов через запятую и переводит их в punycode."""
    return [to_ascii(d) for d in value.split(',') if d.strip()]


def validate_domain(value):
    """Проверить имя домена."""
    if DOMAIN_RE.match(to_ascii(value)):
        return None
    return f'«{value}» не похоже на домен, пример: myguild.ru'


def validate_domains(value):
    """Проверить список доменов через запятую."""
    domains = [d for d in value.split(',') if d.strip()]
    if not domains:
        return 'Укажите домен, например: myguild.ru'
    for domain in domains:
        error = validate_domain(domain)
        if error:
            return error
    return None


def validate_login(value):
    """Проверить логин администратора."""
    if value.lower() in RESERVED_LOGINS:
        return f'Логин «{value}» слишком очевиден — его подбирают первым. Выберите другой'
    if not re.match(r'^[\w.@+-]{3,150}$', value):
        return 'Логин — от 3 символов: буквы, цифры и . @ + - _'
    return None


def public_ip(version):
    """Определить внешний IP сервера через публичный сервис или возвращает None."""
    urls = {
        4: ('https://api.ipify.org', 'https://ipv4.icanhazip.com'),
        6: ('https://api6.ipify.org', 'https://ipv6.icanhazip.com'),
    }[version]
    for url in urls:
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                address = ipaddress.ip_address(response.read().decode().strip())
        except (OSError, ValueError):
            continue
        if address.version == version:
            return str(address)
    return None


def dig(record_type, name):
    """Вернуть строки ответа публичного DNS или None, если dig недоступен."""
    if not shutil.which('dig'):
        return None
    for resolver in RESOLVERS:
        result = run(
            'dig',
            '+short',
            '+time=3',
            '+tries=1',
            record_type,
            name,
            f'@{resolver}',
            check=False,
            capture=True,
        )
        if result.returncode == 0:
            return [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return None


def resolve(name):
    """Вернуть IPv4- и IPv6-адреса домена."""
    found = {4: set(), 6: set()}
    for version, record_type in ((4, 'A'), (6, 'AAAA')):
        lines = dig(record_type, name)
        if lines is None:
            break
        for line in lines:
            try:
                address = ipaddress.ip_address(line)
            except ValueError:
                continue  # CNAME в ответе
            if address.version == version:
                found[version].add(str(address))
    else:
        return found

    # Без dig — через системный резолвер.
    try:
        for family, *_, sockaddr in socket.getaddrinfo(name, None):
            found[4 if family == socket.AF_INET else 6].add(sockaddr[0])
    except socket.gaierror:
        pass
    return found


def domain_problems(name, ip4, ip6, voice):
    """Вернуть список проблем DNS для домена (пустой, если всё в порядке)."""
    found = resolve(name)
    problems = []
    if not found[4]:
        problems.append(f'{name}: нет A-записи')
    elif ip4 and ip4 not in found[4]:
        hint = (
            'для этой записи в Cloudflare включите режим «DNS only» (серое облако) — через прокси голос не работает'
            if voice
            else 'если домен за прокси Cloudflare, это нормально — выберите «продолжить»'
        )
        problems.append(
            f'{name} указывает на {", ".join(sorted(found[4]))}, а IP этого сервера {ip4}: {hint}'
        )
    if found[6] and (not ip6 or ip6 not in found[6]):
        problems.append(
            f'{name}: AAAA-запись {", ".join(sorted(found[6]))} ведёт не на этот сервер — удалите её, '
            f'иначе часть посетителей не попадёт на сайт, а сертификат не выдадут'
        )
    return problems


def srv_ok(domain, ts_domain):
    """Проверить SRV-запись _ts3._udp. Возвращает None, если проверить нечем."""
    lines = dig('SRV', f'_ts3._udp.{domain}')
    if lines is None:
        return None
    for line in lines:
        parts = line.split()
        if (
            len(parts) == 4
            and parts[2] == str(TS_PORT)
            and parts[3].rstrip('.').lower() == ts_domain.lower()
        ):
            return True
    return False


def print_dns_records(domains, ts_domain, ip4):
    """Напечатать записи DNS, которые нужно создать у регистратора."""
    ip = ip4 or '<IP сервера>'
    rows = [('A', name, ip, '') for name in domains]
    if ts_domain and ts_domain not in domains:
        rows.append(('A', ts_domain, ip, 'для TeamSpeak, без прокси Cloudflare'))
        rows.append(
            (
                'SRV',
                f'_ts3._udp.{domains[0]}',
                f'0 5 {TS_PORT} {ts_domain}',
                f'необязательно: игроки смогут вводить {domains[0]}',
            )
        )
    print(
        f'\n{BOLD}Записи DNS у регистратора домена{RESET} (подробнее — docs/GUIDE.md, «DNS для TeamSpeak»):'
    )
    width = max(len(row[1]) for row in rows)
    for kind, name, value, note in rows:
        print(f'  {kind:<4} {name:<{width}}  {value}' + (f'   — {note}' if note else ''))
    print()


def check_dns(domains, ts_domain, assume_yes):
    """Проверить DNS, пока записи не станут верными или пользователь не решит продолжить.

    Возвращает пару: настроена ли SRV-запись TeamSpeak и верны ли записи сайта и TeamSpeak.
    """
    info('Определяю IP сервера')
    ip4, ip6 = public_ip(4), public_ip(6)
    if ip4:
        print(f'  IP сервера: {ip4}' + (f', IPv6: {ip6}' if ip6 else ''))
    else:
        warn('Не удалось определить внешний IP сервера — сверьте записи DNS сами.')
    print_dns_records(domains, ts_domain, ip4)

    while True:
        info('Проверяю DNS')
        problems = []
        for name in dict.fromkeys(domains + ([ts_domain] if ts_domain else [])):
            found = domain_problems(name, ip4, ip6, voice=name == ts_domain)
            print(f'  {FAIL if found else OK} {name}')
            problems += found
        for problem in problems:
            print(f'    {YELLOW}{problem}{RESET}')

        srv = srv_ok(domains[0], ts_domain) if ts_domain and ts_domain not in domains else None
        if srv is not None:
            print(
                f'  {OK if srv else "-"} SRV _ts3._udp.{domains[0]}'
                + ('' if srv else ' не настроена (необязательно)')
            )

        if not problems:
            return bool(srv), True
        if assume_yes:
            warn('Продолжаю с ошибками DNS (--yes). Сайт откроется, когда записи обновятся.')
            return bool(srv), False
        if not sys.stdin.isatty():
            raise GuildError(
                'Записи DNS не готовы. Исправьте их или добавьте --yes, чтобы продолжить всё равно.'
            )
        print('\nDNS обновляется от нескольких минут до нескольких часов.')
        answer = (
            input('Enter — проверить снова, c — продолжить всё равно, q — выйти: ').strip().lower()
        )
        if answer == 'q':
            raise GuildError(
                'Установка прервана. Когда записи DNS обновятся, запустите её снова: sudo guild setup'
            )
        if answer == 'c':
            return bool(srv), False


def busy_ports(builtin=True):
    """Вернуть строки о занятых портах, которые нужны сайту и TeamSpeak."""
    result = run('ss', '-Htulnp', check=False, capture=True)
    ports = PORTS if builtin else PORTS - {("udp", TS_PORT), ("tcp", 30033)}
    busy = []
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        port = parts[4].rpartition(':')[2]
        if port.isdigit() and (parts[0], int(port)) in ports:
            program = re.search(r'\("([^"]+)"', line)
            busy.append(
                f'{parts[0]} {port} — {program.group(1) if program else "неизвестная программа"}'
            )
    return sorted(set(busy))


def daemon_ready():
    """Проверить, что служба Docker запущена."""
    return run('docker', 'info', check=False, capture=True).returncode == 0


def ensure_docker():
    """Установить Docker, если его нет, и проверяет, что служба запущена."""
    if not docker_ready():
        info(f'Устанавливаю Docker — это займёт пару минут (лог: {LOG})')
        # needrestart после apt перезапускает systemd-resolved, и следующая загрузка падает без DNS.
        env = dict(os.environ, NEEDRESTART_SUSPEND='1', DEBIAN_FRONTEND='noninteractive')
        with open(LOG, 'a', encoding='utf-8') as log:
            result = subprocess.run(
                ['sh', '-c', 'curl -fsSL https://get.docker.com | sh'],
                stdout=log,
                stderr=subprocess.STDOUT,
                env=env,
            )
        if result.returncode != 0 or not docker_ready():
            raise GuildError(f'Не удалось установить Docker, подробности в {LOG}')
    if not daemon_ready():
        run('systemctl', 'enable', '--now', 'docker', check=False, capture=True)
    if not daemon_ready():
        raise GuildError(
            'Docker установлен, но не запущен. Посмотрите причину: systemctl status docker'
        )


def ask_ts_license(accepted):
    """Запросить согласие с лицензией TeamSpeak."""
    if accepted:
        return
    if not sys.stdin.isatty():
        raise GuildError(
            'Для установки без вопросов подтвердите лицензию TeamSpeak: --accept-ts-license'
        )
    print(
        f'\n{BOLD}TeamSpeak 3{RESET} — бесплатный для некоммерческого использования, но со своей лицензией.'
    )
    while True:
        answer = (
            input(
                'Принимаете лицензию TeamSpeak? y — да, v — прочитать (сначала установится Docker), n — нет: '
            )
            .strip()
            .lower()
        )
        if answer in ('y', 'yes', 'д', 'да'):
            return
        if answer in ('n', 'no', 'н', 'нет'):
            raise GuildError('Без согласия с лицензией TeamSpeak установка невозможна.')
        if answer == 'v':
            ensure_docker()
            subprocess.run(
                ['docker', 'run', '--rm', '-e', 'TS3SERVER_LICENSE=view', 'teamspeak:3.13']
            )


def write_env(values):
    """Создать .env из .env.example с подставленными значениями и правами 600."""
    lines = []
    for line in (ROOT / '.env.example').read_text(encoding='utf-8').splitlines():
        key = line.partition('=')[0].strip()
        if not line.lstrip().startswith('#') and key in values:
            line = f'{key}={values[key]}'
        lines.append(line)
    fd = os.open(ENV_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as file:
        file.write('\n'.join(lines) + '\n')


def wait(description, check, timeout):
    """Ждать, пока check() вернет истину, не дольше timeout секунд. Возвращает результат check()."""
    print(f'  {description} (до {timeout // 60} мин)...', end='', flush=True)
    deadline = time.monotonic() + timeout
    while True:
        result = check()
        if result or time.monotonic() > deadline:
            print(f' {OK}' if result else f' {FAIL}')
            return result
        print('.', end='', flush=True)
        time.sleep(5)


# Скрипт выполняется внутри контейнера web. Пароль передается через stdin, а не в аргументах,
# чтобы не попасть в список процессов. Если установка прервалась после создания администратора,
# его пароль никто не видел — при продолжении он задается заново.
CREATE_ADMIN = """
import json, os, sys
import django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()
from django.contrib.auth.models import User
data = json.load(sys.stdin)
user = User.objects.filter(username=data['username']).first()
if user is None:
    User.objects.create_superuser(data['username'], '', data['password'])
elif user.is_superuser:
    user.set_password(data['password'])
    user.save(update_fields=['password'])
else:
    sys.exit('Пользователь с таким логином уже есть и не является администратором')
"""


def site_responds(domain):
    """Проверить, что сайт открывается по HTTPS с действительным сертификатом."""
    try:
        with urllib.request.urlopen(f'https://{domain}/', timeout=10):
            return True
    except urllib.error.HTTPError:
        return True  # Сайт ответил, сертификат в порядке
    except OSError:
        return False


def setup_existing(args):
    """Обработать установку на уже настроенном сайте без перегенерации параметров."""
    print(f'{BOLD}Сайт уже установлен{RESET} в {ROOT}, версия {version_string()}.')
    print('Обновление сохраняет заданные параметры и добавляет в .env недостающие.\n')
    if not sys.stdin.isatty():
        cmd_info(args)
        return
    answer = input('i — данные для входа, u — обновить, Enter — выйти: ').strip().lower()
    if answer == 'i':
        cmd_info(args)
    elif answer == 'u':
        cmd_update(argparse.Namespace(dev=False, force=False, ts_mode=None))


def cmd_setup(args):
    """Выполнить первую установку с вопросами, проверками, настройкой и запуском сайта."""
    require_root('setup')
    if ENV_FILE.exists():
        ensure_docker()
        if SETUP_STATE.exists():
            info('Продолжаю незавершённую установку')
            finish_setup(json.loads(SETUP_STATE.read_text(encoding='utf-8')))
        else:
            setup_existing(args)
        return

    print(f'{BOLD}Установка сайта гильдии{RESET}, версия {version_string()}\n')

    mode = choose_ts(args)
    builtin = mode == 'builtin'
    if shutil.which('ss'):
        busy = busy_ports(builtin)
        if busy:
            warn('Заняты порты, необходимые для установки:')
            for line in busy:
                warn(f'  {line}')
            warn(
                'Остановите или удалите эти программы (например, nginx или apache2), иначе сайт не запустится.'
            )
            if not confirm('Продолжить всё равно?', args.yes):
                raise GuildError('Установка прервана.')

    domains_text = ask(
        'Домен сайта (несколько — через запятую)',
        preset=args.domain,
        option='--domain',
        validate=validate_domains,
    )
    domains = split_domains(domains_text)
    ts_domain = to_ascii(
        ask(
            'Домен TeamSpeak',
            default=f'ts.{domains[0]}',
            preset=args.ts_domain,
            option='--ts-domain',
            validate=validate_domain,
        )
    ) if builtin else None
    srv, dns_ok = check_dns(domains, ts_domain, args.yes)

    login = ask(
        'Логин администратора сайта',
        default='guildmaster',
        preset=args.admin,
        option='--admin',
        validate=validate_login,
    )
    if builtin:
        ask_ts_license(args.accept_ts_license)

    ensure_docker()
    values = ts_values(mode, {})
    if mode == 'external':
        ts_domain = values['TS_VOICE_ADDRESS']

    info('Создаю настройки (.env)')
    state = {
        'domain': domains[0],
        'ts_domain': ts_domain,
        'srv': srv,
        'dns_ok': dns_ok,
        'login': login,
    }
    SETUP_STATE.write_text(json.dumps(state), encoding='utf-8')
    write_env(
        {
            'DOMAIN': ', '.join(domains),
            'DJANGO_SECRET_KEY': secrets.token_urlsafe(50),
            'POSTGRES_PASSWORD': secrets.token_hex(24),
            'BACKUP_ENCRYPTION_PASSWORD': secrets.token_urlsafe(24),
            **values,
        }
    )
    cmd_install(args)
    finish_setup(state)


def finish_setup(state):
    """Запустить сайт, создает администратора и печатает данные для входа.

    Если шаг не удался, повторный guild setup продолжит отсюда: .env уже создан,
    а данные установки лежат в SETUP_STATE.
    """
    domain, ts_domain, srv, login = (
        state['domain'],
        state['ts_domain'],
        state['srv'],
        state['login'],
    )
    resume = 'Исправьте причину и продолжите установку: sudo guild setup'

    ensure_push_defaults()
    info('Собираю и запускаю сайт — первый запуск занимает несколько минут')
    # Повторяем: на свежем сервере скачивание образов может сорваться из-за секундного сбоя сети.
    for attempt in range(3):
        if build_site(check=False).returncode == 0:
            break
        if attempt < 2:
            warn('Не получилось, пробую ещё раз через 10 секунд')
            time.sleep(10)
    else:
        raise GuildError(f'Не удалось запустить сайт. {resume}')

    info('Жду готовности')
    if not wait(
        'База данных и миграции',
        lambda: manage('migrate', '--check', capture=True, check=False).returncode == 0,
        300,
    ):
        raise GuildError(
            f'Сайт не запустился за 5 минут. Посмотрите логи: guild logs web. {resume}'
        )
    mode = current_ts(read_env())
    if mode == 'external':
        require_ts_ready(mode)
    password = secrets.token_urlsafe(18)
    result = compose(
        'exec',
        '-T',
        'web',
        'python',
        '-c',
        CREATE_ADMIN,
        check=False,
        capture=True,
        input=json.dumps({'username': login, 'password': password}),
    )
    if result.returncode != 0:
        raise GuildError(f'Не удалось создать администратора: {result.stderr.strip()}. {resume}')
    if mode == 'builtin':
        manage('ts_address', ts_domain, capture=True)
    SETUP_STATE.unlink()

    ts_key = wait('Сервер TeamSpeak и бот', find_ts_key, 180) if mode == 'builtin' else None
    # Пока домен не указывает на сервер, сертификат не выдадут — ждать незачем.
    https = state.get('dns_ok', True) and wait(
        'HTTPS-сертификат', lambda: site_responds(domain), 120
    )
    backup_password = read_env().get('BACKUP_ENCRYPTION_PASSWORD', '')

    print(f'\n{GREEN}{BOLD}Сайт установлен!{RESET}\n')
    print(f'  Сайт:                {BOLD}https://{domain}{RESET}')
    print(f'  Админ-панель:        https://{domain}/admin/')
    print(f'  Логин:               {BOLD}{login}{RESET}')
    print(f'  Пароль:              {BOLD}{password}{RESET}')
    if ts_domain:
        print(
            f'  Адрес TeamSpeak:     {BOLD}{ts_domain}{RESET}'
            + (f' (или просто {domain} — настроена SRV-запись)' if srv else '')
        )
    if ts_key:
        print(f'  Ключ TeamSpeak:      {BOLD}{ts_key}{RESET}')
        print(
            '                       в клиенте: Права → Использовать ключ привилегий — вы станете администратором'
        )
    elif mode == 'builtin':
        print('  Ключ TeamSpeak:      бот ещё запускается — посмотрите позже: guild ts-key')
    print(f'\n  {YELLOW}{BOLD}Пароль шифрования резервных копий: {backup_password}{RESET}')
    print(
        f'  {YELLOW}Сохраните его в менеджере паролей вне сервера: без него копии не восстановить.{RESET}'
    )
    print(
        f'  {YELLOW}Пароль администратора больше нигде не показывается — сохраните его и смените после входа.{RESET}'
    )
    if not https:
        print(
            '\n  Сайт пока не открывается по HTTPS: сертификат выдадут сами, когда записи DNS начнут указывать'
        )
        print('  на этот сервер. Если через пару часов не откроется — guild logs caddy')
    print(
        '\n  Откройте в файрволе хостинга порты 80, 443 (TCP) и 9987 (UDP), 30033 (TCP) для TeamSpeak.'
        if mode == 'builtin' else '\n  Откройте порты 80 и 443 для сайта.'
    )
    print(
        '  Управление сайтом: guild (меню) или guild help. Данные для входа (без паролей): guild info'
    )


# Пункты меню: команда и подпись.
MENU = [
    ('status', 'Что запущено'),
    ('info', 'Адреса и ключ TeamSpeak'),
    ('start', 'Запустить'),
    ('stop', 'Остановить'),
    ('restart', 'Перезапустить'),
    ('update', 'Обновить'),
    ('logs', 'Логи'),
    ('backup', 'Сделать резервную копию'),
    ('restore', 'Список резервных копий'),
    ('version', 'Версия'),
]


def cmd_menu(args):
    """Показать меню с номерами команд и выполняет выбранную."""
    print(f'{BOLD}Сайт гильдии{RESET} — версия {version_string()}\n')
    for number, (_, title) in enumerate(MENU, start=1):
        print(f'  {number:2}. {title}')
    print('   0. Выход\n')

    choice = input('Выберите пункт: ').strip()
    if choice in ('', '0'):
        return
    if not choice.isdigit() or not 1 <= int(choice) <= len(MENU):
        raise GuildError(f'Нет такого пункта: {choice}')
    dispatch([MENU[int(choice) - 1][0]])


def build_parser():
    """Описать команды и их аргументы."""
    parser = argparse.ArgumentParser(
        prog='guild',
        description=f'Управление сайтом гильдии (папка сайта: {ROOT}). Без команды — меню.',
        epilog='Данные (база, картинки, копии) хранятся в томах Docker и не удаляются при stop, restart и update.',
    )
    commands = parser.add_subparsers(dest='name', metavar='команда', title='команды')

    def add(name, handler, help_text, aliases=()):
        sub = commands.add_parser(
            name, help=help_text, description=help_text, aliases=list(aliases)
        )
        sub.set_defaults(handler=handler)
        return sub

    add('start', cmd_start, 'запустить сайт или применить изменения .env').add_argument(
        '--build', action='store_true', help='пересобрать образы из текущих файлов перед запуском'
    )
    add('stop', cmd_stop, 'остановить сайт')
    add('restart', cmd_restart, 'перезапустить всё или выбранные сервисы').add_argument(
        'services',
        nargs='*',
        metavar='сервис',
        help='web, scheduler, push, caddy, db, teamspeak, tsbot, tsbot-external',
    )
    add('status', cmd_status, 'что запущено', aliases=['ps'])
    add('info', cmd_info, 'адреса сайта и TeamSpeak, ключ TeamSpeak')
    logs = add('logs', cmd_logs, 'логи в реальном времени (Ctrl+C — выход)')
    logs.add_argument('services', nargs='*', metavar='сервис', help='по умолчанию — все сервисы')
    logs.add_argument(
        '-n', '--tail', type=int, default=200, help='сколько последних строк показать (200)'
    )
    update = add('update', cmd_update, 'обновить до последнего релиза и перезапустить')
    update.add_argument(
        '--force', action='store_true', help='пересобрать, даже если обновлений нет'
    )
    update.add_argument(
        '--dev', action='store_true', help='обновить до текущей версии master, а не до релиза'
    )

    add('backup', cmd_backup, 'сделать резервную копию сейчас')
    restore = add('restore', cmd_restore, 'без файла — список копий, с файлом — восстановить')
    restore.add_argument(
        'file', nargs='?', metavar='файл', help='например backup-20261019-040000-42.tar.gz.gpg'
    )
    restore.add_argument('--from-yandex', action='store_true', help='скачать копию с Яндекс Диска')
    restore.add_argument('--no-media', action='store_true', help='восстановить только базу')
    add('admin', cmd_admin, 'добавить администратора сайта')

    add('ts-check', cmd_ts_check, 'проверить подключение и права TeamSpeak')
    add('ts-key', cmd_ts_key, 'ключ администратора TeamSpeak')

    add('manage', cmd_manage, 'любая команда Django: guild manage check_auctions').add_argument(
        'command', nargs=argparse.REMAINDER, metavar='команда'
    )
    add('shell', cmd_shell, 'консоль Django')
    add('version', cmd_version, 'установленная версия')

    setup = add(
        'setup', cmd_setup, 'первая установка: DNS, Docker, настройки и запуск (нужен sudo)'
    )
    for command in (setup, update):
        command.add_argument('--ts-mode', choices=TS_NAMES, help='режим TeamSpeak')
    setup.add_argument('--domain', help='домен сайта, несколько — через запятую')
    setup.add_argument('--ts-domain', help='домен TeamSpeak (по умолчанию ts.<домен сайта>)')
    setup.add_argument('--admin', help='логин администратора сайта')
    setup.add_argument(
        '--accept-ts-license', action='store_true', help='принять лицензию TeamSpeak'
    )
    setup.add_argument(
        '--yes', action='store_true', help='не останавливаться на ошибках DNS и занятых портах'
    )
    add('install', cmd_install, 'установить команду guild в систему (нужен sudo)')
    add('uninstall', cmd_uninstall, 'удалить команду guild из системы')
    add('menu', cmd_menu, 'меню с выбором команды')
    return parser


# Команды, которым не нужны готовые Docker и .env.
NO_SETUP = {cmd_setup, cmd_install, cmd_uninstall, cmd_version}


def dispatch(argv):
    """Разобрать аргументы и выполняет команду."""
    args = build_parser().parse_args(argv)
    handler = getattr(args, 'handler', cmd_menu)
    if handler not in NO_SETUP:
        require_setup()
    handler(args)


def main():
    # Построчный вывод: иначе при выводе в файл или pipe сообщения перемешиваются со stderr.
    sys.stdout.reconfigure(line_buffering=True)
    # Без readline Backspace в терминале стирает один байт, а не букву: после стертой русской
    # буквы во вводе остается половина символа. readline стирает буквы целиком, а битые байты
    # заменяются на «�» — проверка ответа их не пропустит и вопрос повторится.
    try:
        import readline  # noqa: F401
    except ImportError:
        pass
    sys.stdin.reconfigure(errors='replace')
    try:
        dispatch(sys.argv[1:])
    except GuildError as error:
        print(f'{RED}Ошибка:{RESET} {error}', file=sys.stderr)
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        print()
        sys.exit(130)


if __name__ == '__main__':
    main()
