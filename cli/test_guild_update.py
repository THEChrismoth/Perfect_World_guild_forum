import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from cli import guild


class UpdateTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.revision = root / '.guild-deployed-revision'
        self.old = 'a' * 40
        self.new = 'b' * 40
        self.args = argparse.Namespace(dev=False, force=False)
        (root / '.env.example').write_bytes(b'')
        self.success = Mock(returncode=0)
        mocks = patch.multiple(
            guild,
            ROOT=root,
            ENV_FILE=root / '.env',
            DEPLOYED_REVISION=self.revision,
            head=Mock(return_value=self.new),
            latest_release=Mock(return_value='v2'),
            git=Mock(return_value=Mock(returncode=0, stdout=self.new)),
            compose=Mock(return_value=self.success),
            run=Mock(),
            version_string=Mock(return_value='v2'),
            web_ready=Mock(return_value=True),
        )
        mocks.start()
        self.addCleanup(mocks.stop)

    def test_failed_release_build_retries_after_checkout(self):
        self.revision.write_text(self.old, encoding='ascii')
        guild.head.side_effect = [self.old, self.new, self.new, self.new, self.new, self.new]

        # Новый тег не является предком прежней ревизии, поэтому CLI выполняет checkout.
        def git_result(command, *args, **kwargs):
            return Mock(returncode=int(command == 'merge-base'), stdout=self.new)

        guild.git.side_effect = git_result
        guild.compose.side_effect = [SystemExit(1), self.success]
        with self.assertRaises(SystemExit):
            guild.cmd_update(self.args)
        guild.git.assert_any_call('checkout', '--quiet', '--detach', 'v2', check=False)
        self.assertFalse(self.revision.exists())
        guild.run.assert_not_called()

        guild.cmd_update(self.args)
        self.assertEqual(self.revision.read_text(encoding='ascii').strip(), self.new)
        guild.cmd_update(self.args)
        self.assertEqual(guild.compose.call_count, 2)

    def test_failed_forced_build_of_same_commit_retries_without_force(self):
        self.revision.write_text(self.new, encoding='ascii')
        guild.compose.side_effect = [SystemExit(1), self.success]
        with self.assertRaises(SystemExit):
            guild.cmd_update(argparse.Namespace(dev=False, force=True))
        guild.cmd_update(self.args)
        guild.cmd_update(self.args)
        self.assertEqual(guild.compose.call_count, 2)

    def test_installation_without_revision_builds_once_in_dev_mode(self):
        self.args.dev = True
        guild.cmd_update(self.args)
        guild.cmd_update(self.args)
        guild.compose.assert_called_once_with('up', '-d', '--build', '--remove-orphans', check=True)

    def test_failed_readiness_retries_same_revision(self):
        self.revision.write_text(self.new, encoding='ascii')
        guild.web_ready.side_effect = [False, False, True]
        with patch.object(guild.time, 'monotonic', side_effect=[0, 301]), self.assertRaises(
            guild.GuildError
        ):
            guild.cmd_update(argparse.Namespace(dev=False, force=True))
        self.assertFalse(self.revision.exists())
        guild.run.assert_not_called()
        with patch.object(guild.time, 'sleep'):
            guild.cmd_update(self.args)
        self.assertEqual(self.revision.read_text(encoding='ascii').strip(), self.new)
        self.assertEqual(guild.compose.call_count, 2)

    def test_start_build_records_revision_for_update(self):
        (guild.ROOT / '.git').mkdir()
        with patch.object(guild.shutil, 'which', return_value='git'):
            guild.cmd_start(argparse.Namespace(build=True))
        guild.cmd_update(self.args)
        guild.compose.assert_called_once_with('up', '-d', '--build', check=True)
