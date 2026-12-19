from unittest import TestCase
from unittest.mock import Mock

from tsbot.classes import prepare_group, reconcile, update_icon


class ClassTests(TestCase):
    def setUp(self):
        self.bot = Mock(config={'auto_groups': True}, guild={'sgid': '7'})
        self.actions = []
        self.groups = {'8'}
        self.bot.query.list.side_effect = lambda *a, **kw: [{'sgid': g} for g in self.groups]
        self.bot.query.command.side_effect = self.command

    def command(self, cmd, **params):
        if cmd == 'clientgetdbidfromuid':
            return [{'cldbid': '42'}]
        if cmd == 'servergroupaddclient':
            self.groups.add(params['sgid'])
        elif cmd == 'servergroupdelclient':
            self.groups.remove(params['sgid'])

    def test_change_and_leave(self):
        ledger = {}
        for group in ('10', '10', '11', None):
            reconcile(self.bot, 'id', group, ledger, self.actions)
            self.assertEqual(self.groups, {'8', group} if group else {'8'})
        self.assertEqual(ledger, {})
        self.assertEqual([(a['type'], a['sgid']) for a in self.actions], [
            ('grant_class', '10'), ('revoke_class', '10'),
            ('grant_class', '11'), ('revoke_class', '11'),
        ])

    def test_manually_granted(self):
        ledger = {}
        reconcile(self.bot, 'id', '8', ledger, self.actions)
        reconcile(self.bot, 'id', None, ledger, self.actions)
        self.assertEqual(self.groups, {'8'})
        self.assertEqual(self.actions, [])

    def test_existing_name_requires_mapping(self):
        with self.assertRaises(ValueError):
            prepare_group(self.bot, 'mag', 'Маг', {'groups': {}}, {'12': {'name': 'Маг'}})
        self.bot.query.command.assert_not_called()

    def test_reject_elevated_group(self):
        self.bot.config['mapping'] = {'mag': '6'}
        self.bot.query.list.side_effect = None
        self.bot.query.list.return_value = [{'permsid': 'i_group_member_add_power'}]
        with self.assertRaises(ValueError):
            prepare_group(self.bot, 'mag', 'Маг', {'groups': {}}, {'6': {'name': 'Маг'}})

    def test_matching_signed_icon_does_not_upload_again(self):
        import zlib
        import base64

        raw = b'icon'
        crc = zlib.crc32(raw)
        current = {'7': {'iconid': str(crc - 2**32)}}
        self.assertFalse(update_icon(self.bot, current, '7', base64.b64encode(raw)))
        self.bot.query.command.assert_not_called()
