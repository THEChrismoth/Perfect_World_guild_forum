import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from cli import guild


class PushProvisioningTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.env = root / '.env'
        self.template = root / '.env.example'
        self.template.write_bytes(b'WEB_PUSH_ENABLED=True\nWEB_PUSH_SUBJECT=auto\n')
        locations = patch.multiple(
            guild, ROOT=root, ENV_FILE=self.env, DEPLOYED_REVISION=root / '.guild-deployed-revision'
        )
        locations.start()
        self.addCleanup(locations.stop)

    def test_start_adds_only_missing_settings_once(self):
        original = b'DOMAIN=localhost\r\nKEY="a=b#c"\r\nexport WEB_PUSH_ENABLED=False'
        self.env.write_bytes(original)
        with patch.object(guild, 'compose'):
            for _ in range(2):
                guild.cmd_start(argparse.Namespace(build=False))
        self.assertEqual(self.env.read_bytes(), original + b'\r\nWEB_PUSH_SUBJECT=auto\r\n')

    def test_update_provisions_existing_release(self):
        self.env.write_bytes(b'DOMAIN=guild.example.org\n')
        guild.DEPLOYED_REVISION.write_bytes(b'abc\n')
        with patch.object(guild.sys.stdin, 'isatty', return_value=False), patch.multiple(
            guild,
            head=Mock(return_value='abc'),
            latest_release=Mock(return_value='v1'),
            git=Mock(return_value=Mock(returncode=0, stdout='abc\n')),
            compose=Mock(return_value=Mock(returncode=0)),
            run=Mock(),
            version_string=Mock(return_value='v1'),
            web_ready=Mock(return_value=True),
        ):
            for _ in range(2):
                guild.cmd_update(argparse.Namespace(dev=False, force=False))
            guild.compose.assert_called_once_with(
                'up', '-d', '--build', '--remove-orphans', check=True
            )
        self.assertIn(b'WEB_PUSH_ENABLED=True\nWEB_PUSH_SUBJECT=auto\n', self.env.read_bytes())

    def test_older_release_without_push_keeps_existing_configuration(self):
        self.template.write_bytes(b'DOMAIN=localhost\n')
        self.env.write_bytes(b'DOMAIN=localhost\n')
        self.assertFalse(guild.ensure_push_defaults())
        self.assertEqual(self.env.read_bytes(), b'DOMAIN=localhost\n')
