import io
from unittest import TestCase
from unittest.mock import Mock, patch

from tsbot.query import QueryError
from tsbot.voice import VoiceQuery


class VoiceTests(TestCase):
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
