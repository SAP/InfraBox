import inspect
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from job import RunJob
from infrabox_job.job import Job
from infrabox_job.process import ApiConsole, Error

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
        self.runner.repository = {'clone_url': HTTPS_URL, 'github_api_token': 'expired-token'}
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

    def clone(self, url=SSH_URL, ref=None, submodules=False):
        self.runner.clone_repo('commit-sha', url, 'main', ref, False, submodules=submodules)

    def clones(self):
        return [(command[-2], options['retry']) for command, options in self.commands
                if command[:2] == ['git', 'clone']]

    def test_clone_interface_has_no_token_argument(self):
        self.assertNotIn('token', inspect.signature(self.runner.clone_repo).parameters)

    def test_github_https_clone_and_ref_fetch_use_ssh(self):
        self.clone(HTTPS_URL, ref='refs/pull/1/head')
        self.assertEqual(self.clones(), [(SSH_URL, True)])
        commands = [command for command, _ in self.commands]
        self.assertIn(['git', 'fetch', '--depth=10', SSH_URL, 'refs/pull/1/head'], commands)
        self.assertIn(['git', 'config', 'remote.origin.url', SSH_URL], commands)
        self.assertNotIn('expired-token', repr(self.commands))

    def test_legacy_credentialed_github_url_is_normalized_before_execution(self):
        self.clone('https://expired-token:x-oauth-basic@github.example.com/owner/repo.git')
        self.assertEqual(self.clones(), [(SSH_URL, True)])
        self.assertNotIn('expired-token', repr(self.commands))

    def test_existing_ssh_url_formats_are_preserved(self):
        for url in (SSH_URL, 'ssh://git@github.example.com/owner/repo.git'):
            with self.subTest(url=url):
                self.commands.clear()
                self.clone(url)
                self.assertEqual(self.clones(), [(url, True)])

    def test_ssh_failure_does_not_fall_back_to_https_or_reach_checkout(self):
        self.failed_urls.add(SSH_URL)
        with self.assertRaisesRegex(RuntimeError, 'authentication failed'):
            self.clone()
        self.assertEqual(self.clones(), [(SSH_URL, True)])
        self.assertFalse(any(command[:2] == ['git', 'checkout'] for command, _ in self.commands))

    def test_existing_files_are_preserved_when_clone_fails(self):
        self.destination.mkdir()
        existing = self.destination / 'user-file'
        existing.write_text('keep me')
        self.failed_urls.add(SSH_URL)
        with self.assertRaisesRegex(RuntimeError, 'authentication failed'):
            self.clone()
        self.assertEqual(existing.read_text(), 'keep me')

    def test_other_hosts_and_gerrit_ssh_ports_are_preserved(self):
        for url in ('git@other.example.com:owner/repo.git',
                    'ssh://user@gerrit.example.com:29418/project',
                    'https://other.example.com/owner/repo.git'):
            with self.subTest(url=url):
                self.commands.clear()
                self.clone(url)
                self.assertEqual(self.clones(), [(url, True)])
                self.assertNotIn('expired-token', repr(self.commands))

    def test_source_checkout_does_not_pass_owner_token(self):
        self.runner.job = {'repo': {'clone_url': HTTPS_URL, 'commit': 'commit-sha', 'branch': 'main'},
                           'definition': {}}
        with patch.object(self.runner, 'clone_repo') as clone:
            self.runner.get_source()
        clone.assert_called_once_with('commit-sha', HTTPS_URL, 'main', None, False, submodules=True)

    def test_nested_git_job_does_not_pass_owner_token(self):
        data = {'jobs': [{'name': 'nested', 'type': 'git', 'clone_url': HTTPS_URL, 'commit': 'commit-sha'}]}
        with patch.object(self.runner, 'clone_repo') as clone, patch('job.find_infrabox_file', return_value=None):
            with self.assertRaises(Error):
                self.runner.get_job_list(data, self.runner.console, self.runner.repository)
        clone.assert_called_once_with('commit-sha', HTTPS_URL, None, None, True,
                                      os.path.join('.infrabox', 'tmp', 'nested'))

    def test_submodules_use_same_ssh_transport_environment(self):
        self.clone(HTTPS_URL, submodules=True)
        environment = self.commands[0][1]['env']
        self.assertIsNotNone(environment)
        for _, options in self.commands:
            self.assertEqual(options['env'], environment)
        self.assertIn(['git', 'submodule', 'update', '-q'], [c for c, _ in self.commands])

    def test_disabled_access_does_not_export_api_token_or_change_global_git(self):
        self.runner.enable_token_access = False
        self.runner.environment = {}
        with patch.dict(os.environ, {'INFRABOX_GITHUB_ENABLED': 'true'}):
            self.runner.config_github()
        self.assertNotIn('GITHUB_OAUTH_TOKEN', self.runner.environment)
        self.assertEqual(self.runner.environment['GITHUB_BASE_URL'], 'https://github.example.com')
        self.assertFalse(self.commands)

    def test_api_token_access_does_not_embed_credentials_in_github_url(self):
        self.runner.enable_token_access = True
        self.runner.environment = {}
        with patch.dict(os.environ, {'INFRABOX_GITHUB_ENABLED': 'true'}):
            self.runner.config_github()
        self.assertEqual(self.runner.environment['GITHUB_BASE_URL'], 'https://github.example.com')
        self.assertEqual(self.runner.environment['GITHUB_OAUTH_TOKEN'], 'expired-token')
        self.assertFalse(self.commands)

    def test_token_access_requires_explicit_true(self):
        for value in ('false', '', '0', 'yes', 'true'):
            with self.subTest(value=value), patch.dict(os.environ, {
                    'INFRABOX_GENERAL_SYSTEM_NAMESPACE': 'test', 'GITHUB_ENABLE_TOKEN_ACCESS': value}):
                self.assertIs(Job().enable_token_access, value == 'true')

    def test_generated_jobs_do_not_retain_legacy_owner_token(self):
        repo = {'clone_url': HTTPS_URL, 'github_api_token': 'expired-token'}
        jobs = self.runner.get_job_list({'jobs': [{'name': 'test', 'type': 'docker-image'}]},
                                        self.runner.console, repo)
        self.assertNotIn('github_api_token', jobs[0]['repo'])
        self.assertEqual(repo['github_api_token'], 'expired-token')

    def test_uploaded_source_jobs_preserve_absent_repository(self):
        jobs = self.runner.get_job_list({'jobs': [{'name': 'test', 'type': 'docker-image'}]},
                                        self.runner.console, None)
        self.assertIsNone(jobs[0]['repo'])


if __name__ == '__main__':
    unittest.main()
