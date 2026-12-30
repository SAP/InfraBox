"""Authentication regression tests without a live database or server startup."""
import importlib.util
import inspect
import os
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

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
              path='/api/v1/mcp/projects/test-project', collaborator=True):
        headers = {'Authorization': header} if header else {}
        with self.app.test_request_context(path, headers=headers):
            g.db = MagicMock()
            g.db.execute_one_dict.return_value = row
            g.db.execute_one.return_value = [1] if collaborator else None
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

    def test_token_does_not_exceed_the_projects_of_its_owner(self):
        for enabled_projects in ({}, {'allowed-project': None, 'other-project': None}):
            with self.subTest(enabled_projects=enabled_projects):
                row = dict(self.row, enabled_projects=enabled_projects, allow_trigger=True)
                result = self._call('Bearer ' + self.token, row=row, collaborator=False)
                self.assertFalse(result['allowed'])
                self.assertFalse(result['outside_scope'])
                result = self._call('Bearer ' + self.token, row=row)
                self.assertTrue(result['allowed'])
                self.assertTrue(result['outside_scope'])

    def test_removed_collaborator_loses_access_with_the_same_token(self):
        for scope in ({}, {'allowed-project': None}):
            with self.subTest(scope=scope):
                row = dict(self.row, enabled_projects=scope, allow_trigger=True)
                before = self._call('Bearer ' + self.token, row=row)
                after = self._call('Bearer ' + self.token, row=row, collaborator=False)
                self.assertTrue(before['allowed'])
                self.assertFalse(after['allowed'])

    def test_membership_is_checked_for_the_token_owner(self):
        with self.app.test_request_context('/'):
            g.db = MagicMock()
            g.db.execute_one.return_value = [1]
            g.mcp_token_user_id = 'token-owner'
            g.mcp_enabled_projects = {}
            g.token = {'type': 'mcp', 'user': {'id': 'different-user'}}
            self.assertTrue(auth.check_project_access_mcp('allowed-project'))
            self.assertEqual(g.db.execute_one.call_args.args[1],
                             ['token-owner', 'allowed-project'])

    def test_database_failure_does_not_grant_project_access(self):
        with self.app.test_request_context('/'):
            g.db = MagicMock()
            g.db.execute_one.side_effect = RuntimeError('database unavailable')
            g.mcp_token_user_id = 'test-user'
            g.mcp_enabled_projects = {}
            with self.assertRaises(RuntimeError):
                auth.check_project_access_mcp('allowed-project')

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


def _load_project_routes():
    """Load real handlers and authentication without server startup or Redis."""
    source = Path(__file__).resolve().parents[3] / 'src'
    modules = {}
    for name, directory in [('api', 'api'), ('api.handlers', 'api/handlers'),
                            ('api.handlers.mcp', 'api/handlers/mcp')]:
        module = types.ModuleType(name)
        module.__path__ = [str(source / directory)]
        modules[name] = module

    class Namespace:
        def route(self, *args, **kwargs):
            return lambda resource: resource

    rest = types.ModuleType('flask_restx')
    rest.Resource = object
    api_module = types.ModuleType('pyinfraboxutils.ibrestplus')
    api_module.api = types.SimpleNamespace(namespace=lambda *args, **kwargs: Namespace())
    rate = types.ModuleType('api.handlers.mcp.rate_limit')
    rate.mcp_rate_limit = lambda endpoint: lambda function: function
    audit = types.ModuleType('api.handlers.mcp.audit')
    audit.audit_mcp = lambda *args, **kwargs: None
    pagination = types.ModuleType('api.handlers.mcp.pagination')
    pagination.parse_pagination = lambda: (50, 0)
    pagination.page = lambda *args: args
    modules.update({'flask_restx': rest, 'pyinfraboxutils.ibrestplus': api_module,
                    'api.handlers.mcp.auth': auth, 'api.handlers.mcp.rate_limit': rate,
                    'api.handlers.mcp.audit': audit,
                    'api.handlers.mcp.pagination': pagination})
    routes = []
    with patch.dict(sys.modules, modules):
        for name in ('projects', 'builds', 'jobs'):
            spec = importlib.util.spec_from_file_location(
                'membership_routes_' + name, source / 'api/handlers/mcp/routes' / (name + '.py'))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            for resource_name, resource in vars(module).items():
                if not resource_name.startswith('MCP') or not isinstance(resource, type):
                    continue
                for method in ('get', 'post', 'delete'):
                    handler = getattr(resource, method, None)
                    if handler and 'project_id' in inspect.signature(handler).parameters:
                        routes.append((resource_name, handler))
    return routes


class TestMcpProjectRouteMembership(unittest.TestCase):
    def test_all_project_routes_reject_nonmembers_with_valid_tokens(self):
        app = Flask(__name__)
        routes = _load_project_routes()
        self.assertEqual(len(routes), 16)
        for scope in ({}, {'target-project': None}):
            for name, handler in routes:
                with self.subTest(scope=scope, route=name):
                    with app.test_request_context('/api/v1/mcp/projects/target-project',
                            headers={'Authorization': 'Bearer ib_mcp_' + 'a' * 48}):
                        g.db = MagicMock()
                        g.db.execute_one_dict.return_value = {
                            'token_id': 'a' * 16, 'user_id': 'nonmember',
                            'enabled_projects': scope, 'allow_trigger': True,
                            'expires_at': datetime.utcnow() + timedelta(days=1), 'revoked_at': None,
                        }
                        g.db.execute_one.return_value = None
                        parameters = inspect.signature(handler).parameters
                        kwargs = {'project_id': 'target-project'}
                        kwargs.update({key: 'foreign-' + key for key in ('build_id', 'job_id')
                                       if key in parameters})
                        with self.assertRaises(HTTPException) as error:
                            handler(None, **kwargs)
                        self.assertEqual(error.exception.code, 403)
                        g.db.execute_many_dict.assert_not_called()
                        # Authentication may update last_used_at; denied handlers
                        # must not reach any business writes.
                        for call in g.db.execute.call_args_list:
                            self.assertIn('UPDATE mcp_token SET last_used_at', call.args[0])


if __name__ == '__main__':
    unittest.main()
