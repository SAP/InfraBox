import json
import os
import unittest
from unittest.mock import Mock, call, patch

import requests
from flask import Flask, g
from werkzeug.exceptions import HTTPException

from api.handlers import trigger
from pyinfraboxutils.github_app import GitHubAppError


API = 'https://github.example.test/api/v3'
HEAD = 'a' * 40
COMMIT = {
    'sha': HEAD, 'html_url': 'https://github.example.test/bdh/rms/commit/' + HEAD,
    'commit': {'message': 'test', 'author': {'name': 'Author', 'email': 'author@example.test'}},
}


class GitHubTriggerTest(unittest.TestCase):
    def setUp(self):
        self.flask = Flask(__name__)
        self.db = Mock()
        self.db.execute_one.side_effect = self.query
        self.db.execute_many.return_value = []
        self.app = Mock(api_url=API, verify=True)
        self.app.get_token.return_value = 'installation-token'
        self.owner_token = 'owner-token'
        env = patch.dict(os.environ, {
            'INFRABOX_GITHUB_API_URL': API, 'INFRABOX_GITHUB_APP_ENABLED': 'true',
        })
        env.start()
        self.addCleanup(env.stop)
        app = patch('pyinfraboxutils.github_app._github_app', self.app)
        app.start()
        self.addCleanup(app.stop)
        http = patch.object(trigger.requests, 'get')
        self.http = http.start()
        self.addCleanup(http.stop)
        self.http.side_effect = [self.response(data={'commit': {'sha': HEAD}}), self.response(data=COMMIT)]

    def query(self, sql, args):
        if 'SELECT type' in sql:
            self.assertEqual(args, ['project-id'])
            return ('github',)
        if 'SELECT max(build_number)' in sql:
            return (42,)
        if 'SELECT id, name, clone_url, private' in sql:
            return {0: 'repo-id', 'clone_url': 'git@github.example.test:bdh/rms.git', 'private': True}
        if 'SELECT github_owner, name' in sql:
            self.assertEqual(args, ['repo-id'])
            return ('bdh', 'rms')
        if 'SELECT github_api_token' in sql:
            self.assertEqual(os.environ['INFRABOX_GITHUB_APP_ENABLED'], 'false',
                             'App mode must not read the owner token')
            return (self.owner_token,)
        if 'INSERT INTO build' in sql:
            self.assertEqual(args, [HEAD, 42, 'project-id'])
            return {'id': 'build-id', 'build_number': 42}
        self.fail('Unexpected database query: ' + sql)

    @staticmethod
    def response(status=200, data=None):
        response = Mock(status_code=status)
        response.json.return_value = data
        return response

    def post(self, ref='master', **extra):
        body = dict(branch_or_sha=ref, infrabox_file='infrabox_unit_test.json', env=[], **extra)
        with self.flask.test_request_context(
                '/api/v1/projects/project-id/trigger', method='POST', json=body,
                headers={'Authorization': 'bearer infrabox-project-token'}):
            g.db = self.db
            return trigger.Trigger().post('project-id').get_json()

    def assert_no_build_created(self):
        self.db.commit.assert_not_called()
        queries = self.db.execute.call_args_list + self.db.execute_one.call_args_list
        self.assertFalse(any('INSERT INTO' in entry.args[0] for entry in queries))

    def assert_failure(self, status, message):
        with self.assertRaises(HTTPException) as raised:
            self.post()
        self.assertEqual(raised.exception.code, status)
        self.assertIn(message, raised.exception.description)
        self.assertNotIn('installation-token', raised.exception.description)
        self.assertNotIn('owner-token', raised.exception.description)
        self.assert_no_build_created()

    def test_app_trigger_resolves_branch_and_queues_build_without_owner_token(self):
        result = self.post(repository='untrusted/other')
        self.assertEqual(result['message'], 'Build triggered')
        self.assertEqual(result['data']['build'], {'id': 'build-id', 'build_number': 42, 'restartCounter': 1})
        self.assertEqual(self.app.get_token.call_args_list,
                         [call('bdh/rms', force=False), call('bdh/rms', force=False)])
        self.assertEqual([entry.args[0] for entry in self.http.call_args_list],
                         [API + '/repos/bdh/rms/branches/master', API + '/repos/bdh/rms/commits/' + HEAD])
        for entry in self.http.call_args_list:
            self.assertEqual(entry.kwargs['headers']['Authorization'], 'Bearer installation-token')
            self.assertEqual(entry.kwargs['timeout'], 10)
            self.assertTrue(entry.kwargs['verify'])
            self.assertFalse(entry.kwargs['allow_redirects'])
        writes = self.db.execute.call_args_list
        commit_args = next(entry.args[1] for entry in writes if 'INSERT INTO "commit"' in entry.args[0])
        self.assertEqual(commit_args[11], 'master')
        job_args = next(entry.args[1] for entry in writes if 'INSERT INTO job' in entry.args[0])
        self.assertEqual(json.loads(job_args[2])['commit'], HEAD)
        self.assertEqual(json.loads(job_args[5])['infrabox_file'], 'infrabox_unit_test.json')
        self.db.commit.assert_called_once_with()
        for token in ('installation-token', 'owner-token', 'infrabox-project-token'):
            self.assertNotIn(token, repr(self.db.mock_calls))
            self.assertNotIn(token, repr(result))

    def test_app_trigger_accepts_sha_and_preserves_explicit_branch(self):
        self.http.side_effect = [self.response(404), self.response(404), self.response(data=COMMIT)]
        self.post(HEAD, branch='release/test')
        self.assertEqual(self.http.call_args.args[0], API + '/repos/bdh/rms/commits/' + HEAD)
        commit_args = next(entry.args[1] for entry in self.db.execute.call_args_list
                           if 'INSERT INTO "commit"' in entry.args[0])
        self.assertEqual(commit_args[11], 'release/test')

    def test_branch_with_slash_is_encoded(self):
        self.post('feature/fix')
        self.assertEqual(self.http.call_args_list[0].args[0], API + '/repos/bdh/rms/branches/feature%2Ffix')

    def test_legacy_mode_keeps_owner_token(self):
        with patch.dict(os.environ, {'INFRABOX_GITHUB_APP_ENABLED': 'false'}):
            self.post()
        self.app.get_token.assert_not_called()
        for entry in self.http.call_args_list:
            self.assertEqual(entry.kwargs['headers']['Authorization'], 'token owner-token')
            self.assertFalse(entry.kwargs['verify'])

    def test_missing_legacy_token_returns_controlled_error(self):
        self.owner_token = None
        with patch.dict(os.environ, {'INFRABOX_GITHUB_APP_ENABLED': 'false'}):
            self.assert_failure(502, 'owner token is not configured')
        self.http.assert_not_called()

    def test_401_or_404_refreshes_app_token_once(self):
        for status in (401, 404):
            with self.subTest(status=status):
                self.app.get_token.reset_mock()
                self.app.get_token.side_effect = ['stale-token', 'fresh-token', 'fresh-token']
                self.http.reset_mock()
                self.http.side_effect = [self.response(status), self.response(data={'commit': {'sha': HEAD}}),
                                         self.response(data=COMMIT)]
                self.post()
                self.assertEqual(self.app.get_token.call_args_list,
                                 [call('bdh/rms', force=False), call('bdh/rms', force=True),
                                  call('bdh/rms', force=False)])
                self.assertEqual([entry.kwargs['headers']['Authorization'] for entry in self.http.call_args_list],
                                 ['Bearer stale-token', 'Bearer fresh-token', 'Bearer fresh-token'])

    def test_persistent_404_returns_not_found_without_creating_build(self):
        self.http.side_effect = None
        self.http.return_value = self.response(404)
        self.assert_failure(404, "sha 'master' not found")
        self.assertEqual(self.http.call_count, 4)

    def test_persistent_401_is_an_upstream_error(self):
        self.http.side_effect = None
        self.http.return_value = self.response(401)
        self.assert_failure(502, 'HTTP 401')
        self.assertEqual(self.http.call_count, 2)

    def test_other_upstream_errors_do_not_report_missing_sha(self):
        for status in (302, 403, 429, 500):
            with self.subTest(status=status):
                self.http.reset_mock()
                self.http.side_effect = None
                self.http.return_value = self.response(status)
                self.assert_failure(502, 'HTTP %s' % status)
                self.assertEqual(self.http.call_count, 1)

    def test_commit_lookup_failure_does_not_create_build(self):
        self.http.side_effect = [self.response(data={'commit': {'sha': HEAD}}), self.response(403)]
        self.assert_failure(502, 'HTTP 403')

    def test_app_failure_does_not_fall_back_or_expose_credentials(self):
        self.app.get_token.side_effect = GitHubAppError('installation-token')
        self.assert_failure(502, 'GitHub App authentication failed')
        self.http.assert_not_called()

    def test_transport_failure_does_not_expose_credentials(self):
        self.http.side_effect = requests.Timeout('installation-token')
        self.assert_failure(502, 'Timeout')
        self.assertEqual(self.http.call_count, 1)


if __name__ == '__main__':
    unittest.main()
