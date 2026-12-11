import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import jwt
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from pyinfraboxutils.github_app import GitHubApp, GitHubAppError, GitHubAppTransientError

API = 'https://github.example.com/api/v3'
STATUS = API + '/repos/team/repo/statuses/' + 'a' * 40


class GitHubAppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.pem = cls.key.private_bytes(serialization.Encoding.PEM,
                                       serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()).decode()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        for name, value in {'app_id': '123', 'installation_id': '456', 'private_key': self.pem}.items():
            (self.directory / name).write_text(value)
        self.now = datetime(2026, 12, 4, tzinfo=timezone.utc).timestamp()
        clock = patch('pyinfraboxutils.github_app.time.time', return_value=self.now)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.http = Mock()
        self.http.get.return_value = self.response(200, id=456)
        self.http.post.return_value = self.response(201, token='app-token', expires_at='2026-12-04T01:00:00Z')
        self.app = GitHubApp(API, str(self.directory), session=self.http)

    @staticmethod
    def response(code, **data):
        response = Mock(status_code=code, headers={})
        response.json.return_value = data
        return response

    def test_pr_read_token_has_single_repository_scope_and_does_not_share_service_cache(self):
        self.app.get_token('team/repo')
        self.http.post.return_value = self.response(
            201, token='pr-token', expires_at='2026-12-04T01:00:00Z')
        for _ in range(2):
            self.assertEqual(self.app.get_pull_requests_token('TEAM/Repo'), 'pr-token')
            args, kwargs = self.http.post.call_args
            self.assertEqual(args[0], API + '/app/installations/456/access_tokens')
            self.assertEqual(kwargs['json'], {'repositories': ['repo'],
                                             'permissions': {'pull_requests': 'read'}})
            self.assertFalse(kwargs['allow_redirects'])
        self.assertEqual(self.http.post.call_count, 3)
        self.assertEqual(self.http.get.call_count, 3)
        self.assertEqual(self.app.get_token('team/repo'), 'app-token')
        self.assertEqual(self.http.post.call_count, 3)

    def test_pr_token_validates_repository_and_propagates_permission_and_transient_errors(self):
        with self.assertRaisesRegex(GitHubAppError, 'Invalid GitHub repository'):
            self.app.get_pull_requests_token('team/repo/other')
        self.http.get.assert_not_called()
        for status, error in ((403, GitHubAppError), (503, GitHubAppTransientError)):
            with self.subTest(status=status):
                self.http.post.return_value = self.response(status, token='never-log-this')
                with self.assertRaises(error) as caught:
                    self.app.get_pull_requests_token('team/repo')
                self.assertNotIn('never-log-this', str(caught.exception))
                self.assertIn(str(status), str(caught.exception))

    def test_jwt_identity_signature_and_installation_token_request(self):
        self.assertEqual(self.app.get_token('team/repo'), 'app-token')
        lookup_args, lookup_kwargs = self.http.get.call_args
        self.assertEqual(lookup_args[0], API + '/repos/team/repo/installation')
        args, kwargs = self.http.post.call_args
        self.assertEqual(lookup_kwargs, {key: value for key, value in kwargs.items() if key != 'json'})
        self.assertEqual(args[0], API + '/app/installations/456/access_tokens')
        encoded = kwargs['headers']['Authorization'].split(' ', 1)[1]
        claims = jwt.decode(encoded, self.key.public_key(), algorithms=['RS256'],
                            options={'verify_exp': False, 'verify_iat': False})
        self.assertEqual(claims['iss'], '123')
        self.assertEqual(claims['iat'], self.now - 60)
        self.assertLessEqual(claims['exp'], self.now + 600)
        self.assertFalse(kwargs['allow_redirects'])
        self.assertTrue(kwargs['verify'])

    def test_token_is_cached_and_refreshed_before_expiry(self):
        self.app.get_token('team/repo')
        self.app.get_token('TEAM/Repo')
        self.assertEqual(self.http.get.call_count, 1)
        self.assertEqual(self.http.post.call_count, 1)
        self.clock.return_value = self.now + 3550
        self.http.post.return_value = self.response(201, token='renewed', expires_at='2026-12-04T02:00:00Z')
        self.assertEqual(self.app.get_token('team/repo'), 'renewed')
        self.assertEqual(self.http.post.call_count, 2)

    def test_secret_rotation_invalidates_cached_token(self):
        rotated_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        rotated_pem = rotated_key.private_bytes(serialization.Encoding.PEM,
                                                serialization.PrivateFormat.PKCS8,
                                                serialization.NoEncryption()).decode()
        self.http.get.side_effect = lambda url, **kwargs: self.response(
            200, id=456 if '/team/' in url else 789)
        for name, value in (('app_id', '789'), ('private_key', rotated_pem)):
            with self.subTest(name=name):
                self.app.get_token('team/repo')
                self.app.get_token('other/repo')
                self.http.get.reset_mock()
                self.http.post.reset_mock()
                (self.directory / name).write_text(value)
                self.app.get_token('team/repo')
                self.app.get_token('other/repo')
                self.assertEqual(self.http.get.call_count, 2)
                self.assertEqual(self.http.post.call_count, 2)

    def test_existing_installation_id_is_ignored_and_not_required(self):
        (self.directory / 'installation_id').write_text('999')
        self.app.get_token('team/repo')
        self.assertEqual(self.http.post.call_args.args[0], API + '/app/installations/456/access_tokens')
        (self.directory / 'installation_id').unlink()
        self.app.get_token('team/repo', force=True)

    def test_two_organizations_use_separate_tokens_for_statuses(self):
        self.http.get.side_effect = [self.response(200, id=456), self.response(200, id=789)]
        self.http.post.side_effect = [
            self.response(201, token='team-token', expires_at='2026-12-04T01:00:00Z'),
            self.response(201),
            self.response(201, token='other-token', expires_at='2026-12-04T01:00:00Z'),
            self.response(201), self.response(201),
        ]
        self.app.post_status(STATUS, {'state': 'pending'})
        self.app.post_status(STATUS.replace('/team/', '/other/'), {'state': 'success'})
        self.app.post_status(STATUS, {'state': 'success'})
        calls = self.http.post.call_args_list
        self.assertEqual(calls[0].args[0], API + '/app/installations/456/access_tokens')
        self.assertEqual(calls[2].args[0], API + '/app/installations/789/access_tokens')
        self.assertEqual([calls[i].kwargs['headers']['Authorization'] for i in (1, 3, 4)],
                         ['Bearer team-token', 'Bearer other-token', 'Bearer team-token'])
        self.assertEqual(self.http.get.call_count, 2)

    def test_repositories_in_one_installation_share_a_token(self):
        self.app.get_token('team/repo')
        self.app.get_token('team/second')
        self.assertEqual(self.http.get.call_count, 2)
        self.assertEqual(self.http.post.call_count, 1)
        self.clock.return_value = self.now + 301
        self.app.get_token('team/repo')
        self.assertEqual(self.http.get.call_count, 3)
        self.assertEqual(self.http.post.call_count, 1)

    def test_discovery_expiry_detects_new_installation(self):
        self.app.get_token('team/repo')
        self.http.get.return_value = self.response(200, id=789)
        self.http.post.return_value = self.response(201, token='new-installation',
                                                   expires_at='2026-12-04T01:00:00Z')
        self.clock.return_value = self.now + 301
        self.assertEqual(self.app.get_token('team/repo'), 'new-installation')
        self.assertEqual(self.http.post.call_args.args[0], API + '/app/installations/789/access_tokens')

    def test_unauthorized_status_refreshes_once(self):
        self.http.post.side_effect = [
            self.response(201, token='first', expires_at='2026-12-04T01:00:00Z'),
            self.response(401),
            self.response(201, token='second', expires_at='2026-12-04T01:00:00Z'),
            self.response(201),
        ]
        self.assertEqual(self.app.post_status(STATUS, {'state': 'success'}).status_code, 201)
        calls = self.http.post.call_args_list
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[1].kwargs['headers']['Authorization'], 'Bearer first')
        self.assertEqual(calls[3].kwargs['headers']['Authorization'], 'Bearer second')
        self.assertEqual(self.http.get.call_count, 2)

    def test_404_rediscovers_installation_and_stops_after_one_retry(self):
        self.http.get.side_effect = [self.response(200, id=456), self.response(200, id=789)]
        self.http.post.side_effect = [
            self.response(201, token='first', expires_at='2026-12-04T01:00:00Z'),
            self.response(404),
            self.response(201, token='second', expires_at='2026-12-04T01:00:00Z'),
            self.response(404),
        ]
        self.assertEqual(self.app.post_status(STATUS, {'state': 'success'}).status_code, 404)
        self.assertEqual(self.http.get.call_count, 2)
        self.assertEqual(self.http.post.call_args_list[2].args[0],
                         API + '/app/installations/789/access_tokens')

    def test_lookup_failure_never_uses_global_or_cached_installation(self):
        self.app.get_token('team/repo')
        self.http.post.reset_mock()
        for status in (301, 401, 403, 404, 500):
            self.http.get.return_value = self.response(status, message='sensitive-response')
            with self.subTest(status=status), self.assertRaisesRegex(
                    GitHubAppError, 'installation request HTTP %s' % status) as error:
                self.app.get_token('other/repo')
            self.assertNotIn('sensitive-response', str(error.exception))
        self.http.post.assert_not_called()

    def test_failed_rediscovery_does_not_reuse_stale_token(self):
        self.app.get_token('team/repo')
        self.http.get.return_value = self.response(404)
        with self.assertRaises(GitHubAppError):
            self.app.get_token('team/repo', force=True)
        self.http.get.return_value = self.response(200, id=456)
        self.http.post.return_value = self.response(201, token='fresh-token',
                                                   expires_at='2026-12-04T01:00:00Z')
        self.assertEqual(self.app.get_token('team/repo'), 'fresh-token')
        self.assertEqual(self.http.get.call_count, 3)
        self.assertEqual(self.http.post.call_count, 2)

    def test_forbidden_status_does_not_retry_authentication(self):
        self.http.post.side_effect = [
            self.response(201, token='app-token', expires_at='2026-12-04T01:00:00Z'),
            self.response(403),
        ]
        self.assertEqual(self.app.post_status(STATUS, {'state': 'success'}).status_code, 403)
        self.assertEqual(self.http.get.call_count, 1)
        self.assertEqual(self.http.post.call_count, 2)

    def test_invalid_installation_response(self):
        for data in (None, [], {}, {'id': '456'}, {'id': True}, {'id': 0}, {'id': -1}):
            self.http.get.return_value.json.return_value = data
            with self.subTest(data=data), self.assertRaisesRegex(GitHubAppError, 'Invalid .* response'):
                self.app.get_token('team/repo')
        self.http.get.return_value.json.side_effect = ValueError('sensitive-response')
        with self.assertRaisesRegex(GitHubAppError, 'Invalid .* response'):
            self.app.get_token('team/repo')
        self.http.post.assert_not_called()

    def test_lookup_network_errors_are_sanitized(self):
        self.http.get.side_effect = requests.Timeout('sensitive-request')
        with self.assertRaisesRegex(GitHubAppError, r'failed \(Timeout\)$'):
            self.app.get_token('team/repo')
        self.http.post.assert_not_called()

    def test_credentials_are_not_sent_to_other_hosts_or_endpoints(self):
        for url in ('https://evil.example.com/statuses/' + 'a' * 40,
                    API + '/repos/team/repo/issues', STATUS + '?redirect=1',
                    STATUS.replace('/repo/', '/../'), STATUS.replace('/team/', '/%2e%2e/'),
                    STATUS.replace('/repo/', '/repo%2fother/'), STATUS + '#fragment',
                    STATUS.replace('https://', 'http://'),
                    STATUS.replace('github.example.com', 'user@github.example.com')):
            with self.subTest(url=url), self.assertRaises(GitHubAppError):
                self.app.post_status(url, {'state': 'success'})
        self.http.post.assert_not_called()
        self.http.get.assert_not_called()

    def test_invalid_repository_is_rejected_before_authentication(self):
        for repository in ('team/..', '../repo', 'team/repo/issues', 'team/repo?foo=1',
                           'team/%2e%2e', 'team/repo#fragment', 'https://other.test/repo'):
            with self.subTest(repository=repository), self.assertRaises(GitHubAppError):
                self.app.get_token(repository)
        self.http.get.assert_not_called()
        self.http.post.assert_not_called()

    def test_failed_token_request_does_not_expose_response_or_credentials(self):
        self.http.post.return_value = self.response(403, token='sensitive-response')
        with self.assertRaisesRegex(GitHubAppError, 'HTTP 403') as error:
            self.app.get_token('team/repo')
        self.assertNotIn('sensitive-response', str(error.exception))
        self.assertNotIn(self.pem, str(error.exception))

    def test_expired_token_response_is_rejected(self):
        self.http.post.return_value = self.response(201, token='expired', expires_at='2026-12-03T23:59:59Z')
        with self.assertRaises(GitHubAppError):
            self.app.get_token('team/repo')

    def test_job_tokens_are_fresh_scoped_and_do_not_replace_service_token(self):
        self.app.get_token('team/repo')
        self.http.post.return_value = self.response(201, token='contents-token',
                                                   expires_at='2026-12-04T01:00:00Z')
        for _ in range(2):
            self.assertEqual(self.app.get_contents_token('TEAM/Repo', ['team/dep', 'TEAM/Dep']),
                             'contents-token')
        self.assertEqual(self.http.get.call_count, 3)
        self.assertEqual(self.http.post.call_count, 3)
        for call in self.http.post.call_args_list[1:]:
            self.assertEqual(call.args[0], API + '/app/installations/456/access_tokens')
            self.assertEqual(call.kwargs['json'],
                             {'repositories': ['dep'], 'permissions': {'contents': 'read'}})
            self.assertFalse(call.kwargs['allow_redirects'])
        self.assertEqual(self.app.get_token('team/repo'), 'app-token')
        self.assertEqual(self.http.post.call_count, 3)

    def test_cross_owner_tokens_are_scoped_fresh_and_isolated_from_service_cache(self):
        self.app.get_token('team/repo')
        self.http.reset_mock()
        self.http.get.side_effect = lambda url, **kwargs: self.response(
            200, id=789 if '/personal/' in url else 456)
        self.http.post.side_effect = lambda url, **kwargs: self.response(
            201, token='personal-token' if '/789/' in url else 'team-token',
            expires_at='2026-12-04T01:00:00Z')
        for _ in range(2):
            self.assertEqual(self.app.get_contents_tokens(
                ['team/dep', 'TEAM/Dep', 'personal/bus', 'team/second']),
                {'team/dep': 'team-token', 'team/second': 'team-token',
                 'personal/bus': 'personal-token'})
        self.assertEqual(self.http.get.call_count, 4)
        self.assertEqual(self.http.post.call_count, 4)
        for call in self.http.post.call_args_list:
            names = ['bus'] if '/789/' in call.args[0] else ['dep', 'second']
            self.assertEqual(call.kwargs['json'],
                             {'repositories': names, 'permissions': {'contents': 'read'}})
            self.assertFalse(call.kwargs['allow_redirects'])
        self.assertEqual(self.app.get_token('team/repo'), 'app-token')
        self.assertEqual(self.http.post.call_count, 4)

    def test_cross_owner_invalid_scope_fails_before_requests(self):
        for scope in (None, [], 'team/dep', [None], ['team/..'], ['team/dep'] * 501):
            with self.subTest(scope=scope), self.assertRaises(GitHubAppError):
                self.app.get_contents_tokens(scope)
        self.http.get.assert_not_called()
        self.http.post.assert_not_called()

    def test_cross_owner_lookup_failure_does_not_mint_partial_tokens(self):
        self.http.get.side_effect = [self.response(200, id=789), self.response(404)]
        with self.assertRaisesRegex(GitHubAppError, 'HTTP 404'):
            self.app.get_contents_tokens(['team/dep', 'personal/bus'])
        self.http.post.assert_not_called()

    def test_cross_owner_mint_failure_does_not_return_partial_tokens(self):
        self.http.get.side_effect = [self.response(200, id=789), self.response(200, id=456)]
        self.http.post.side_effect = [self.response(
            201, token='partial-secret', expires_at='2026-12-04T01:00:00Z'),
            self.response(403, message='sensitive-response')]
        with self.assertRaisesRegex(GitHubAppError, 'HTTP 403') as error:
            self.app.get_contents_tokens(['team/dep', 'personal/bus'])
        self.assertNotIn('secret', str(error.exception))
        self.assertNotIn('sensitive-response', str(error.exception))

    def test_job_tokens_use_project_installation(self):
        self.http.get.return_value = self.response(200, id=789)
        self.app.get_contents_token('other/repo', ['other/dep'])
        self.assertEqual(self.http.get.call_args.args[0], API + '/repos/other/repo/installation')
        self.assertEqual(self.http.post.call_args.args[0], API + '/app/installations/789/access_tokens')

    def test_job_token_requires_explicit_same_owner_repositories(self):
        for scope in (None, [], 'team/dep', ['other/dep'], ['team/..'], [None],
                      ['team/dep'] * 501, ['team/dep', 'other/dep']):
            with self.subTest(scope=scope), self.assertRaises(GitHubAppError):
                self.app.get_contents_token('team/repo', scope)
        self.http.get.assert_not_called()
        self.http.post.assert_not_called()

    def test_job_token_failure_never_returns_cached_service_token(self):
        self.app.get_token('team/repo')
        self.http.post.return_value = self.response(422, token='sensitive-response')
        with self.assertRaisesRegex(GitHubAppError, 'HTTP 422') as error:
            self.app.get_contents_token('team/repo', ['team/missing-dep'])
        self.assertNotIn('sensitive-response', str(error.exception))
        self.http.get.return_value = self.response(404)
        with self.assertRaisesRegex(GitHubAppError, 'HTTP 404'):
            self.app.get_contents_token('team/repo', ['team/dep'])

    def test_job_auth_http_errors_distinguish_retryable_from_permanent_failures(self):
        cases = [(429, {}, True), (500, {}, True), (502, {}, True), (503, {}, True),
                 (403, {'X-RateLimit-Remaining': '0'}, True),
                 (403, {'Retry-After': '60'}, True), (403, {}, False),
                 (403, {'X-RateLimit-Remaining': '100'}, False),
                 (401, {}, False), (404, {}, False), (422, {}, False)]
        for phase in ('lookup', 'mint'):
            for code, headers, transient in cases:
                with self.subTest(phase=phase, code=code, headers=headers):
                    self.http.get.return_value = self.response(200, id=456)
                    self.http.post.return_value = self.response(
                        201, token='app-token', expires_at='2026-12-04T01:00:00Z')
                    failure = self.response(code, message='sensitive-response')
                    failure.headers = headers
                    method = self.http.get if phase == 'lookup' else self.http.post
                    method.return_value = failure
                    with self.assertRaises(GitHubAppError) as error:
                        self.app.get_contents_token('team/repo', ['team/dep'])
                    expected = GitHubAppTransientError if transient else GitHubAppError
                    self.assertIs(type(error.exception), expected)
                    self.assertNotIn('sensitive-response', str(error.exception))

    def test_job_auth_network_failures_are_retryable_and_sanitized(self):
        for method in (self.http.get, self.http.post):
            for failure in (requests.ReadTimeout, requests.ConnectionError):
                with self.subTest(method=method, failure=failure):
                    method.side_effect = failure('sensitive-request')
                    with self.assertRaises(GitHubAppTransientError) as error:
                        self.app.get_contents_token('team/repo', ['team/dep'])
                    self.assertNotIn('sensitive-request', str(error.exception))
                    self.assertIn(failure.__name__, str(error.exception))
                    method.side_effect = None


if __name__ == '__main__':
    unittest.main()
