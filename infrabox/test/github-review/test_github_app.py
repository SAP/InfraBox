import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from pyinfraboxutils.github_app import GitHubApp, GitHubAppError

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
        self.http.post.return_value = self.response(201, token='app-token', expires_at='2026-12-04T01:00:00Z')
        self.app = GitHubApp(API, str(self.directory), session=self.http)

    @staticmethod
    def response(code, **data):
        response = Mock(status_code=code)
        response.json.return_value = data
        return response

    def test_jwt_identity_signature_and_installation_token_request(self):
        self.assertEqual(self.app.get_token(), 'app-token')
        args, kwargs = self.http.post.call_args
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
        self.app.get_token()
        self.app.get_token()
        self.assertEqual(self.http.post.call_count, 1)
        self.clock.return_value = self.now + 3550
        self.http.post.return_value = self.response(201, token='renewed', expires_at='2026-12-04T02:00:00Z')
        self.assertEqual(self.app.get_token(), 'renewed')
        self.assertEqual(self.http.post.call_count, 2)

    def test_secret_rotation_invalidates_cached_token(self):
        self.app.get_token()
        (self.directory / 'installation_id').write_text('789')
        self.app.get_token()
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

    def test_credentials_are_not_sent_to_other_hosts_or_endpoints(self):
        for url in ('https://evil.example.com/statuses/' + 'a' * 40,
                    API + '/repos/team/repo/issues', STATUS + '?redirect=1',
                    STATUS.replace('https://', 'http://'),
                    STATUS.replace('github.example.com', 'user@github.example.com')):
            with self.subTest(url=url), self.assertRaises(GitHubAppError):
                self.app.post_status(url, {'state': 'success'})
        self.http.post.assert_not_called()

    def test_failed_token_request_does_not_expose_response_or_credentials(self):
        self.http.post.return_value = self.response(403, token='sensitive-response')
        with self.assertRaisesRegex(GitHubAppError, 'HTTP 403') as error:
            self.app.get_token()
        self.assertNotIn('sensitive-response', str(error.exception))
        self.assertNotIn(self.pem, str(error.exception))

    def test_expired_token_response_is_rejected(self):
        self.http.post.return_value = self.response(201, token='expired', expires_at='2026-12-03T23:59:59Z')
        with self.assertRaises(GitHubAppError):
            self.app.get_token()


if __name__ == '__main__':
    unittest.main()
