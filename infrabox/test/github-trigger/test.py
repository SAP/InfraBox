import json
import os
import sys
import unittest
from unittest import mock

import xmlrunner

# The handlers use a per-request database; no live database is needed here.
sys.modules['pyinfraboxutils.dbpool'] = mock.Mock()

import trigger
from flask import g


API = 'https://github.example.test/api/v3'
COMMITS_URL = API + '/repos/bdh/rms/pulls/6839/commits'
HEAD = 'a' * 40
COMMIT = {'sha': HEAD, 'html_url': 'https://github.example.test/bdh/rms/commit/' + HEAD,
          'committer': None,
          'commit': {'message': 'test', 'committer': {'name': 'Bot', 'email': 'bot@example.test'},
                     'author': {'name': 'Author', 'email': 'author@example.test'}}}


class GetCommitsTest(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {'INFRABOX_GITHUB_API_URL': API})
        env.start()
        self.addCleanup(env.stop)
        session = mock.patch('trigger.requests.Session')
        self.http = session.start().return_value.__enter__.return_value
        self.addCleanup(session.stop)
        self.app = mock.Mock(verify=True)
        self.app.get_token.return_value = 'installation-token'

    @staticmethod
    def response(status=200, data=None, next_url=None):
        response = mock.Mock(status_code=status)
        response.json.return_value = [COMMIT] if data is None else data
        response.links = {'next': {'url': next_url}} if next_url else {}
        return response

    def test_app_pagination(self):
        next_url = COMMITS_URL + '?page=2&per_page=100'
        self.http.get.side_effect = [self.response(next_url=next_url), self.response(data=[])]
        self.assertEqual(trigger.get_commits(COMMITS_URL, github_app=self.app), [COMMIT])
        self.assertEqual(self.app.get_token.call_args_list,
                         [mock.call('bdh/rms', force=False), mock.call('bdh/rms', force=False)])
        calls = self.http.get.call_args_list
        self.assertEqual([call.args[0] for call in calls], [COMMITS_URL + '?per_page=100', next_url])
        for call in calls:
            self.assertEqual(call.kwargs['headers']['Authorization'], 'Bearer installation-token')
            self.assertEqual(call.kwargs['timeout'], 10)
            self.assertTrue(call.kwargs['verify'])
            self.assertFalse(call.kwargs['allow_redirects'])

    def test_401_or_404_refreshes_once(self):
        for initial_status, final_status in ((401, 200), (401, 401), (404, 200), (404, 404)):
            with self.subTest(initial_status=initial_status, final_status=final_status):
                self.app.get_token.reset_mock()
                self.http.get.side_effect = [self.response(initial_status), self.response(final_status)]
                if final_status == 200:
                    self.assertEqual(trigger.get_commits(COMMITS_URL, github_app=self.app), [COMMIT])
                else:
                    with self.assertRaisesRegex(trigger.GitHubRequestError, 'HTTP %s' % final_status):
                        trigger.get_commits(COMMITS_URL, github_app=self.app)
                self.assertEqual(self.app.get_token.call_args_list,
                                 [mock.call('bdh/rms', force=False), mock.call('bdh/rms', force=True)])

    def test_target_repository_is_used_for_each_organization(self):
        self.http.get.return_value = self.response()
        for repository in ('bdh/rms', 'velocity/vsystem', 'new-org/future-repo'):
            with self.subTest(repository=repository):
                url = COMMITS_URL.replace('bdh/rms', repository)
                trigger.get_commits(url, github_app=self.app)
                self.app.get_token.assert_called_with(repository, force=False)

    def test_legacy_token(self):
        self.http.get.return_value = self.response()
        self.assertEqual(trigger.get_commits(COMMITS_URL, token='owner-token'), [COMMIT])
        self.assertEqual(self.http.get.call_args.kwargs['headers']['Authorization'], 'token owner-token')

    def test_http_failure_and_redirect_are_not_commit_lists(self):
        for status in (302, 403, 404, 500):
            with self.subTest(status=status):
                self.http.get.return_value = self.response(status, {'message': 'GitHub error'})
                with self.assertRaisesRegex(trigger.GitHubRequestError, 'HTTP %s' % status):
                    trigger.get_commits(COMMITS_URL, github_app=self.app)

    def test_invalid_json_and_commit_shapes(self):
        for body in ({'message': 'error'}, ['not a commit'], [{'sha': HEAD}]):
            with self.subTest(body=body):
                self.http.get.return_value = self.response(data=body)
                with self.assertRaisesRegex(trigger.GitHubRequestError, 'Invalid .* response'):
                    trigger.get_commits(COMMITS_URL, github_app=self.app)
        self.http.get.return_value.json.side_effect = ValueError('not JSON')
        with self.assertRaises(trigger.GitHubRequestError):
            trigger.get_commits(COMMITS_URL, github_app=self.app)

    def test_network_errors_do_not_expose_request_credentials(self):
        self.http.get.side_effect = trigger.requests.Timeout('installation-token')
        with self.assertRaisesRegex(trigger.GitHubRequestError, r'failed \(Timeout\)$'):
            trigger.get_commits(COMMITS_URL, github_app=self.app)

    def test_untrusted_endpoint_rejected_before_token_is_obtained(self):
        for url in ('https://other.test/repos/bdh/rms/pulls/6839/commits',
                    COMMITS_URL.replace('https:', 'http:'),
                    API + '/repos/bdh/rms/contents/file',
                    COMMITS_URL + '?access_token=bad',
                    COMMITS_URL.replace('/bdh/', '/../')):
            with self.subTest(url=url):
                with self.assertRaises(trigger.GitHubRequestError):
                    trigger.get_commits(url, github_app=self.app)
        self.http.get.assert_not_called()
        self.app.get_token.assert_not_called()

    def test_untrusted_or_repeated_pagination_stops_before_second_request(self):
        for url in ('https://other.test/page', COMMITS_URL.replace('/6839/', '/6840/'),
                    COMMITS_URL + '?per_page=100'):
            with self.subTest(url=url):
                self.http.get.reset_mock()
                self.http.get.return_value = self.response(next_url=url)
                with self.assertRaises(trigger.GitHubRequestError):
                    trigger.get_commits(COMMITS_URL, github_app=self.app)
                self.http.get.assert_called_once()


