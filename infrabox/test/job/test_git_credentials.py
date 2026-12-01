import json
import os
import subprocess
import tempfile
import unittest
import sys
import shlex
from pathlib import Path
from unittest.mock import patch

from infrabox_job.git_credentials import git_environment


class GitCredentialsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = directory.name
        self.environment = patch.dict(os.environ, {
            'HOME': self.home, 'GIT_CONFIG_NOSYSTEM': '1',
            'INFRABOX_GENERAL_DONT_CHECK_CERTIFICATES': 'false',
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def fill(self, host='github.example.com', path='owner/repo.git', protocol='https',
             repositories=None):
        env = git_environment('github.example.com', 'test-token', repositories or [
            'https://github.example.com/owner/repo.git'])
        return subprocess.run(['git', 'credential', 'fill'],
                              input='protocol=%s\nhost=%s\npath=%s\n\n' % (protocol, host, path),
                              text=True, capture_output=True, env=env, cwd=self.home)

    def test_real_git_authenticates_only_the_allowed_https_repository(self):
        for path in ('owner/repo.git', 'owner/repo'):
            with self.subTest(path=path):
                result = self.fill(path=path)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('username=test-token\n', result.stdout)
                self.assertIn('password=x-oauth-basic\n', result.stdout)
        for kwargs in ({'host': 'other.example.com'}, {'protocol': 'http'},
                       {'path': 'owner/other.git'}, {'path': 'owner/repo.git/../other'},
                       {'host': 'github.example.com.evil.test'},
                       {'path': 'owner/repo.git/info/refs'}):
            with self.subTest(kwargs=kwargs):
                result = self.fill(**kwargs)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('test-token', result.stdout + result.stderr)

    def test_administrator_can_allow_private_submodule_repository(self):
        result = self.fill(path='owner/private-submodule.git', repositories=[
            'https://github.example.com/owner/repo.git',
            'https://github.example.com/owner/private-submodule.git'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('username=test-token', result.stdout)

    def test_git_does_not_store_credentials_or_change_parent_environment(self):
        before = dict(os.environ)
        env = git_environment('github.example.com', 'test-token', [
            'https://github.example.com/owner/repo.git'])
        result = subprocess.run(['git', 'credential', 'approve'],
                                input='protocol=https\nhost=github.example.com\n'
                                      'path=owner/repo.git\nusername=test-token\n'
                                      'password=x-oauth-basic\n\n',
                                text=True, capture_output=True, env=env, cwd=self.home)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(dict(os.environ), before)
        self.assertEqual(os.listdir(self.home), [])

    def test_authentication_config_is_temporary_and_disables_redirects(self):
        env = git_environment('github.example.com', 'test-token', [
            'https://github.example.com/owner/repo.git'])
        result = subprocess.run(['git', 'config', '--get', 'http.followRedirects'],
                                env=env, text=True, capture_output=True, cwd=self.home)
        self.assertEqual(result.stdout.strip(), 'false')
        result = subprocess.run(['git', 'config', '--global', '--list'],
                                text=True, capture_output=True, cwd=self.home)
        self.assertNotIn('test-token', result.stdout + result.stderr)

    def test_ssh_submodules_keep_their_transport_without_inheriting_token(self):
        script = Path(self.home) / 'ssh-fixture.py'
        result_path = Path(self.home) / 'ssh-result.json'
        script.write_text('import json, os, pathlib, sys\n'
                          'pathlib.Path(sys.argv[1]).write_text(json.dumps({\n'
                          '    "token_present": "INFRABOX_GIT_TOKEN" in os.environ,\n'
                          '    "arguments": sys.argv[2:]}))\n'
                          'sys.exit(1)\n')
        command = ' '.join(shlex.quote(str(item)) for item in (sys.executable, script, result_path))
        with patch.dict(os.environ, {'GIT_SSH_COMMAND': command}):
            env = git_environment('github.example.com', 'test-token', [
                'https://github.example.com/owner/repo.git'])
        for host in ('github.example.com', 'other.example.com'):
            with self.subTest(host=host):
                result_path.unlink(missing_ok=True)
                result = subprocess.run(['git', 'ls-remote', 'git@%s:owner/sub.git' % host],
                                        env=env, capture_output=True, text=True, cwd=self.home)
                self.assertTrue(result_path.exists(), result.stderr)
                payload = json.loads(result_path.read_text())
                self.assertFalse(payload['token_present'])
                self.assertIn('git@%s' % host, payload['arguments'])


if __name__ == '__main__':
    unittest.main()
