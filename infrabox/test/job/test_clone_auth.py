import inspect
import copy
import io
import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from job import RunJob
from infrabox_job.job import Job
from infrabox_job.process import ApiConsole, Error
from pyinfraboxutils.github_job_auth import configure_github_job_auth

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

    def test_app_auth_works_without_user_token_and_preserves_git_rewrite(self):
        self.runner.repository['github_contents_token'] = 'test-contents-token'
        for legacy_access in (False, True):
            with self.subTest(legacy_access=legacy_access):
                self.runner.enable_token_access = legacy_access
                self.runner.environment = {}
                with patch.dict(os.environ, {'INFRABOX_GITHUB_ENABLED': 'true'}):
                    self.runner.config_github()
                base_url = self.runner.environment['GITHUB_BASE_URL']
                self.assertEqual(base_url, 'https://x-access-token:test-contents-token@github.example.com')
                self.assertNotIn('GITHUB_OAUTH_TOKEN', self.runner.environment)
                self.assertNotIn('test-contents-token', repr(self.runner.console.collect.call_args_list))
                # Resolve vflow's URL rewrite with real Git, without making a request.
                result = subprocess.run(
                    ['git', '-c', 'url.%s.insteadOf=https://github.example.com' % base_url,
                     'ls-remote', '--get-url', 'https://github.example.com/owner/dependency.git'],
                    cwd=self.destination.parent, capture_output=True, text=True, check=True)
                self.assertEqual(result.stdout.strip(), base_url + '/owner/dependency.git')

    def app_git_environment(self, tokens):
        self.runner.repository['github_contents_tokens'] = tokens
        self.runner.environment = {'GIT_CONFIG_PARAMETERS': "'core.quotePath=false'"}
        with patch.dict(os.environ, {'INFRABOX_GITHUB_ENABLED': 'true'}):
            self.runner.config_github()
        return dict(os.environ, **self.runner.environment,
                    GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
                    GIT_TERMINAL_PROMPT='0', GIT_ASKPASS='/bin/false')

    def git_credential(self, env, url, action='fill', password=None):
        data = 'url=' + url + '\n'
        if password is not None:
            data += 'username=x-access-token\npassword=' + password + '\n'
        return subprocess.run(['git', 'credential', action], input=data + '\n', env=env,
                              cwd=self.destination.parent, capture_output=True, text=True)

    def test_cross_owner_git_routing_survives_vflow_host_rewrite(self):
        tokens = {'velocity/passport': 'velocity-token', 'd040180/bus': 'personal-token'}
        env = self.app_git_environment(tokens)
        base = self.runner.environment['GITHUB_BASE_URL']
        self.assertEqual(base, 'https://github.example.com')
        # vflow writes this host-wide rule before running go mod.
        env['GIT_CONFIG_GLOBAL'] = str(self.destination.parent / 'gitconfig')
        subprocess.run(['git', 'config', '--global', 'url.%s.insteadOf' % base, base],
                       env=env, capture_output=True, text=True, check=True)
        for repo in ('velocity/passport', 'd040180/bus', 'Velocity/Passport', 'D040180/BUS'):
            for suffix in ('', '.git', '/', '/submodule', '.git/info/lfs'):
                with self.subTest(repo=repo, suffix=suffix):
                    url = base + '/' + repo + suffix
                    resolved = subprocess.run(
                        ['git', 'ls-remote', '--get-url', url], env=env,
                        cwd=self.destination.parent, capture_output=True, text=True, check=True)
                    self.assertEqual(resolved.stdout.strip(), url)
                    result = self.git_credential(env, resolved.stdout.strip())
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('username=x-access-token\n', result.stdout)
                    self.assertIn('password=' + tokens[repo.lower()] + '\n', result.stdout)
        result = subprocess.run(['git', 'config', 'core.quotePath'], env=env,
                                capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), 'false')
        self.assertNotIn('GITHUB_OAUTH_TOKEN', self.runner.environment)
        for token in tokens.values():
            self.assertIn(token, self.runner.github_credential_masks())
            self.assertNotIn(token, repr(self.runner.console.collect.call_args_list))

    def test_cross_owner_credentials_match_case_but_not_other_repositories_or_hosts(self):
        env = self.app_git_environment({'velocity/passport': 'velocity-token',
                                        'd040180/bus': 'personal-token'})
        for url in ('https://GITHUB.EXAMPLE.COM/VeLoCiTy/pAsSpOrT.GIT',
                    'https://github.example.com/D040180/bUs'):
            with self.subTest(url=url):
                result = self.git_credential(env, url)
                self.assertEqual(result.returncode, 0, result.stderr)
                expected = 'personal-token' if '/D040180/' in url else 'velocity-token'
                self.assertIn('password=' + expected + '\n', result.stdout)
        for url in ('https://github.example.com/d040180/bus-other.git',
                    'https://github.example.com/d040180/bus.git-other',
                    'https://github.example.com/d040180/bus2',
                    'https://github.example.com/d040180-other/bus',
                    'https://github.example.com/unlisted/repo',
                    'https://other.example.com/d040180/bus.git',
                    'https://github.example.com.evil.test/d040180/bus.git',
                    'http://github.example.com/d040180/bus.git',
                    'https://github.example.com:444/d040180/bus.git'):
            with self.subTest(url=url):
                result = self.git_credential(env, url)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('password=', result.stdout)

    def test_cross_owner_helper_overrides_cached_credentials_without_storing_app_tokens(self):
        env = self.app_git_environment({'velocity/passport': 'velocity-token',
                                        'd040180/bus': 'personal-token'})
        directory = self.destination.parent
        config = directory / 'existing-gitconfig'
        marker = directory / 'stored-credentials'
        env['GIT_CONFIG_GLOBAL'] = str(config)
        # A preinstalled helper must neither win over App auth nor persist App
        # tokens after Git reports successful authentication (approve/store).
        helper = ("!f() { case $1 in get) printf '%%s\\n' username=old password=old-token ;; "
                  "store|erase) touch %s ;; esac; }; f" % shlex.quote(str(marker)))
        for key, value in (('credential.helper', helper), ('credential.useHttpPath', 'false'),
                           ('credential.https://github.example.com/d040180.helper', helper)):
            subprocess.run(['git', 'config', '--file', str(config), key, value],
                           capture_output=True, text=True, check=True)
        for repo in ('D040180/BUS.git', 'd040180/bus.git'):
            with self.subTest(repo=repo):
                url = 'https://github.example.com/' + repo
                result = self.git_credential(env, url)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('password=personal-token\n', result.stdout)
                for action in ('approve', 'reject'):
                    result = self.git_credential(env, url, action, 'personal-token')
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertFalse(marker.exists())
        other = 'https://other.example.com/repo.git'
        result = self.git_credential(env, other)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('password=old-token\n', result.stdout)
        result = self.git_credential(env, other, 'approve', 'old-token')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(marker.exists())

    def test_scoped_bootstrap_preserves_bgu_and_explicit_job_credentials(self):
        policy = {'project-id': {'repository': 'velocity/vflow', 'jobs': ['g/validation/mod'],
                                 'repositories': ['velocity/roger']}}
        environment = {'INFRABOX_GENERAL_SYSTEM_NAMESPACE': 'test',
                       'INFRABOX_GITHUB_ENABLED': 'true', 'GITHUB_ENABLE_TOKEN_ACCESS': 'true',
                       'GITHUB_HOST': 'github.example.com',
                       'INFRABOX_JOB_TOKEN': 'test-job-token', 'INFRABOX_JOB_ID': 'test-job',
                       'INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS': json.dumps(policy)}
        for name in ('g/bgu-generator', 'g/validation/mod'):
            for explicit in (None, 'env_vars', 'secrets'):
                with self.subTest(name=name, explicit=explicit):
                    data = {'job': {'id': 'test-job', 'name': name},
                            'project': {'type': 'github', 'id': 'project-id'},
                            'repository': {'name': 'vflow', 'github_owner': 'velocity',
                                           'github_api_token': 'owner-token'},
                            'build': {'is_pull_request': False}, 'commit': {},
                            'dependencies': [], 'parents': [], 'env_vars': {}, 'secrets': {},
                            'registries': [], 'deployments': []}
                    if explicit:
                        data[explicit]['GITHUB_OAUTH_TOKEN'] = 'explicit-token'
                    original = copy.deepcopy(data)
                    app = Mock()
                    app.get_contents_token.return_value = 'test-contents-token'
                    response = Mock(status_code=200)
                    response.json.return_value = data
                    with patch.dict(os.environ, environment), patch(
                            'pyinfraboxutils.github_job_auth.get_github_app', return_value=app), patch(
                            'infrabox_job.job.requests.get', return_value=response), patch(
                            'infrabox_job.job.time.sleep'), redirect_stdout(io.StringIO()):
                        configure_github_job_auth(data)
                        Job.__init__(self.runner)
                        self.runner.load_data()
                        self.runner.config_github()
                    if name == 'g/bgu-generator':
                        self.assertEqual(data, original)
                        app.get_contents_token.assert_not_called()
                        self.assertEqual(self.runner.environment['GITHUB_BASE_URL'], 'https://github.example.com')
                        result = subprocess.run(
                            ['bash', '-c', 'set -eu; : "Authorization: token ${GITHUB_OAUTH_TOKEN}"'],
                            env=self.runner.environment, capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                    else:
                        app.get_contents_token.assert_called_once()
                        self.assertIn('test-contents-token', self.runner.environment['GITHUB_BASE_URL'])
                        if explicit:
                            self.assertEqual(self.runner.environment['GITHUB_OAUTH_TOKEN'], 'explicit-token')
                        else:
                            self.assertNotIn('GITHUB_OAUTH_TOKEN', self.runner.environment)

    def test_cross_owner_bootstrap_passes_git_settings_to_runtime_without_logging(self):
        tokens = {'velocity/passport': 'velocity-token', 'd040180/bus': 'personal-token'}
        policy = {'project-id': {'repository': 'velocity/vflow', 'jobs': ['g/validation/mod'],
                                 'repositories': list(tokens), 'allow_pull_requests': True}}
        data = {'job': {'id': 'test-job', 'name': 'g/validation/mod.2', 'definition': {}},
                'project': {'type': 'github', 'id': 'project-id'},
                'repository': {'name': 'vflow', 'github_owner': 'velocity',
                               'github_api_token': 'owner-token'},
                'build': {'is_pull_request': True}, 'commit': {}, 'dependencies': [],
                'parents': [], 'env_vars': {}, 'secrets': {}, 'registries': [], 'deployments': []}
        environment = {'INFRABOX_GENERAL_SYSTEM_NAMESPACE': 'test',
                       'INFRABOX_GITHUB_ENABLED': 'true', 'GITHUB_ENABLE_TOKEN_ACCESS': 'true',
                       'GITHUB_HOST': 'github.example.com', 'INFRABOX_JOB_TOKEN': 'test-job-token',
                       'INFRABOX_JOB_ID': 'test-job', 'INFRABOX_LOCAL_CACHE_ENABLED': 'false',
                       'INFRABOX_JOB_RESOURCES_LIMITS_MEMORY': '1024',
                       'INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS': json.dumps(policy)}
        app = Mock()
        app.get_contents_tokens.return_value = tokens
        response = Mock(status_code=200)
        response.json.return_value = data
        with patch.dict(os.environ, environment), patch(
                'pyinfraboxutils.github_job_auth.get_github_app', return_value=app), patch(
                'infrabox_job.job.requests.get', return_value=response), patch(
                'infrabox_job.job.time.sleep'), redirect_stdout(io.StringIO()):
            configure_github_job_auth(data)
            Job.__init__(self.runner)
            self.runner.load_data()
            self.runner.config_github()
            self.assertEqual(self.runner.env_vars, {})
            self.assertNotIn('GITHUB_OAUTH_TOKEN', self.runner.environment)
            self.runner.console = Mock(spec=ApiConsole)
            self.runner.mount_data_dir = str(self.destination.parent)
            self.runner._get_build_context_current_job = Mock(return_value=str(self.destination.parent))
            with patch('job.StatsCollector'), patch('job.os.makedirs'), patch.object(
                    self.runner, 'post_stats'):
                self.runner.run_docker_container('test-image')
        command = self.runner.console.execute.call_args_list[0]
        self.assertEqual(command.args[0][:2], ['docker', 'run'])
        self.assertFalse(command.kwargs['show_cmd'])
        self.assertIn('GIT_CONFIG_PARAMETERS=' + self.runner.environment['GIT_CONFIG_PARAMETERS'],
                      command.args[0])
        self.assertNotIn('owner-token', repr(command))

    def test_docker_build_receives_app_url_but_logs_mask_it(self):
        self.runner.repository['github_contents_token'] = 'test-contents-token'
        self.runner.environment = {'GITHUB_BASE_URL':
                                   'https://x-access-token:test-contents-token@github.example.com',
                                   'GITHUB_OAUTH_TOKEN': 'explicit-job-token'}
        self.runner.repository['github_contents_tokens'] = {'d040180/bus': 'personal-token'}
        self.runner.environment['GIT_CONFIG_PARAMETERS'] = "'url.personal-token.insteadOf=example'"
        self.runner.console = ApiConsole()
        self.runner.console.collect = Mock()
        self.runner.job = {'dockerfile': 'Dockerfile', 'id': 'job-id', 'definition': {}}
        self.runner.build = {'build_number': 1}
        for method in ('_login_source_registries', '_logout_source_registries', 'cache_docker_image'):
            setattr(self.runner, method, Mock())
        self.runner.get_cached_image = Mock(return_value=False)
        self.runner._get_build_context_current_job = Mock(return_value=str(self.destination.parent))
        with patch('infrabox_job.process.subprocess.Popen') as process, patch.dict(os.environ, {
                'INFRABOX_JOB_RESOURCES_LIMITS_MEMORY': '1024'}):
            process.return_value.returncode = 0
            self.runner.build_docker_image('image', 'cache')
        command = process.call_args[0][0]
        self.assertIn('GITHUB_BASE_URL=' + self.runner.environment['GITHUB_BASE_URL'], command)
        self.assertIn('GITHUB_OAUTH_TOKEN=explicit-job-token', command)
        logged = repr(self.runner.console.collect.call_args_list)
        self.assertNotIn('test-contents-token', logged)
        self.assertNotIn('explicit-job-token', logged)
        self.assertNotIn('personal-token', logged)
        self.assertIn('GIT_CONFIG_PARAMETERS=' + self.runner.environment['GIT_CONFIG_PARAMETERS'], command)
        self.assertIn('https://x-access-token:********@github.example.com', logged)
        self.assertIn('GITHUB_OAUTH_TOKEN=********', logged)

    def test_compose_reads_git_helper_from_environment_without_interpolating_its_shell_variables(self):
        tokens = {'velocity/passport': 'velocity-token', 'd040180/bus': 'personal-token'}
        self.app_git_environment(tokens)
        parameters = self.runner.environment['GIT_CONFIG_PARAMETERS']
        directory = self.destination.parent
        self.runner.job = {'dockerfile': 'compose.yml', 'name': 'mod',
                           'definition': {'infrabox_context': str(directory)}}
        self.runner.project = {'id': 'project-id'}
        self.runner.build = {'build_number': 1}
        for suffix in ('cache', 'inputs', 'output', 'testresult', 'coverage',
                       'markup', 'badge', 'archive', 'shared'):
            setattr(self.runner, 'infrabox_' + suffix + '_dir', str(directory / suffix))
        for method in ('_login_source_registries', '_logout_source_registries',
                       'get_cached_image', 'cache_docker_image', 'post_stats'):
            setattr(self.runner, method, Mock())
        self.runner._get_build_context_current_job = Mock(return_value=str(directory))
        compose = {'services': {'mod': {'build': {'context': '.'}}}}
        with patch('job.create_from', return_value=compose), patch('job.StatsCollector'), patch(
                'job.get_registry_name', return_value='registry.example.com'), patch.dict(
                    os.environ, {'INFRABOX_LOCAL_CACHE_ENABLED': 'false'}):
            self.runner.run_job_docker_compose(self.runner.console)
        generated = Path(self.runner._compose_file_new).read_text()
        arguments = json.loads(generated)['services']['mod']['build']['args']
        self.assertIn('GIT_CONFIG_PARAMETERS', arguments)
        self.assertFalse(any(arg.startswith('GIT_CONFIG_PARAMETERS=') for arg in arguments))
        for token in tokens.values():
            self.assertNotIn(token, generated)
        call = self.runner.console.execute_mask.call_args
        self.assertEqual(call.kwargs['env']['GIT_CONFIG_PARAMETERS'], parameters)
        env = dict(call.kwargs['env'], GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
                   GIT_TERMINAL_PROMPT='0', GIT_ASKPASS='/bin/false')
        result = self.git_credential(env, 'https://github.example.com/D040180/BUS.git')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('password=personal-token\n', result.stdout)

    def test_token_access_requires_explicit_true(self):
        for value in ('false', '', '0', 'yes', 'true'):
            with self.subTest(value=value), patch.dict(os.environ, {
                    'INFRABOX_GENERAL_SYSTEM_NAMESPACE': 'test', 'GITHUB_ENABLE_TOKEN_ACCESS': value}):
                self.assertIs(Job().enable_token_access, value == 'true')

    def test_generated_jobs_do_not_retain_bootstrap_tokens(self):
        repo = {'clone_url': HTTPS_URL, 'github_api_token': 'expired-token',
                'github_contents_token': 'test-contents-token',
                'github_contents_tokens': {'d040180/bus': 'personal-token'}}
        jobs = self.runner.get_job_list({'jobs': [{'name': 'inherited', 'type': 'docker-image'},
                                                {'name': 'explicit', 'type': 'docker-image', 'repo': dict(repo)}]},
                                        self.runner.console, repo)
        for job in jobs:
            self.assertNotIn('github_api_token', job['repo'])
            self.assertNotIn('github_contents_token', job['repo'])
            self.assertNotIn('github_contents_tokens', job['repo'])
        self.assertEqual(repo['github_api_token'], 'expired-token')
        self.assertEqual(repo['github_contents_token'], 'test-contents-token')

    def test_uploaded_source_jobs_preserve_absent_repository(self):
        jobs = self.runner.get_job_list({'jobs': [{'name': 'test', 'type': 'docker-image'}]},
                                        self.runner.console, None)
        self.assertIsNone(jobs[0]['repo'])


if __name__ == '__main__':
    unittest.main()
