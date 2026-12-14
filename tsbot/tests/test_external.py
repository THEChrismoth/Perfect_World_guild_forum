from unittest import TestCase
from unittest.mock import Mock

from tsbot.bot import Bot
from tsbot.external import inspect_server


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
