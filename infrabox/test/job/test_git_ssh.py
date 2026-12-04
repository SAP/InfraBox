import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infrabox_job.git_ssh import github_ssh_url, git_environment, configure_submodule_urls


class GitSSHTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.global_config = self.root / 'global-config'
        self.global_config.touch()
        environment = patch.dict(os.environ, {
            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': str(self.global_config),
            'GIT_AUTHOR_NAME': 'Test', 'GIT_AUTHOR_EMAIL': 'test@example.com',
            'GIT_COMMITTER_NAME': 'Test', 'GIT_COMMITTER_EMAIL': 'test@example.com',
            'INFRABOX_GENERAL_DONT_CHECK_CERTIFICATES': 'false',
        })
        environment.start()
        self.addCleanup(environment.stop)

    def git(self, *args, cwd=None, env=None):
        result = subprocess.run(['git'] + list(args), cwd=cwd or self.root,
                                env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_url_conversion_matches_only_configured_github_host(self):
        host = 'github.example.com'
        for url in ('https://github.example.com/owner/repo.git',
                    'http://github.example.com/owner/repo.git',
                    'https://expired:x-oauth-basic@GITHUB.EXAMPLE.COM/owner/repo.git'):
            self.assertEqual(github_ssh_url(url, host), 'git@github.example.com:owner/repo.git')
        for url in ('https://github.example.com.evil.test/owner/repo.git',
                    'https://github.example.com@other.example.com/owner/repo.git',
                    'ssh://git@github.example.com:2222/owner/repo.git',
                    'git@github.example.com:owner/repo.git',
                    'ssh://user@gerrit.example.com:29418/project'):
            self.assertEqual(github_ssh_url(url, host), url)
        self.assertEqual(github_ssh_url('https://other.example.com/repo', ''),
                         'https://other.example.com/repo')

    def test_real_git_clone_and_https_submodule_use_ssh(self):
        sub = self.root / 'sub-source'
        source = self.root / 'source'
        for path in (sub, source):
            self.git('init', str(path))
            (path / 'content').write_text(path.name)
            self.git('add', '.', cwd=path)
            self.git('commit', '-m', 'initial', cwd=path)
        sub_sha = self.git('rev-parse', 'HEAD', cwd=sub)
        (source / '.gitmodules').write_text(
            '[submodule "dep"]\n\tpath = dep\n'
            '\turl = https://expired-token:x-oauth-basic@GITHUB.EXAMPLE.COM:443/owner/sub.git\n')
        self.git('add', '.gitmodules', cwd=source)
        self.git('update-index', '--add', '--cacheinfo', '160000,' + sub_sha + ',dep', cwd=source)
        self.git('commit', '-m', 'submodule', cwd=source)
        log = self.root / 'ssh.jsonl'
        script = self.root / 'ssh.py'
        script.write_text(
            'import json, os, pathlib, shlex, sys\n'
            'log, source, sub = sys.argv[1:4]\n'
            'args = sys.argv[4:]\n'
            'with open(log, "a") as stream:\n'
            '    stream.write(json.dumps(args) + chr(10))\n'
            'assert "git@github.example.com" in args\n'
            'assert "INFRABOX_GIT_TOKEN" not in os.environ\n'
            'repo = shlex.split(args[-1])[1].lstrip("/")\n'
            'target = {"owner/repo.git": source, "owner/sub.git": sub}[repo]\n'
            'os.execvp("git", ["git", "upload-pack", target])\n')
        ssh = ' '.join(shlex.quote(str(p)) for p in (sys.executable, script, log, source, sub))
        with patch.dict(os.environ, {'GIT_SSH_COMMAND': ssh, 'GIT_SSH_VARIANT': 'ssh',
                                     'INFRABOX_GIT_TOKEN': 'expired-token'}):
            before = dict(os.environ)
            env = git_environment('github.example.com')
            self.assertEqual(before, dict(os.environ))
        checkout = self.root / 'checkout'
        self.git('clone', '--depth=1', 'https://github.example.com/owner/repo.git', str(checkout), env=env)
        configure_submodule_urls(checkout, 'github.example.com', env)
        self.git('submodule', 'update', '--init', cwd=checkout, env=env)
        self.assertEqual((checkout / 'dep' / 'content').read_text(), 'sub-source')
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertTrue(any('owner/repo.git' in args[-1] for args in calls))
        self.assertTrue(any('owner/sub.git' in args[-1] for args in calls))
        self.assertEqual(self.global_config.read_text(), '')
        config = self.git('config', '--local', '--list', cwd=checkout)
        self.assertNotIn('expired-token', config)
        self.assertNotIn('insteadof', config.lower())
        self.assertNotIn('credential.helper', config)

    def test_https_rewrite_is_limited_to_exact_host(self):
        env = git_environment('github.example.com')
        for url, expected in (
                ('https://github.example.com/owner/repo.git', 'ssh://git@github.example.com/owner/repo.git'),
                ('http://github.example.com/owner/repo.git', 'ssh://git@github.example.com/owner/repo.git'),
                ('https://github.example.com.evil.test/owner/repo.git', 'https://github.example.com.evil.test/owner/repo.git'),
                ('https://other.example.com/owner/repo.git', 'https://other.example.com/owner/repo.git'),
                ('ssh://user@gerrit.example.com:29418/project', 'ssh://user@gerrit.example.com:29418/project')):
            with self.subTest(url=url):
                self.assertEqual(self.git('ls-remote', '--get-url', url, env=env), expected)


if __name__ == '__main__':
    unittest.main()
