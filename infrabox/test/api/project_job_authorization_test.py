"""Project/job binding regressions using real handlers and Flask context."""
import importlib.util
import logging
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask, g
from werkzeug.exceptions import HTTPException


def _load_handlers():
    source = Path(__file__).resolve().parents[3] / 'src'
    package = types.ModuleType('pyinfraboxutils')
    package.__path__ = [str(source / 'pyinfraboxutils')]
    package.get_logger = logging.getLogger
    package.get_env = lambda *args: ''
    package.dbpool = MagicMock()
    db = types.ModuleType('pyinfraboxutils.db')
    db.DB = MagicMock()
    db.connect_db = MagicMock()
    token = types.ModuleType('pyinfraboxutils.token')
    token.decode = MagicMock()
    token.encode_user_token = MagicMock()
    storage = types.ModuleType('pyinfraboxutils.storage')
    storage.storage = MagicMock()
    utils = types.ModuleType('pyinfrabox.utils')
    utils.validate_uuid = MagicMock()
    pyinfrabox = types.ModuleType('pyinfrabox')
    pyinfrabox.__path__ = [str(source / 'pyinfrabox')]
    api_module = types.ModuleType('pyinfraboxutils.ibrestplus')
    api_module.api = MagicMock()
    api_module.api.namespace.return_value.route.side_effect = (
        lambda *args, **kwargs: lambda resource: resource)
    api_module.api.response.side_effect = lambda *args, **kwargs: lambda value: value
    api_module.api.marshal_list_with.side_effect = lambda *args, **kwargs: lambda value: value
    api_module.response_model = {}
    rest = types.ModuleType('flask_restx')
    rest.Resource = object
    rest.fields = types.SimpleNamespace(String=str)
    modules = {'pyinfraboxutils': package, 'pyinfraboxutils.db': db,
               'pyinfraboxutils.token': token, 'pyinfraboxutils.storage': storage,
               'pyinfrabox': pyinfrabox, 'pyinfrabox.utils': utils,
               'pyinfraboxutils.ibrestplus': api_module, 'flask_restx': rest}
    with patch.dict(sys.modules, modules):
        spec = importlib.util.spec_from_file_location(
            'project_job_ibflask_under_test', source / 'pyinfraboxutils/ibflask.py')
        framework = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(framework)
        with patch.dict(sys.modules, {'pyinfraboxutils.ibflask': framework}):
            spec = importlib.util.spec_from_file_location(
                'project_job_handlers_under_test', source / 'api/handlers/projects/jobs.py')
            handlers = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(handlers)
    return handlers


handlers = _load_handlers()


class TestProjectJobAuthorization(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.context = self.app.test_request_context('/')
        self.context.push()
        self.addCleanup(self.context.pop)
        g.db = MagicMock()
        g.token = {'type': 'user', 'user': {'id': 'user'}}

    def test_foreign_job_console_is_rejected_before_reading_logs(self):
        g.db.execute_one.return_value = None
        with self.assertRaises(HTTPException) as error:
            handlers.Console().get(project_id='own-project', job_id='foreign-job')
        self.assertEqual(error.exception.code, 404)
        self.assertEqual(g.db.execute_one.call_args.args[1], ['foreign-job', 'own-project'])
        g.db.execute_one_dict.assert_not_called()
        g.db.execute_many_dict.assert_not_called()

    def test_foreign_job_abort_is_rejected_without_writing(self):
        g.db.execute_one.return_value = None
        with self.assertRaises(HTTPException) as error:
            handlers.JobAbort().get(project_id='own-project', job_id='foreign-job')
        self.assertEqual(error.exception.code, 404)
        g.db.execute.assert_not_called()
        g.db.commit.assert_not_called()

    def test_missing_job_is_rejected(self):
        g.db.execute_one.return_value = None
        for resource in (handlers.Console, handlers.JobAbort):
            with self.subTest(resource=resource):
                with self.assertRaises(HTTPException) as error:
                    resource().get(project_id='project', job_id='missing-job')
                self.assertEqual(error.exception.code, 404)

    def test_project_member_can_read_stored_console(self):
        g.db.execute_one.return_value = ['job']
        g.db.execute_one_dict.return_value = {'console': 'stored log'}
        response = handlers.Console().get(project_id='project', job_id='job')
        self.assertEqual(response.get_data(as_text=True), 'stored log')
        g.db.execute_many_dict.assert_not_called()

    def test_project_member_can_read_running_console(self):
        g.db.execute_one.return_value = ['job']
        g.db.execute_one_dict.return_value = {'console': None}
        g.db.execute_many_dict.return_value = [{'output': 'first line\n'}, {'output': 'second line\n'}]
        response = handlers.Console().get(project_id='project', job_id='job')
        self.assertEqual(response.get_data(as_text=True), 'first line\nsecond line\n')

    def test_project_member_can_abort_own_job(self):
        g.db.execute_one.return_value = ['job']
        response = handlers.JobAbort().get(project_id='project', job_id='job')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(g.db.execute.call_args.args[1], ['job', 'user'])
        g.db.commit.assert_called_once()


if __name__ == '__main__':
    unittest.main()
