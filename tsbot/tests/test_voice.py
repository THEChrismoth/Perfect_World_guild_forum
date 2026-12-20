import io
from unittest import TestCase
from unittest.mock import Mock, patch

from tsbot.query import QueryError
from tsbot.voice import VoiceQuery


class VoiceTests(TestCase):
    @patch('tsbot.clientquery.time.sleep', lambda _: None)
    def test_membership_without_any_server_groups(self):
        query = VoiceQuery.__new__(VoiceQuery)
        query.check_server = Mock()
        empty = QueryError(1281, 'database empty result set')
        member = [dict(sgid='8')]
        query.exchange = Mock(side_effect=[
            empty, [], member,  # Первое назначение и проверка результата.
            member,            # Повторное назначение.
            member, [], empty,  # Снятие последней группы и проверка результата.
            empty,             # Повторное снятие.
        ])
        for grant in (True, True, False, False):
            query.set_membership('8', '25', grant)
        commands = [c.args[0]['cmd'] for c in query.exchange.call_args_list]
        self.assertEqual(commands.count('servergroupaddclient'), 1)
        self.assertEqual(commands.count('servergroupdelclient'), 1)
        self.assertEqual(commands.count('servergroupsbyclientid'), 6)

    @patch('tsbot.clientquery.time.sleep', lambda _: None)
    def test_empty_list_does_not_confirm_grant(self):
        query = VoiceQuery.__new__(VoiceQuery)
        query.check_server = Mock()
        empty = QueryError(1281, 'database empty result set')
        query.exchange = Mock(side_effect=[empty, []] + [empty] * 5)
        with self.assertRaisesRegex(QueryError, 'не подтвердил'):
            query.set_membership('8', '25', True)

    def test_membership_denied_is_not_an_empty_list(self):
        query = VoiceQuery.__new__(VoiceQuery)
        query.exchange = Mock(side_effect=QueryError(2568, 'denied'))
        with self.assertRaisesRegex(QueryError, '2568'):
            query.set_membership('8', '25', False)
        query.exchange.assert_called_once()

    def test_capabilities_with_empty_bot_groups(self):
        query = VoiceQuery.__new__(VoiceQuery)
        query.info = {'uid': 'bot'}
        query.exchange = Mock(side_effect=[[dict(cldbid='7')], QueryError(1281, 'empty')])
        query.check_capabilities({'manage': True})
        query.exchange = Mock(side_effect=QueryError(1281, 'unknown client'))
        with self.assertRaisesRegex(QueryError, 'unknown client'):
            query.check_capabilities({'manage': True})

    def test_home_respects_manual_moves_and_retries_only_on_request(self):
        query = VoiceQuery.__new__(VoiceQuery)
        query.home_channel = query.home_warning = ''
        me = [{'clid': '4', 'cid': '1'}]
        query.command = Mock(side_effect=[me, QueryError(2568, 'denied'), me, [], me])
        self.assertIn('2568', query.apply_home('2', {'2'}))
        self.assertIn('2568', query.apply_home('2', {'2'}))
        self.assertFalse(query.apply_home('2', {'2'}, retry=True))
        query.command.assert_called_with('clientmove', clid='4', cid='2')
        query.apply_home('2', {'2'}, retry=True)
        query.apply_home('', {})
        self.assertEqual(query.command.call_count, 4)
        self.assertFalse(query.apply_home('1', {'1'}))
        query.command.assert_called_with('whoami')
        self.assertTrue(query.apply_home('1', {}))

    @patch('tsbot.voice.subprocess.Popen')
    def test_bad_password_closes_process(self, start):
        start.return_value.stdin = io.StringIO()
        start.return_value.stdout = io.StringIO('{"error":1028}\n')
        with self.assertRaisesRegex(QueryError, 'пароль'):
            VoiceQuery(dict(voice_password='secret'))
        start.return_value.wait.assert_called_once()
        self.assertNotIn('secret', str(start.call_args))

    def test_disconnected(self):
        query = VoiceQuery.__new__(VoiceQuery)
        query.process = Mock(stdin=io.StringIO(), stdout=io.StringIO())
        with self.assertRaises(ConnectionError):
            query.online_clients()

    def test_ignore_bot_and_query(self):
        query = VoiceQuery.__new__(VoiceQuery)
        player = dict(clid='2', client_type='0', client_unique_identifier='uid')
        query.command = Mock(side_effect=[[dict(clid='1')], [
            dict(clid='1', client_type='0'), player, dict(clid='3', client_type='1'),
        ]])
        self.assertEqual(query.online_clients(), [player])

    def test_incomplete_subscriptions(self):
        query = VoiceQuery.__new__(VoiceQuery)
        query.exchange = Mock(return_value=[dict(cid='7', channel_flag_are_subscribed='0')])
        with self.assertRaises(ConnectionError):
            query.check_subscriptions({'7'})
