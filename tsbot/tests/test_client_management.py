from unittest import TestCase
from unittest.mock import Mock, patch

from tsbot.bot import Bot, TaskError
from tsbot.clientquery import ClientQuery
from tsbot.external import inspect_server
from tsbot.query import QueryError
from tsbot.setup import guild_channel_perms


@patch('tsbot.clientquery.time.sleep', lambda _: None)
class ClientManagementTests(TestCase):
    def setUp(self):
        self.config = dict(protocol='client', manage=True, rooms=True, parent='1',
                           server_uid='server', sgid='8', guild_power=50, channels=['1'])
        self.query = ClientQuery.__new__(ClientQuery)
        self.query.identity = 'server'
        self.query.check_server = Mock()
        self.bot = Bot(None, Mock(), self.config, guild=self.config)
        self.bot.query = self.query
        self.channels = [dict(cid='1', pid='0', channel_name='Guild')]
        self.groups = {'6'}
        self.access = []
        self.topic = None
        self.responses = {
            'serverinfo': [dict(virtualserver_unique_identifier='server', virtualserver_default_server_group='6')],
            'servergrouplist': [dict(sgid='8', name='Members', type='1')],
            'clientgetdbidfromuid': [dict(cldbid='25')],
            'channelgrouplist': [dict(cgid='5', name='Channel Admin', type='1')],
            'channelgroupclientlist': [dict(cgid='5', cid='3', cldbid='25')],
            'channellist': self.channels,
            'channelpermlist': self.access,
        }
        self.query.command = Mock(side_effect=self.command)

    def command(self, cmd, *args, **kwargs):
        if cmd == 'servergroupsbyclientid':
            return [dict(sgid=g) for g in self.groups]
        if cmd == 'servergroupaddclient':
            self.groups.add(kwargs['sgid'])
        if cmd == 'servergroupdelclient':
            self.groups.remove(kwargs['sgid'])
        if cmd == 'channelcreate':
            self.topic = kwargs['channel_topic']
            self.assertTrue(kwargs['channel_password'])
            self.channels.append(dict(cid='3', pid='1', channel_name=kwargs['channel_name']))
        if cmd == 'channelvariable':
            return [dict(cid='3', channel_topic=self.topic, channel_flag_password='0')]
        if cmd == 'channeladdperm':
            self.access.extend(dict(p, permvalue=str(p['permvalue'])) for p in kwargs['items'])
        if cmd == 'channeledit':
            self.assertEqual(self.access, guild_channel_perms('50'))
        if cmd == 'channelinfo':
            return [self.channels[-1]]
        if cmd == 'channeldelete':
            self.assertEqual(kwargs['force'], 0)
            self.channels.pop()
        if cmd == 'servergrouppermlist':
            return [dict(permsid='i_channel_join_power', permvalue=50 if kwargs['sgid'] == '8' else 0)]
        return self.responses.get(cmd, [])

    def test_permissions_and_default_group(self):
        self.query.online_clients = Mock()
        self.query.check_subscriptions = Mock()
        self.query.check_capabilities = Mock()
        result = inspect_server(self.query, self.config)
        self.assertEqual(result['guild_power'], 50)
        self.query.check_capabilities.assert_called_once()
        with self.assertRaises(TaskError):
            self.config['sgid'] = '6'
            self.bot.grant_guild({'uid': 'user'})

    def test_repeated_membership(self):
        for action in (self.bot.grant_guild, self.bot.revoke_guild):
            for _ in range(2):
                action({'uid': 'user'})
        writes = [c.args[0] for c in self.query.command.call_args_list if c.args[0].endswith('client')]
        self.assertEqual(writes, ['servergroupaddclient', 'servergroupdelclient'])
        self.assertEqual(self.groups, {'6'})

    def test_select_bot_skips_other_tab(self):
        query = ClientQuery.__new__(ClientQuery)
        query.command = Mock(return_value=[{'schandlerid': '2'}, {'schandlerid': '1'}])
        query.server_identity = Mock(side_effect=['other', 'server'])
        query.is_bot = Mock(return_value=True)
        query.select_bot('server')
        query.command.assert_called_with('use', schandlerid='1')
        query.is_bot.assert_called_once()
        query.server_identity = Mock(return_value='server')
        query.is_bot.return_value = False
        with self.assertRaises(ConnectionError):
            query.select_bot('server')

    def test_unconfirmed_grant(self):
        self.query.command.side_effect = lambda cmd, **kw: [dict(sgid='6')]
        with self.assertRaises(QueryError):
            self.query.set_membership('8', '25', True)

    def test_room_without_cid_in_reply(self):
        room = self.bot.create_room(dict(name='Room', owner_uid='user'))
        self.assertEqual(room, dict(cid=3, owner_admin=True))
        self.query.command.assert_any_call('setclientchannelgroup', cid='3', cldbid='25', cgid='5')
        self.bot.delete_room(room)
        self.assertEqual(len(self.channels), 1)
        with self.assertRaises(TaskError):
            self.bot.delete_room(dict(cid=1))

    def test_unconfirmed_permissions_keep_room_locked(self):
        self.responses['channelpermlist'] = []
        with self.assertRaises(QueryError):
            self.bot.create_room(dict(name='Room', owner_uid='user'))
        self.assertNotIn('channeledit', [c.args[0] for c in self.query.command.call_args_list])
        self.assertEqual(len(self.channels), 1)

    def test_delayed_group_reply(self):
        query = ClientQuery.__new__(ClientQuery)
        query.check_server = Mock()
        query.sock = Mock()
        query.buffer = b''
        query.delay = 0
        query.event = None
        ok = b'error id=0 msg=ok\n'
        query.sock.recv.side_effect = [
            ok, ok, b'notifyservergrouplist sgid=8 name=Guild type=1\nclid=1 cid=1\n' + ok, ok,
        ]
        self.assertEqual(query.command('servergrouplist'), [dict(sgid='8', name='Guild', type='1')])
        query.sock.sendall.assert_called_with(b'clientnotifyunregister\n')
