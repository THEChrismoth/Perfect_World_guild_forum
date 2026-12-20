from io import StringIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from tsbot.bot import Bot
from tsbot.clientquery import SubscriptionError
from tsbot.external import inspect_server, list_servers, login, probe
from tsbot.query import QueryError
from tsbot.ssh import SSHQuery, scan_key


class ExternalTests(TestCase):
    def setUp(self):
        self.config = {'manage': False, 'server_uid': 'abc', 'channels': ['1']}
        self.query = Mock()
        self.responses = {
            'serverinfo': [{'virtualserver_unique_identifier': 'abc', 'virtualserver_default_server_group': '6'}],
            'clientlist': [
                {'client_unique_identifier': cid, 'client_type': '0', 'cid': cid}
                for cid in ('1', '2', '3')
            ],
            'channellist': [
                {'cid': '1', 'pid': '0', 'channel_name': 'Гильдия'},
                {'cid': '2', 'pid': '1', 'channel_name': 'Отряд'},
                {'cid': '3', 'pid': '0', 'channel_name': 'Гости'},
            ],
            'permget': [{'permsid': 'i_client_private_textmessage_power', 'permvalue': '50'}],
        }
        self.query.command.side_effect = lambda cmd, *args, **kwargs: self.responses[cmd]

    def test_voice_waits_for_group_list_without_relogin(self):
        self.query.identity = 'abc'
        self.query.info = {'uid': 'bot-uid'}
        groups = Mock(side_effect=[QueryError(2568, 'servergrouplist')] * 2 +
                      [[{'type': '1', 'sgid': '9', 'name': 'Guild'}]] * 2)
        self.query.command.side_effect = lambda cmd: groups() if cmd == 'servergrouplist' else self.responses[cmd]
        with patch('tsbot.external.login', return_value=self.query) as connect, patch(
            'sys.stdin', StringIO('{}\n{}\n{"channels":["1"],"sgid":"9"}\n')
        ), patch('sys.stdout', new_callable=StringIO) as output:
            result = probe(dict(protocol='voice', manage=True, rooms=False, identity='secret'), interactive=True)
        connect.assert_called_once()
        self.query.close.assert_called_once()
        self.assertEqual(output.getvalue().count('permission_error'), 2)
        self.assertIn('bot-uid', output.getvalue())
        self.assertNotIn('secret', output.getvalue())
        self.assertEqual(result['groups'], {'9': 'Guild'})

    def test_voice_refreshes_subscriptions(self):
        self.query.identity = 'abc'
        self.query.info = {'uid': 'bot'}
        self.responses['subscribe'] = []
        self.query.check_subscriptions.side_effect = [SubscriptionError(['2']), None]
        with patch('tsbot.external.login', return_value=self.query), patch(
            'sys.stdin', StringIO('{}\n')
        ), patch('sys.stdout', StringIO()):
            probe(dict(self.config, protocol='voice'), interactive=True)
        self.query.command.assert_any_call('subscribe')

    def test_voice_cancel_and_non_permission_errors(self):
        self.query.identity = 'abc'
        self.query.info = {'uid': 'bot'}
        with patch('tsbot.external.login', return_value=self.query), patch(
            'sys.stdin', StringIO()
        ), patch('sys.stdout', StringIO()):
            for interactive, code, expected in [(True, 2568, SystemExit), (False, 2568, QueryError),
                                                (True, 1028, QueryError)]:
                self.query.command.side_effect = QueryError(code, 'error')
                with self.assertRaises(expected):
                    probe(dict(self.config, protocol='voice'), interactive=interactive)
        self.assertEqual(self.query.close.call_count, 3)

    def test_attendance_only(self):
        inspect_server(self.query, self.config)
        bot = Bot(None, None, self.config, guild=self.config)
        bot.query = self.query
        self.assertEqual(set(bot.handlers), {'verify_link'})
        self.assertEqual([c['uid'] for c in bot.presence_snapshot()], ['1', '2'])

    def test_invalid_server_or_channel(self):
        for changes in ({'server_uid': 'other'}, {'channels': ['5']}):
            with self.assertRaises(ValueError):
                inspect_server(self.query, {**self.config, **changes})

    def test_group_permissions(self):
        self.responses.update(servergrouplist=[{'sgid': '7', 'name': 'Guild', 'type': '1'}],
                              channelinfo=[{}], channelgrouplist=[])
        self.config.update(manage=True, sgid='7', parent='1')
        self.query.list.side_effect = lambda *args, sgid: [
            {'permsid': 'i_channel_join_power', 'permvalue': '50' if sgid == '7' else '0'}
        ]
        with self.assertRaisesRegex(ValueError, 'i_group_member_add_power'):
            inspect_server(self.query, self.config)

        def authorized(cmd, *args, **kwargs):
            if cmd == 'permget' and 'items' in kwargs:
                return [dict(item, permvalue='75') for item in kwargs['items']]
            return self.responses[cmd]

        self.query.command.side_effect = authorized
        result = inspect_server(self.query, self.config)
        self.assertEqual(result['guild_power'], 50)
        bot = Bot(None, None, self.config, guild=self.config)
        self.assertIn('create_room', bot.handlers)
        self.assertNotIn('install_license', bot.handlers)

    def test_optional_operations(self):
        for manage, rooms in [(True, False), (False, True)]:
            cfg = dict(self.config, manage=manage, rooms=rooms)
            handlers = Bot(None, None, cfg, guild=cfg).handlers
            self.assertEqual('create_room' in handlers, rooms)
            self.assertEqual('delete_room' in handlers, rooms)
            self.assertEqual('grant_guild' in handlers, manage)
            self.assertEqual('revoke_guild' in handlers, manage)

    def test_server_list_denied(self):
        self.query.list.side_effect = QueryError(2568, 'denied')
        self.assertEqual(list_servers(self.query), [])
        self.query.list.side_effect = QueryError(524, 'flood')
        with self.assertRaises(QueryError):
            list_servers(self.query)

    def test_server_list_filters_offline(self):
        self.query.list.return_value = [
            {'virtualserver_status': 'offline'},
            {'virtualserver_status': 'online', 'virtualserver_id': '17', 'virtualserver_port': '9988'},
        ]
        self.assertEqual(list_servers(self.query)[0]['id'], 17)

    def test_selection_by_port(self):
        self.responses['use'] = []
        with patch('tsbot.external.SSHQuery', return_value=self.query):
            login(dict(protocol='ssh', voice_port=9988))
        self.query.command.assert_called_once_with('use', port=9988)

    def test_ssh_pin_and_password(self):
        def capture(command, **kwargs):
            self.assertEqual(command[0], 'ssh')
            self.assertIn('PreferredAuthentications=none', command)
            self.assertIn('BatchMode=yes', command)
            self.assertIn('StrictHostKeyChecking=yes', command)
            self.assertTrue(any('KnownHostsCommand=' in arg and '%I %t %K' in arg for arg in command))
            Path(kwargs['cwd'], 'public_key').write_text('ssh-ed25519 YWJj\n', encoding='ascii')

        with patch('tsbot.ssh.subprocess.run', side_effect=capture):
            key = scan_key('example.org', 10022)
        self.assertEqual(key['fingerprint'], 'SHA256:ungWv48Bz+pBQUDeXa4iI7ADYaOWF3qctBD/YfIAFa0')
        with patch('tsbot.ssh.subprocess.Popen') as popen, patch.object(SSHQuery, 'command'):
            query = SSHQuery(dict(host='example.org', port=10022, ssh_key=key['key'],
                                  login='bot', password='test-password'))
            query.close()
        command = popen.call_args.args[0]
        self.assertIn('StrictHostKeyChecking=yes', command)
        self.assertNotIn('test-password', command)

    def test_ssh_missing_key_stops_before_login(self):
        with patch('tsbot.ssh.subprocess.run'), self.assertRaises(ConnectionError):
            scan_key('example.org', 10022)
