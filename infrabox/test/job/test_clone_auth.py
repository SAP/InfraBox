import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from job import RunJob
from infrabox_job.process import ApiConsole


SSH_URL = 'git@github.example.com:owner/repo.git'
HTTPS_URL = 'https://test-token:x-oauth-basic@github.example.com/owner/repo.git'


class CloneAuthTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.destination = Path(directory.name) / 'repo'
        self.runner = RunJob.__new__(RunJob)
        self.runner.mount_repo_dir = str(self.destination)
        self.runner.github_host = 'github.example.com'
        self.runner.console = Mock(spec=ApiConsole)
        self.commands = []
        self.failed_urls = set()

        def execute(command, **kwargs):
            self.commands.append((list(command), kwargs))
            if command[:2] == ['git', 'clone'] and command[-2] in self.failed_urls:
                raise RuntimeError('authentication failed')

        self.runner.console.execute_mask.side_effect = execute
        environment = patch.dict(os.environ, {'INFRABOX_GENERAL_DONT_CHECK_CERTIFICATES': 'false'})
        environment.start()
        self.addCleanup(environment.stop)

    def clone(self, url=SSH_URL, token='test-token', ref=None):
        self.runner.clone_repo('commit-sha', url, 'main', ref, False, submodules=False, token=token)

    def clones(self):
        return [(command[-2], options['retry']) for command, options in self.commands
                if command[:2] == ['git', 'clone']]

    def test_token_success_skips_ssh_for_both_ssh_url_formats(self):
        for url in (SSH_URL, 'ssh://git@github.example.com/owner/repo.git'):
            with self.subTest(url=url):
                self.commands.clear()
                self.clone(url, ref='refs/pull/1/head')
                self.assertEqual(self.clones(), [(HTTPS_URL, False)])
                self.assertIn((['git', 'fetch', '--depth=10', HTTPS_URL, 'refs/pull/1/head'],
                               {'cwd': str(self.destination), 'show': True, 'retry': True,
                                'mask': 'test-token'}), self.commands)

    def test_token_failure_falls_back_to_ssh_and_keeps_ssh_remote(self):
        self.failed_urls.add(HTTPS_URL)
        self.clone()
        self.assertEqual(self.clones(), [(HTTPS_URL, False), (SSH_URL, True)])
        self.assertEqual(self.commands[-1][0], ['git', 'config', 'remote.origin.url', SSH_URL])

    def test_both_credentials_fail_without_checkout(self):
        self.failed_urls.update((HTTPS_URL, SSH_URL))
        with self.assertRaisesRegex(RuntimeError, 'authentication failed'):
            self.clone()
        self.assertEqual(self.clones(), [(HTTPS_URL, False), (SSH_URL, True)])
        self.runner.console.execute.assert_not_called()

    def test_missing_token_uses_ssh_directly(self):
        self.clone(token=None)
        self.assertEqual(self.clones(), [(SSH_URL, True)])

    def test_other_ssh_host_does_not_receive_github_token(self):
        url = 'git@other.example.com:owner/repo.git'
        self.clone(url)
        self.assertEqual(self.clones(), [(url, True)])

    def test_existing_files_are_preserved_when_clone_fails(self):
        self.destination.mkdir()
        existing = self.destination / 'user-file'
        existing.write_text('keep me')
        self.failed_urls.update((HTTPS_URL, SSH_URL))
        with self.assertRaisesRegex(RuntimeError, 'authentication failed'):
            self.clone()
        self.assertEqual(self.clones(), [(HTTPS_URL, True)])
        self.assertEqual(existing.read_text(), 'keep me')

    def test_https_url_includes_noninteractive_token_credentials(self):
        self.clone('https://github.example.com/owner/repo.git')
        self.assertEqual(self.clones(), [(HTTPS_URL, True)])

    def test_github_base_url_uses_the_same_token_credentials(self):
        self.runner.repository = {'github_api_token': 'test-token'}
        self.runner.enable_token_access = True
        self.runner.environment = {}
        with patch.dict(os.environ, {'INFRABOX_GITHUB_ENABLED': 'true'}):
            self.runner.config_github()
        self.assertEqual(self.runner.environment['GITHUB_BASE_URL'],
                         'https://test-token:x-oauth-basic@github.example.com')
        self.assertEqual(self.runner.environment['GITHUB_OAUTH_TOKEN'], 'test-token')


if __name__ == '__main__':
    unittest.main()
