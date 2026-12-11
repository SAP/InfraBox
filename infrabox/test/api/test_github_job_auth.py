import copy
import json
import os
import unittest
from unittest.mock import Mock, patch

from pyinfraboxutils.github_app import GitHubAppError
from pyinfraboxutils.github_job_auth import configure_github_job_auth


class GitHubJobAuthTest(unittest.TestCase):
    def setUp(self):
        self.repository = {'name': 'vflow', 'github_owner': 'velocity', 'owner': 'project-owner'}
        self.data = {
            'project': {'type': 'github', 'id': 'project-id'},
            'repository': dict(self.repository, github_api_token='owner-token'),
            'build': {'is_pull_request': False},
            'job': {'name': 'g/validation/mod', 'repo': {'name': 'untrusted/repo'}},
            'env_vars': {'INFRABOX_GITHUB_PULL_REQUEST': 'false'},
        }
        self.policy = {'repository': 'velocity/vflow', 'jobs': ['g/validation/mod'],
                       'repositories': ['velocity/roger']}
        self.app = Mock()
        self.app.get_contents_token.return_value = 'contents-token'
        app = patch('pyinfraboxutils.github_job_auth.get_github_app', return_value=self.app)
        self.get_app = app.start()
        self.addCleanup(app.stop)

    def configure(self, projects=None):
        if projects is None:
            projects = {'project-id': self.policy}
        with patch.dict(os.environ, {'INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS': json.dumps(projects)}):
            configure_github_job_auth(self.data)

    def test_unconfigured_project_is_unchanged(self):
        original = copy.deepcopy(self.data)
        self.configure({})
        self.assertEqual(self.data, original)
        self.get_app.assert_not_called()

    def test_app_scope_uses_stored_project_identity_and_replaces_owner_token(self):
        self.configure()
        self.app.get_contents_token.assert_called_once_with('velocity/vflow', ['velocity/roger'])
        self.assertEqual(self.data['repository'],
                         dict(self.repository, github_contents_token='contents-token'))
        self.assertNotIn('contents-token', repr(self.data['env_vars']))

    def test_cross_owner_pr_retry_receives_repository_map_only(self):
        self.policy.update(repositories=['velocity/roger', 'd040180/bus'], allow_pull_requests=True)
        self.data['build']['is_pull_request'] = True
        self.data['job']['name'] = 'g/validation/mod.2'
        tokens = {'velocity/roger': 'velocity-token', 'd040180/bus': 'personal-token'}
        self.app.get_contents_tokens.return_value = tokens
        self.configure()
        self.assertEqual(self.data['repository'],
                         dict(self.repository, github_contents_tokens=tokens))
        self.app.get_contents_tokens.assert_called_once_with(self.policy['repositories'])
        self.app.get_contents_token.assert_not_called()

    def test_cross_owner_pr_denial_and_failed_mint_never_fall_back(self):
        self.policy['repositories'] = ['velocity/roger', 'd040180/bus']
        self.data['build']['is_pull_request'] = True
        self.configure()
        self.get_app.assert_not_called()
        self.assertEqual(self.data['repository'], self.repository)
        self.policy['allow_pull_requests'] = True
        self.data['repository']['github_api_token'] = 'owner-token'
        self.app.get_contents_tokens.side_effect = GitHubAppError('HTTP 403')
        with self.assertRaises(GitHubAppError):
            self.configure()
        self.assertEqual(self.data['repository'], self.repository)
        self.app.get_contents_token.assert_not_called()

    def test_unselected_jobs_are_unchanged_even_with_spoofed_environment(self):
        self.data['env_vars']['INFRABOX_JOB_NAME'] = 'g/validation/mod'
        for name in ('g/bgu-generator', 'g/bgu-generator.1', 'mod', 'other/validation/mod',
                     'g/validation/mod/child', 'g/validation/mod1', 'g/validation/mod.extra'):
            for is_pr in (False, True):
                with self.subTest(name=name, is_pr=is_pr):
                    self.data['job']['name'] = name
                    self.data['build']['is_pull_request'] = is_pr
                    original = copy.deepcopy(self.data)
                    self.configure()
                    self.assertEqual(self.data, original)
        self.get_app.assert_not_called()

    def test_selected_job_retries_including_parent_retries_receive_app_token(self):
        for name in ('g/validation/mod.1', 'g.1/validation/mod', 'g.1/validation.2/mod.10'):
            with self.subTest(name=name):
                self.data['job']['name'] = name
                self.data['repository']['github_api_token'] = 'owner-token'
                self.configure()
                self.assertNotIn('github_api_token', self.data['repository'])
                self.assertEqual(self.data['repository']['github_contents_token'], 'contents-token')
        self.assertEqual(self.app.get_contents_token.call_count, 3)

    def test_missing_or_invalid_job_allowlist_fails_before_signing(self):
        for jobs in (None, [], 'g/validation/mod', [None], [''], [' '], [True],
                     ['g/validation/mod', 1]):
            with self.subTest(jobs=jobs):
                self.policy['jobs'] = jobs
                with self.assertRaisesRegex(GitHubAppError, 'explicit job names'):
                    self.configure()
        self.get_app.assert_not_called()

    def test_pr_opt_in_is_explicit_and_environment_cannot_override_it(self):
        for permission in (None, False, 'true', True):
            with self.subTest(permission=permission):
                self.data['build']['is_pull_request'] = True
                self.data['repository'] = dict(self.repository, github_api_token='owner-token')
                self.policy['allow_pull_requests'] = permission
                self.app.reset_mock()
                self.configure()
                self.assertNotIn('github_api_token', self.data['repository'])
                self.assertEqual('github_contents_token' in self.data['repository'], permission is True)
                self.assertEqual(self.app.get_contents_token.call_count, int(permission is True))

    def test_unknown_build_type_receives_no_token(self):
        self.policy['allow_pull_requests'] = True
        for build in ({}, {'is_pull_request': 'false'}, {'is_pull_request': None}):
            with self.subTest(build=build):
                self.data['build'] = build
                self.configure()
        self.get_app.assert_not_called()
        self.assertNotIn('github_api_token', self.data['repository'])

    def test_project_repository_mismatch_fails_before_signing(self):
        for field in ('name', 'github_owner'):
            with self.subTest(field=field):
                self.data['repository'] = dict(self.repository, github_api_token='owner-token')
                self.data['repository'][field] = 'different'
                # The InfraBox project owner and job definition are not repository identities.
                self.data['repository']['owner'] = 'velocity'
                self.data['job']['repo'] = {'name': 'velocity/vflow'}
                with self.assertRaisesRegex(GitHubAppError, 'does not match'):
                    self.configure()
                self.assertNotIn('github_api_token', self.data['repository'])
        self.get_app.assert_not_called()

    def test_missing_or_invalid_repository_identity_fails_before_signing(self):
        for field in ('name', 'github_owner'):
            for value in (None, '', ' ', 'velocity/vflow', '..'):
                with self.subTest(field=field, value=value):
                    self.data['repository'] = dict(self.repository, github_api_token='owner-token')
                    self.data['repository'][field] = value
                    with self.assertRaisesRegex(GitHubAppError, 'Invalid GitHub repository'):
                        self.configure()
                    self.assertNotIn('github_api_token', self.data['repository'])
        self.data['repository'] = {'name': 'vflow', 'owner': 'velocity'}
        with self.assertRaisesRegex(GitHubAppError, 'Invalid GitHub repository'):
            self.configure()
        self.get_app.assert_not_called()

    def test_upload_projects_cannot_request_github_credentials(self):
        self.data['project']['type'] = 'upload'
        self.configure()
        self.get_app.assert_not_called()

    def test_missing_app_or_failed_issuance_never_falls_back_to_owner(self):
        for app in (None, self.app):
            with self.subTest(app=app):
                self.data['repository']['github_api_token'] = 'owner-token'
                self.get_app.return_value = app
                self.app.get_contents_token.side_effect = GitHubAppError('HTTP 403')
                with self.assertRaises(GitHubAppError):
                    self.configure()
                self.assertNotIn('github_api_token', self.data['repository'])
                self.assertNotIn('github_contents_token', self.data['repository'])

    def test_invalid_configuration_fails_before_signing(self):
        for value in ('{', '[]', 'null', '{"project-id": null}', '{"project-id": {}}'):
            with self.subTest(value=value), patch.dict(os.environ, {
                    'INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS': value}):
                with self.assertRaises(GitHubAppError):
                    configure_github_job_auth(self.data)
        self.get_app.assert_not_called()


if __name__ == '__main__':
    unittest.main()
