import json
from unittest import TestCase
from unittest.mock import Mock, patch

from tsbot.bot import Bot
from tsbot.control import Controller
from tsbot.external import login, open_external, probe
from tsbot.query import QueryError


class TransportTests(TestCase):
    def setUp(self):
        self.config = dict(host='example.org', port=10443, api_key='SECRET', manage=False,
                           protocol='web', channels=['1'])

    @patch('tsbot.webquery.time.sleep')
    @patch('tsbot.webquery.http.client.HTTPSConnection')
    def test_read_key_tracks_only_verified_players_by_port(self, connection, sleep):
        http = connection.return_value
        response = http.getresponse.return_value
        rows = {
            'whoami': {'virtualserver_unique_identifier': 'abc'},
            'channellist': {'cid': '1', 'pid': '0', 'channel_name': 'Guild'},
            'clientlist': {'cid': '1', 'client_type': '0', 'client_nickname': 'Bob',
                           'client_unique_identifier': 'uid'},
        }

        def answer(method, path, body, headers):
            cmd = path.split('?')[0].split('/')[-1]
            if cmd in ('serverlist', 'serverinfo'):
                response.status = 401
                response.read.return_value = b'{"status":{"code":5120}}'
            else:
                self.assertTrue(path.startswith('/byport/9987/'))
                response.status = 200
                response.read.return_value = json.dumps(
                    dict(body=[rows[cmd]], status=dict(code=0))
                ).encode()

        http.request.side_effect = answer
        self.assertEqual(probe(dict(self.config, action='list')), {'servers': []})
        config = dict(self.config, voice_port=9987, server_uid='abc')
        bot = Bot(None, Mock(), config, guild=config)
        bot.query = open_external(config)
        report = {}
        Controller(bot).inspect({}, '', report)
        self.assertIn('manage', report['warning'])
        self.assertEqual(bot.presence_snapshot(), [dict(uid='uid', nickname='Bob', path=['Guild'])])
        for key in ('manage', 'rooms', 'classes', 'guild_icon'):
            with self.assertRaisesRegex(ValueError, 'manage'):
                probe({**config, key: True})
        rows['whoami']['virtualserver_unique_identifier'] = 'other'
        with self.assertRaises(ConnectionError):
            bot.presence_snapshot()
        with self.assertRaises(ValueError):
            probe(config)

    @patch('tsbot.webquery.time.sleep')
    @patch('tsbot.webquery.http.client.HTTPSConnection')
    def test_invalid_key_never_falls_back_to_port(self, connection, sleep):
        response = connection.return_value.getresponse.return_value
        response.status = 401
        for raw in (b'{"status":{"code":2568}}', b'Unauthorized'):
            response.read.return_value = raw
            with self.assertRaisesRegex(ConnectionError, '401'):
                probe(dict(self.config, action='list'))

    @patch('tsbot.webquery.time.sleep')
    @patch('tsbot.webquery.http.client.HTTPSConnection')
    def test_retry_only_when_server_rejects_request_for_flooding(self, connection, sleep):
        http = connection.return_value
        response = http.getresponse.return_value
        response.status = 200
        response.read.side_effect = [b'{"status":{"code":524}}', b'{"status":{"code":0}}', TimeoutError()]
        query = login(dict(self.config, sid=1))
        self.assertEqual(query.command('sendtextmessage'), [])
        self.assertEqual(http.request.call_count, 2)
        with self.assertRaises(TimeoutError):
            query.command('sendtextmessage')
        self.assertEqual(http.request.call_count, 3)

    @patch('tsbot.webquery.time.sleep')
    @patch('tsbot.webquery.http.client.HTTPSConnection')
    def test_webquery(self, connection, sleep):
        http = connection.return_value
        response = http.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"body":[{"cid":1}],"status":{"code":0}}'
        query = login(dict(self.config, sid=3))
        self.assertEqual(query.command('clientlist', '-uid'), [{'cid': '1'}])
        method, path, body, headers = http.request.call_args.args
        self.assertEqual((method, path, headers['x-api-key']), ('POST', '/3/clientlist?-uid=', 'SECRET'))
        query = login(dict(self.config, voice_port=9988))
        query.command('channeladdperm', cid='1', items=[dict(permid=5), dict(permid=6)])
        _, path, body, _ = http.request.call_args.args
        self.assertEqual(path, '/byport/9988/channeladdperm')
        self.assertEqual(json.loads(body), [dict(cid='1', permid=5), dict(cid='1', permid=6)])
        response.read.return_value = b'{"status":{"code":2568,"message":"denied"}}'
        with self.assertRaises(QueryError) as error:
            query.command('serverinfo')
        self.assertEqual(error.exception.error_id, 2568)
        response.status = 302
        with self.assertRaises(ConnectionError):
            query.command('serverinfo')

    @patch('tsbot.query.socket.create_connection')
    def test_client_presence_and_link(self, connect):
        sock = connect.return_value
        replies = {
            'auth': '',
            'serverconnectinfo': 'ip=voice.example.org port=9987',
            'servervariable': 'virtualserver_created=456',
            'whoami': 'clid=7 cid=1',
            'channellist': 'cid=1 pid=0 channel_name=Guild|cid=2 pid=1 channel_name=Party',
            'clientlist': 'clid=7 cid=1|clid=8 cid=2 client_nickname=Bob',
            'clientvariable': 'clid=8 client_unique_identifier=uid client_type=0',
            'channelvariable': 'cid=1 channel_flag_are_subscribed=1|cid=2 channel_flag_are_subscribed=1',
            'sendtextmessage': '',
        }

        def reply(size):
            if not sock.sendall.called:
                return b'TS3 Client\n\rWelcome to the TeamSpeak 3 ClientQuery interface\n\rselected schandlerid=1\n\r'
            cmd = sock.sendall.call_args.args[0].decode().split()[0]
            return (replies[cmd] + '\n\rerror id=0 msg=ok\n\r').encode()

        sock.recv.side_effect = reply
        config = dict(self.config, protocol='client', server_uid='client:voice.example.org:9987:456')
        bot = Bot(None, Mock(), config, guild=config)
        bot.query = open_external(config)
        self.assertEqual(bot.presence_snapshot(), [dict(uid='uid', nickname='Bob', path=['Guild', 'Party'])])
        bot.verify_link(dict(username='Bob', uid='uid', url='https://example.org'))
        self.assertIn(b'sendtextmessage targetmode=1 target=8 ', sock.sendall.call_args.args[0])
        for cmd, value in [('channelvariable', 'cid=1 channel_flag_are_subscribed=1|cid=2 channel_flag_are_subscribed=0'),
                           ('serverconnectinfo', 'ip=other port=9987'), ('clientlist', 'clid=8 cid=2')]:
            with patch.dict(replies, {cmd: value}), self.assertRaises(ConnectionError):
                bot.tick(1000, {'track_presence': True})
            bot.api.presence.assert_not_called()
