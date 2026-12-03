import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from job import RunJob
from infrabox_job.job import Job
from infrabox_job.process import ApiConsole


SSH_URL = 'git@github.example.com:owner/repo.git'
HTTPS_URL = 'https://github.example.com/owner/repo.git'


class CloneAuthTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.destination = Path(directory.name) / 'repo'
        self.runner = RunJob.__new__(RunJob)
        self.runner.mount_repo_dir = str(self.destination)
        self.runner.github_host = 'github.example.com'
        self.runner.repository = {'clone_url': HTTPS_URL, 'github_api_token': 'test-token'}
        self.runner.console = Mock(spec=ApiConsole)
        self.commands = []
        self.failed_urls = set()

        def execute(command, **kwargs):
            self.commands.append((list(command), kwargs))
            if command[:2] == ['git', 'clone'] and command[-2] in self.failed_urls:
                raise RuntimeError('authentication failed')

        self.runner.console.execute.side_effect = execute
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
                self.assertTrue(any(command == ['git', 'fetch', '--depth=10', HTTPS_URL,
                                               'refs/pull/1/head']
                                    for command, _ in self.commands))
                for command, options in self.commands:
                    self.assertNotIn('test-token', ' '.join(command))
                    self.assertEqual(options['env']['INFRABOX_GIT_TOKEN'], 'test-token')

    def test_token_failure_falls_back_to_ssh_without_token_environment(self):
        self.failed_urls.add(HTTPS_URL)
        self.clone()
        self.assertEqual(self.clones(), [(HTTPS_URL, False), (SSH_URL, True)])
        for command, options in self.commands[1:]:
            self.assertNotIn('INFRABOX_GIT_TOKEN', options.get('env') or {})
        self.assertIn(['git', 'config', 'remote.origin.url', SSH_URL],
                      [command for command, _ in self.commands])

    def test_authentication_failure_never_reaches_checkout(self):
        self.failed_urls.update((HTTPS_URL, SSH_URL))
        with self.assertRaisesRegex(RuntimeError, 'authentication failed'):
            self.clone()
        self.assertFalse(any(command[:2] == ['git', 'checkout'] for command, _ in self.commands))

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
        self.assertEqual(self.commands[0][1]['env']['INFRABOX_GIT_TOKEN'], 'test-token')
        self.assertIn((['git', 'config', 'remote.origin.url', HTTPS_URL]),
                      [command for command, _ in self.commands])
        self.assertNotIn('test-token', repr([command for command, _ in self.commands]))

    def test_other_https_host_never_receives_owner_credentials(self):
        self.clone('https://other.example.com/owner/repo.git')
        for command, options in self.commands:
            self.assertNotIn('test-token', ' '.join(command))
            self.assertNotIn('INFRABOX_GIT_TOKEN', options.get('env') or {})

    def test_disabled_access_does_not_export_token_or_configure_global_git(self):
        self.runner.enable_token_access = False
        self.runner.environment = {}
        with patch.dict(os.environ, {'INFRABOX_GITHUB_ENABLED': 'true'}):
            self.runner.config_github()
        self.assertNotIn('GITHUB_OAUTH_TOKEN', self.runner.environment)
        self.assertEqual(self.runner.environment['GITHUB_BASE_URL'], 'https://github.example.com')
        self.assertFalse(self.commands)
        self.clone()
        self.assertEqual(self.clones(), [(HTTPS_URL, False)])

    def test_token_access_requires_explicit_true(self):
        for value in ('false', '', '0', 'yes', 'true'):
            with self.subTest(value=value), patch.dict(os.environ, {
                    'INFRABOX_GENERAL_SYSTEM_NAMESPACE': 'test',
                    'GITHUB_ENABLE_TOKEN_ACCESS': value}):
                self.assertIs(Job().enable_token_access, value == 'true')

    def test_generated_jobs_do_not_retain_legacy_owner_token(self):
        repo = {'clone_url': HTTPS_URL, 'github_api_token': 'test-token'}
        data = {'jobs': [{'name': 'test', 'type': 'docker-image'}]}
        jobs = self.runner.get_job_list(data, self.runner.console, repo)
        self.assertNotIn('github_api_token', jobs[0]['repo'])
        self.assertEqual(repo['github_api_token'], 'test-token')

    def test_uploaded_source_jobs_preserve_absent_repository(self):
        data = {'jobs': [{'name': 'test', 'type': 'docker-image'}]}
        jobs = self.runner.get_job_list(data, self.runner.console, None)
        self.assertIsNone(jobs[0]['repo'])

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