class PullRequestTest(unittest.TestCase):
    def setUp(self):
        context = trigger.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        g.db = mock.Mock()
        self.db = g.db
        self.handler = trigger.Trigger()
        self.handler.execute = mock.Mock(side_effect=self.execute_sql)
        self.handler.get_owner_token = mock.Mock(return_value='owner-token')
        self.handler.has_active_build = mock.Mock(return_value=False)
        self.handler.create_build = mock.Mock(return_value='build-id')
        self.handler.create_job = mock.Mock()
        get_app = mock.patch('trigger.get_github_app')
        self.get_app = get_app.start()
        self.addCleanup(get_app.stop)
        commits = mock.patch('trigger.get_commits', return_value=[COMMIT])
        self.get_commits = commits.start()
        self.addCleanup(commits.stop)
        sleep = mock.patch('trigger.eventlet.sleep')
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)
        self.event = {'action': 'synchronize',
                      'repository': {'id': 123, 'full_name': 'bdh/rms', 'private': True,
                                     'clone_url': 'https://github.example.test/bdh/rms.git',
                                     'ssh_url': 'git@github.example.test:bdh/rms.git'},
                      'pull_request': {'id': 456, 'number': 6839, 'title': 'PR', 'html_url': 'pr-url',
                                       'commits_url': COMMITS_URL, 'statuses_url': 'statuses-url',
                                       'head': {'sha': HEAD, 'ref': 'fix-rms', 'repo': {'fork': False}},
                                       'base': {'label': 'bdh:master', 'ref': 'master', 'sha': 'b' * 40,
                                                'repo': {'clone_url': 'base-url'}},
                                       'labels': [{'name': 'TENANT_TEST'}], 'draft': False}}

    @staticmethod
    def execute_sql(stmt, args=None, fetch=True):
        if 'FROM repository' in stmt:
            return [['repo-id', 'project-id']]
        if 'SELECT build_on_push' in stmt:
            return [[True]]
        if 'SELECT id FROM pull_request' in stmt:
            return []
        if 'INSERT INTO pull_request' in stmt:
            return [['pr-id']]
        if not fetch:
            return None
        raise AssertionError('Unexpected database query: ' + stmt)

    def test_app_bypasses_owner_and_stores_pr_environment(self):
        self.assertEqual(self.handler.handle_pull_request(self.event)[1], 200)
        self.handler.get_owner_token.assert_not_called()
        self.get_commits.assert_called_once_with(COMMITS_URL, None, self.get_app.return_value)
        self.sleep.assert_not_called()
        insert = next(call for call in self.handler.execute.call_args_list
                      if 'INSERT INTO "commit"' in call.args[0])
        # The same upsert attaches PR metadata to a commit created by a push event.
        self.assertIn('SET pull_request_id = %s, env = %s', insert.args[0])
        self.assertEqual(insert.args[1][-2], 'pr-id')
        env = json.loads(insert.args[1][-1])
        self.assertEqual(env['GITHUB_PULL_REQUEST_NUMBER'], 6839)
        self.assertEqual(env['GITHUB_PULL_REQUEST_LABELS'], 'TENANT_TEST')
        self.assertFalse(env['GITHUB_PULL_REQUEST_DRAFT'])
        self.handler.create_job.assert_called_once_with(
            HEAD, self.event['repository']['ssh_url'], 'build-id', 'project-id', None,
            env=insert.args[1][-1], fork=False)
        self.db.commit.assert_called_once()

    def test_disabled_app_uses_owner(self):
        self.get_app.return_value = None
        self.assertEqual(self.handler.handle_pull_request(self.event)[1], 200)
        self.handler.get_owner_token.assert_called_once_with(123)
        self.get_commits.assert_called_once_with(COMMITS_URL, 'owner-token', None)

    def test_api_or_app_failure_does_not_write_metadata_or_fall_back(self):
        for error in (trigger.GitHubRequestError('HTTP 403'), trigger.GitHubAppError('token failed')):
            with self.subTest(error=error):
                self.get_commits.side_effect = error
                self.assertEqual(self.handler.handle_pull_request(self.event)[1], 502)
        self.handler.get_owner_token.assert_not_called()
        self.assertFalse(any('INSERT' in call.args[0] for call in self.handler.execute.call_args_list))
        self.handler.create_build.assert_not_called()
        self.db.commit.assert_not_called()

    def test_existing_active_build_gets_metadata_without_duplicate_build(self):
        self.handler.has_active_build.return_value = True
        self.assertEqual(self.handler.handle_pull_request(self.event)[1], 200)
        self.assertTrue(any('INSERT INTO "commit"' in call.args[0]
                            for call in self.handler.execute.call_args_list))
        self.handler.create_build.assert_not_called()
        self.handler.create_job.assert_not_called()
        self.db.commit.assert_called_once()

    def test_head_not_yet_visible_retries(self):
        self.get_commits.side_effect = [[], [COMMIT]]
        self.assertEqual(self.handler.handle_pull_request(self.event)[1], 200)
        self.assertEqual(self.get_commits.call_count, 2)
        self.sleep.assert_called_once_with(1)

    def test_missing_head_never_creates_build(self):
        self.get_commits.return_value = []
        self.assertEqual(self.handler.handle_pull_request(self.event)[1], 500)
        self.assertEqual(self.get_commits.call_count, 3)
        self.handler.create_build.assert_not_called()
        self.db.commit.assert_not_called()


if __name__ == '__main__':
    with open('results.xml', 'wb') as output:
        unittest.main(testRunner=xmlrunner.XMLTestRunner(output=output))
