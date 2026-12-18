import io
from unittest import TestCase
from unittest.mock import Mock, patch

from tsbot.query import QueryError
from tsbot.voice import VoiceQuery


class VoiceTests(TestCase):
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
