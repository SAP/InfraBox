"""Authentication regression tests without a live database or server startup."""
import importlib.util
import os
from datetime import datetime, timedelta
from pathlib import Path
import unittest
from unittest.mock import MagicMock

from flask import Flask, g
from werkzeug.exceptions import HTTPException


_SOURCE = Path(os.environ.get(
    'INFRABOX_MCP_AUTH_SOURCE',
    str(Path(__file__).resolve().parents[3] / 'src/api/handlers/mcp/auth.py'),
))
_SPEC = importlib.util.spec_from_file_location('mcp_auth_security_under_test', _SOURCE)
auth = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(auth)
_UNSET = object()


class TestMcpAuthenticationSecurity(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.token = 'ib_mcp_' + 'a' * 48
        self.row = {
            'token_id': 'a' * 16,
            'user_id': 'test-user',
            'enabled_projects': {'allowed-project': None},
            'allow_trigger': False,
            'expires_at': datetime.utcnow() + timedelta(days=1),
            'revoked_at': None,
        }

    def _call(self, header, row=None, identity=_UNSET,
              path='/api/v1/mcp/projects/test-project'):
        headers = {'Authorization': header} if header else {}
        with self.app.test_request_context(path, headers=headers):
            g.db = MagicMock()
            g.db.execute_one_dict.return_value = row
            g.db.execute_one.return_value = [1]
            g.token = {'type': 'mcp'} if identity is _UNSET else identity

            @auth.mcp_auth_required
            def protected_route():
                return {
                    'allowed': auth.check_project_access_mcp('allowed-project'),
                    'outside_scope': auth.check_project_access_mcp('other-project'),
                    'trigger': auth.check_trigger_access_mcp(),
                }

            return protected_route()

    def test_all_accepted_schemes_reject_malformed_mcp_tokens(self):
        for scheme in ('Bearer', 'bearer', 'token'):
            with self.subTest(scheme=scheme):
                with self.assertRaises(HTTPException) as error:
                    self._call(scheme + ' ib_mcp_x')
                self.assertEqual(error.exception.code, 401)

    def test_all_accepted_schemes_reject_unknown_mcp_tokens(self):
        for scheme in ('Bearer', 'bearer', 'token'):
            with self.subTest(scheme=scheme):
                with self.assertRaises(HTTPException) as error:
                    self._call(scheme + ' ' + self.token)
                self.assertEqual(error.exception.code, 401)

    def test_all_accepted_schemes_validate_token_and_enforce_scopes(self):
        for scheme in ('Bearer', 'bearer', 'token'):
            with self.subTest(scheme=scheme):
                result = self._call(scheme + ' ' + self.token, row=self.row)
                self.assertEqual(result, {'allowed': True, 'outside_scope': False, 'trigger': False})

    def test_all_accepted_schemes_reject_revoked_tokens(self):
        row = dict(self.row, revoked_at=datetime.utcnow())
        for scheme in ('Bearer', 'bearer', 'token'):
            with self.subTest(scheme=scheme):
                with self.assertRaises(HTTPException) as error:
                    self._call(scheme + ' ' + self.token, row=row)
                self.assertEqual(error.exception.code, 401)

    def test_all_accepted_schemes_reject_expired_tokens(self):
        row = dict(self.row, expires_at=datetime.utcnow() - timedelta(days=1))
        for scheme in ('Bearer', 'bearer', 'token'):
            with self.subTest(scheme=scheme):
                with self.assertRaises(HTTPException) as error:
                    self._call(scheme + ' ' + self.token, row=row)
                self.assertEqual(error.exception.code, 401)

    def test_placeholder_identity_cannot_fall_back_to_opa(self):
        with self.assertRaises(HTTPException) as error:
            self._call('Basic ib_mcp_x')
        self.assertEqual(error.exception.code, 401)

    def test_opa_authenticated_user_fallback_is_preserved(self):
        result = self._call('Bearer legacy-token', identity={'type': 'user', 'user': {'id': 'test-user'}})
        self.assertEqual(result, {'allowed': True, 'outside_scope': True, 'trigger': True})

    def test_session_identity_without_authorization_header_is_preserved(self):
        result = self._call(None, identity={'type': 'user', 'user': {'id': 'test-user'}})
        self.assertEqual(result, {'allowed': True, 'outside_scope': True, 'trigger': True})

    def test_validated_empty_scope_allows_current_collaborations(self):
        row = dict(self.row, enabled_projects={})
        for scheme in ('Bearer', 'bearer', 'token'):
            with self.subTest(scheme=scheme):
                result = self._call(scheme + ' ' + self.token, row=row)
                self.assertEqual(result, {'allowed': True, 'outside_scope': True, 'trigger': False})

    def test_missing_or_empty_identity_cannot_use_opa_fallback(self):
        for identity in (None, {}, {'type': None}):
            with self.subTest(identity=identity):
                with self.assertRaises(HTTPException) as error:
                    self._call(None, identity=identity)
                self.assertEqual(error.exception.code, 401)

    def test_extra_header_content_does_not_bypass_validation(self):
        for scheme in ('Bearer', 'bearer', 'token'):
            for header in (scheme + '  ' + self.token,
                           scheme + ' ' + self.token + ' extra'):
                with self.subTest(header=header):
                    with self.assertRaises(HTTPException) as error:
                        self._call(header, row=self.row)
                    self.assertEqual(error.exception.code, 401)

    def test_mcp_tokens_are_rejected_outside_mcp_data_paths(self):
        for scheme in ('Bearer', 'bearer', 'token'):
            with self.subTest(scheme=scheme):
                with self.assertRaises(HTTPException) as error:
                    self._call(scheme + ' ' + self.token, row=self.row, path='/api/v1/projects')
                self.assertEqual(error.exception.code, 403)

    def test_missing_mcp_state_does_not_grant_project_access(self):
        with self.app.test_request_context('/'):
            g.token = {'type': 'mcp'}
            self.assertFalse(auth.check_project_access_mcp('private-project'))

    def test_missing_mcp_state_does_not_grant_trigger_access(self):
        with self.app.test_request_context('/'):
            g.token = {'type': 'mcp'}
            self.assertFalse(auth.check_trigger_access_mcp())

    def test_missing_identity_does_not_grant_project_access(self):
        with self.app.test_request_context('/'):
            self.assertFalse(auth.check_project_access_mcp('private-project'))

    def test_missing_identity_does_not_grant_trigger_access(self):
        with self.app.test_request_context('/'):
            self.assertFalse(auth.check_trigger_access_mcp())


if __name__ == '__main__':
    unittest.main()
