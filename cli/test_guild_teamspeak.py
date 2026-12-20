import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from cli import guild


external_ts = guild.external_ts
require_ts_ready = guild.require_ts_ready


class TeamSpeakTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.env = root / '.env'
        self.original = b'COMPOSE_PROFILES=extra,teamspeak\nTS3_SERVERADMIN_PASSWORD=old\n'
        self.env.write_bytes(self.original)
        mocks = patch.multiple(
            guild, ROOT=root, ENV_FILE=self.env, DEPLOYED_REVISION=root / 'revision',
            compose=Mock(return_value=Mock(returncode=0, stdout='')), build_site=Mock(), require_ts_ready=Mock(),
            external_ts=Mock(return_value={'server_uid': 'uid', 'manage': False}),
        )
        mocks.start()
        self.addCleanup(mocks.stop)

    def test_voice_interactive_pipe(self):
        script = """
import json, sys
assert json.loads(sys.stdin.readline())['nickname'] == 'Bot'
print(json.dumps(dict(permission_error='2568', bot_uid='uid')), flush=True)
line = sys.stdin.readline()
if line and json.loads(line) == {}:
    print(json.dumps(dict(server_uid='server')))
"""
        command = [guild.sys.executable, '-c', script]
        config = dict(nickname='Bot', voice_password='secret')
        with patch('builtins.input', return_value='') as prompt, patch('builtins.print') as output:
            self.assertEqual(guild.probe_voice(command, config), {'server_uid': 'server'})
            prompt.assert_called_once()
            self.assertIn('uid', str(output.call_args_list))
            self.assertNotIn('secret', str(output.call_args_list))
        with patch('builtins.input', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            guild.probe_voice(command, config)

    def test_voice_reselect_in_one_session(self):
        script = """
import runpy, sys
from unittest.mock import Mock, patch
sys.path.insert(0, sys.argv[1])
from tsbot.voice import VoiceQuery
q = VoiceQuery.__new__(VoiceQuery)
q.identity = 'server'
q.info = {'uid': 'bot'}
q.online_clients = Mock()
q.close = Mock()
q.command = Mock(side_effect=lambda cmd: [] if cmd == 'subscribe' else [
    dict(cid='1', pid='0', channel_name='Lobby'),
    dict(cid='2', pid='0', channel_name='Party'),
    dict(cid='3', pid='2', channel_name='Child')])
q.exchange = lambda data: [dict(cid=i, channel_flag_are_subscribed='1' if i=='1' else '0')
                           for i in data['ids']]
with patch('tsbot.voice.VoiceQuery', return_value=q) as login:
    runpy.run_module('tsbot.external', run_name='__main__')
    login.assert_called_once()
    q.close.assert_called_once()
"""
        command = [guild.sys.executable, '-c', script, str(Path(__file__).resolve().parents[1] / 'tsbot')]
        config = dict(protocol='voice', nickname='Bot', manage=False, rooms=False)
        with patch.object(guild.sys.stdin, 'isatty', return_value=True), patch(
            'builtins.input', side_effect=['2', 'y', '1']
        ), patch('builtins.print') as output:
            guild.probe_voice(command, config)
        self.assertEqual(config['channels'], ['1'])
        self.assertEqual(config['server_uid'], 'server')
        self.assertEqual(str(output.call_args_list).count('3 — Party / Child'), 3)

    def test_default_and_unattended(self):
        args = argparse.Namespace(ts_mode=None)
        with patch.object(guild.sys.stdin, 'isatty', return_value=False), patch('builtins.input') as ask:
            self.assertIsNone(guild.choose_ts(args, 'external'))
            self.assertEqual(guild.choose_ts(args), 'builtin')
            ask.assert_not_called()
        with patch.object(guild.sys.stdin, 'isatty', return_value=True), patch('builtins.input', return_value=''):
            self.assertIsNone(guild.choose_ts(args, 'external'))
        self.assertEqual(self.env.read_bytes(), self.original)

    def test_switch_awaits_bot_before_removal(self):
        guild.require_ts_ready.side_effect = lambda mode: guild.compose.assert_not_called()
        guild.compose.side_effect = [Mock(stdout='web tsbot teamspeak tsbot-external'),
                                     Mock(returncode=0), Mock(stdout='web tsbot-external')]
        with patch.object(guild, 'ask', return_value='voice.example.org'):
            guild.switch_ts('external', 'new')
        values = guild.read_env()
        self.assertEqual(values['COMPOSE_PROFILES'], 'extra,ts-external')
        self.assertEqual(values['TS_MANAGE'], '0')
        self.assertEqual(values['TS3_SERVERADMIN_PASSWORD'], 'old')
        guild.require_ts_ready.assert_called_once_with('external')
        guild.compose.assert_any_call(
            '--profile', 'teamspeak', 'rm', '-sf', 'tsbot', 'teamspeak', check=False
        )

    def test_failed_switch_preserves_server_and_env(self):
        guild.require_ts_ready.side_effect = [guild.GuildError('timeout'), None]
        with patch.object(guild, 'ask', return_value='voice.example.org'), self.assertRaises(guild.GuildError):
            guild.switch_ts('external', 'new')
        self.assertEqual(self.env.read_bytes(), self.original)
        self.assertEqual(guild.require_ts_ready.call_args_list, [call('external'), call('builtin')])
        self.assertEqual(guild.compose.call_args_list[:2], [
            call('up', '-d', check=False),
            call('--profile', 'ts-external', 'rm', '-sf', 'tsbot-external', check=False),
        ])

    def test_rollback_reports_cleanup_failure_and_keeps_config(self):
        guild.require_ts_ready.side_effect = guild.GuildError('timeout')
        guild.compose.side_effect = [Mock(returncode=0), Mock(returncode=1)]
        with patch.object(guild, 'ask', return_value='voice.example.org'), self.assertRaisesRegex(
            guild.GuildError, 'tsbot-external'
        ):
            guild.switch_ts('external', 'new')
        self.assertEqual(self.env.read_bytes(), self.original)
        self.assertEqual(len(list((guild.ROOT / 'secrets').glob('ts-*.json'))), 1)

    def test_stale_marker_cannot_confirm_authorization(self):
        guild.compose.return_value.stdout = '100'
        with patch.object(guild.time, 'monotonic', side_effect=[0, 1, 121]), patch.object(
            guild.time, 'sleep'
        ), self.assertRaisesRegex(guild.GuildError, 'не подтвердил'):
            require_ts_ready('builtin')
        self.assertEqual(guild.compose.call_count, 4)

    def test_forbidden_is_reported_before_rollback_without_disclosing_log(self):
        guild.compose.return_value.stdout = 'Сайт ответил 403: secret'
        with patch.object(guild, 'wait', return_value=False), self.assertRaisesRegex(
            guild.GuildError, '403'
        ) as failure:
            require_ts_ready('external')
        self.assertNotIn('secret', str(failure.exception))

    def test_switch_off_cleans_both_profiles(self):
        with patch.object(guild, 'ts_services', side_effect=[{'tsbot', 'teamspeak', 'tsbot-external'},
                                                          {'tsbot-external'}, set()]):
            guild.switch_ts('off', 'new')
        self.assertEqual(guild.compose.call_args_list, [
            call('--profile', 'teamspeak', 'rm', '-sf', 'tsbot', 'teamspeak', check=False),
            call('--profile', 'ts-external', 'rm', '-sf', 'tsbot-external', check=False),
        ])

    def test_ready_after_new_poll(self):
        guild.compose.side_effect = [Mock(returncode=0), Mock(returncode=0, stdout='100'),
                                     Mock(returncode=0, stdout='101')]
        with patch.object(guild.time, 'sleep'):
            require_ts_ready('builtin')
        self.assertEqual(guild.compose.call_args_list[-1].args[2], 'tsbot')

    def test_update_cleans_stale_bot_only_after_checking_site(self):
        self.env.write_bytes(self.original + b'TS_MODE=builtin\n')
        guild.DEPLOYED_REVISION.write_bytes(b'abc')
        args = guild.build_parser().parse_args(['update'])
        with patch.multiple(
            guild, head=Mock(return_value='abc'), ensure_push_defaults=Mock(),
            latest_release=Mock(return_value='v1'), git=Mock(return_value=Mock(returncode=0, stdout='abc')),
            version_string=Mock(), ts_services=Mock(side_effect=[{'tsbot-external'}, {'tsbot-external'}, set()]),
        ), patch.object(guild.sys.stdin, 'isatty', return_value=False):
            guild.require_ts_ready.side_effect = [guild.GuildError('mismatch'), None]
            with self.assertRaisesRegex(guild.GuildError, 'mismatch'):
                guild.cmd_update(args)
            guild.compose.assert_not_called()
            guild.cmd_update(args)
            guild.compose.assert_called_once_with('--profile', 'ts-external', 'rm', '-sf',
                                                  'tsbot-external', check=False)
            guild.build_site.assert_not_called()

    def test_conflicting_profiles_do_not_delete_containers(self):
        self.env.write_bytes(b'TS_MODE=builtin\nCOMPOSE_PROFILES=teamspeak, ts-external\n')
        with self.assertRaisesRegex(guild.GuildError, 'расходятся'):
            guild.reconcile_ts()
        guild.compose.assert_not_called()

    def test_off_and_back(self):
        guild.switch_ts('off', 'new')
        self.assertEqual(guild.current_ts(guild.read_env()), 'off')
        self.assertFalse(guild.read_env()['TSBOT_API_TOKEN'])
        with patch.object(guild, 'ask_ts_license'):
            guild.switch_ts('builtin', 'new')
        self.assertEqual(guild.read_env()['TS3_SERVERADMIN_PASSWORD'], 'old')
        self.assertEqual(guild.read_env()['COMPOSE_PROFILES'], 'extra,teamspeak')

    def test_setup_off_skips_voice_dns_ports_and_license(self):
        args = guild.build_parser().parse_args([
            'setup', '--domain', 'example.org', '--admin', 'leader', '--ts-mode', 'off',
        ])
        self.env.unlink()
        with patch.multiple(
            guild, require_root=Mock(), version_string=Mock(), busy_ports=Mock(return_value=[]),
            check_dns=Mock(return_value=(False, True)), ask_ts_license=Mock(),
            ensure_docker=Mock(), cmd_install=Mock(), finish_setup=Mock(),
            SETUP_STATE=guild.ROOT / 'state', write_env=Mock(),
        ), patch.object(guild.shutil, 'which', return_value='ss'):
            guild.cmd_setup(args)
            guild.busy_ports.assert_called_once_with(False)
            guild.ask_ts_license.assert_not_called()
            guild.check_dns.assert_called_once_with(['example.org'], None, False)
            self.assertEqual(guild.write_env.call_args.args[0]['TS_MODE'], 'off')

    def test_manual_switch_without_new_release(self):
        guild.DEPLOYED_REVISION.write_bytes(b'abc')
        args = guild.build_parser().parse_args(['update'])
        with patch.multiple(
            guild, head=Mock(return_value='abc'), ensure_push_defaults=Mock(),
            latest_release=Mock(return_value='v1'), git=Mock(return_value=Mock(returncode=0, stdout='abc')),
            version_string=Mock(), run=Mock(), switch_ts=Mock(),
        ), patch.object(guild.sys.stdin, 'isatty', return_value=True), patch('builtins.input', return_value='3'):
            guild.cmd_update(args)
            guild.switch_ts.assert_called_once_with('off', 'abc')

    def test_server_selection(self):
        server = dict(id=42, name='Guild', port=9990, online=2, limit=32)
        with patch.object(guild, 'probe_ts') as probe, patch.object(guild, 'ask') as ask:
            probe.return_value = {'servers': [server]}
            self.assertEqual(guild.select_server({}), {'sid': 42})
            ask.assert_not_called()
            probe.return_value = {'servers': [dict(server, id=9), server]}
            ask.return_value = '2'
            self.assertEqual(guild.select_server({}), {'sid': 42})
            probe.return_value = {'servers': []}
            ask.return_value = '9990'
            self.assertEqual(guild.select_server({}), {'voice_port': 9990})

    def test_api_keys_and_client_restrictions(self):
        data = {'server_uid': 'abc', 'paths': {'1': ['Guild']}}
        for method, protocol in [('3', 'web'), ('4', 'client')]:
            with self.subTest(method=method), patch.object(
                guild.sys.stdin, 'isatty', return_value=True
            ), patch.object(guild, 'ask', side_effect=[method, 'example.org', '1234', '1']), patch.object(
                guild, 'confirm', side_effect=[False, False, False]
            ) as confirm, patch.object(guild.getpass, 'getpass', return_value='key'), patch.object(
                guild, 'select_server', return_value={'sid': 4}
            ) as select, patch.object(guild, 'probe_ts', return_value=data) as probe:
                config = external_ts()
                self.assertEqual(config['protocol'], protocol)
                self.assertEqual(config['api_key'], 'key')
                self.assertNotIn('password', config)
                self.assertFalse(config['manage'] or config['rooms'])
                self.assertEqual(config['channels'], ['1'])
                self.assertEqual(probe.call_count, 2)
                if protocol == 'client':
                    select.assert_not_called()
                    self.assertEqual(confirm.call_count, 2)
                else:
                    self.assertTrue(config['tls'])
                    self.assertEqual(config['sid'], 4)

    def test_voice_addresses(self):
        for address, expected in [
            ('example-pw', ('example-pw', 9987, False)),
            ('ts.example.org:9999', ('ts.example.org', 9999, True)),
            ('192.0.2.10', ('192.0.2.10', 9987, False)),
            ('192.0.2.10:9999', ('192.0.2.10', 9999, True)),
            ('2001:db8::1', ('2001:db8::1', 9987, False)),
            ('[2001:db8::1]:9999', ('2001:db8::1', 9999, True)),
        ]:
            self.assertEqual(guild.parse_voice_address(address), expected)
        for address in ('', 'host:', ':9987', 'host:0', 'host:65536', 'host:abc', 'host:1:2',
                        'ts3server://host', '[host]:9987', 'bad host', '192.0.2.300'):
            self.assertTrue(guild.validate_voice_address(address), address)

    def test_voice_short_name_and_default_public_address(self):
        data = dict(server_uid='server', bot_uid='bot', paths={'1': ['Guild']})
        with patch.object(guild.sys.stdin, 'isatty', return_value=True), patch.object(
            guild, 'external_ts', external_ts
        ), patch('builtins.input', side_effect=['5', 'example-pw', '', 'n', 'n', '1', '']), patch.object(
            guild.getpass, 'getpass', return_value=''
        ) as password, patch.object(guild, 'voice_identity', return_value='secret'), patch.object(
            guild, 'probe_voice', side_effect=lambda cmd, config: guild.select_ts_options(config, data)
        ) as probe, patch.object(guild, 'external_image', return_value='image'):
            values = guild.ts_values('external', {})
            self.assertEqual(values['TS_VOICE_ADDRESS'], 'example-pw')
            config = probe.call_args.args[1]
            self.assertTrue(config['nickname_lookup'])
            self.assertEqual(config['port'], 9987)
            self.assertEqual(config['nickname'], 'ClanerBot')
            self.assertIn('ввод скрыт', password.call_args.args[0])

    def test_voice_setup_reuses_identity(self):
        data = dict(server_uid='server', bot_uid='bot', paths={'1': ['Guild']})
        with patch.object(guild.sys.stdin, 'isatty', return_value=True), patch.object(
            guild, 'ask', side_effect=['5', 'ts.example.org', 'Bot', '1']
        ), patch.object(guild, 'confirm', return_value=False), patch.object(
            guild.getpass, 'getpass', return_value='password'
        ), patch.object(guild, 'run', return_value=Mock(returncode=0, stdout='{"identity":"secret"}')) as run, patch.object(
            guild, 'probe_voice', side_effect=lambda cmd, config: guild.select_ts_options(config, data)
        ) as voice, patch.object(guild, 'external_image', return_value='image'):
            config = external_ts()
            self.assertEqual(config['protocol'], 'voice')
            self.assertEqual(config['identity'], 'secret')
            self.assertEqual(config['voice_password'], 'password')
            self.assertNotIn('api_key', config)
            self.assertEqual(guild.voice_identity('TS.example.org', 9987), 'secret')
            run.assert_called_once()
            voice.assert_called_once()

    def test_client_group_and_rooms(self):
        data = {'server_uid': 'abc', 'paths': {'1': ['Guild']}, 'groups': {'8': 'Members'}}
        with patch.object(guild.sys.stdin, 'isatty', return_value=True), patch.object(
            guild, 'ask', side_effect=['4', 'example.org', '25639', '1', '1', '8']
        ), patch.object(guild, 'confirm', return_value=True), patch.object(
            guild.getpass, 'getpass', return_value='key'
        ), patch.object(guild, 'probe_ts', return_value=data):
            config = external_ts()
            self.assertTrue(config['manage'] and config['rooms'])
            self.assertEqual((config['sgid'], config['parent']), ('8', '1'))

    def test_ssh_refusal_precedes_password(self):
        with patch.object(guild.sys.stdin, 'isatty', return_value=True), patch.object(
            guild, 'ask', side_effect=['1', 'example.org', '10022']
        ), patch.object(guild, 'confirm', return_value=False), patch.object(
            guild, 'probe_ts', return_value={'fingerprint': 'SHA256:test'}
        ), patch.object(guild.getpass, 'getpass') as password:
            with self.assertRaises(guild.GuildError):
                external_ts()
            password.assert_not_called()

    def test_check_is_read_only(self):
        args = guild.build_parser().parse_args(['ts-check'])
        guild.compose.return_value = Mock(returncode=0, stdout='{"paths": {}}')
        args.handler(args)
        self.assertEqual(self.env.read_bytes(), self.original)
        guild.build_site.assert_not_called()
        self.assertEqual(guild.compose.call_args.args[0], 'exec')
