import importlib.util
import mimetypes
import os
from io import BytesIO
from pathlib import Path
from types import ModuleType
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import requests
from flask import Flask, g
from flask_restx import Api
from werkzeug.exceptions import HTTPException


class ArchiveDownloadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Load the real handler without initializing database pools or cloud storage.
        app = Flask('archive-download-test')
        dependencies = {}
        for name, values in {
                # The loader also imports unrelated handlers that use this decorator.
                'pyinfraboxutils.ibflask': {
                    'OK': Mock(), 'check_job_belongs_to_project': lambda function: function},
                'pyinfraboxutils.ibrestplus': {'api': Api(app), 'response_model': {}},
                'pyinfraboxutils.storage': {'storage': Mock()},
                'pyinfraboxutils.token': {'encode_user_token': Mock()},
        }.items():
            module = ModuleType(name)
            module.__dict__.update(values)
            dependencies[name] = module
        source = Path(__file__).resolve().parents[3] / 'src/api/handlers/projects/jobs.py'
        spec = importlib.util.spec_from_file_location('archive_download_handler', source)
        cls.jobs = importlib.util.module_from_spec(spec)
        with patch.dict('sys.modules', dependencies):
            spec.loader.exec_module(cls.jobs)

    def setUp(self):
        self.app = Flask(__name__)
        self.db = Mock()
        self.db.execute_one_dict.side_effect = [
            {'cluster_name': 'job-cluster'}, {'root_url': 'https://job-cluster.example.test'},
        ]
        self.filename = 'archive/vflow_log_2026-12-23T10:00:09+00:00.txt'
        for target in ('storage', 'send_file', 'encode_user_token'):
            patcher = patch.object(self.jobs, target)
            setattr(self, target, patcher.start())
            self.addCleanup(patcher.stop)
        self.storage.download_archive.return_value = None
        self.encode_user_token.return_value = 'user-token'
        patcher = patch.object(self.jobs.requests, 'get')
        self.get = patcher.start()
        self.addCleanup(patcher.stop)
        self.get.return_value = Mock(status_code=200, content=b'real log contents')
        patcher = patch.dict(os.environ, {'INFRABOX_CLUSTER_NAME': 'main-cluster'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def download(self, filename=None, view='false', headers=None, user=True):
        query = {'filename': self.filename if filename is None else filename, 'view': view}
        if headers is None:
            headers = {'Authorization': 'Bearer request-token'}
        with self.app.test_request_context('/archive/download', query_string=query, headers=headers):
            g.db = self.db
            g.token = {'user': {'id': 'user-id'}} if user else {}
            return self.jobs.ArchiveDownload().get('project-id', 'job-id')

    def assert_failure(self, status, **kwargs):
        with self.assertRaises(HTTPException) as raised:
            self.download(**kwargs)
        self.assertEqual(raised.exception.code, status)
        self.send_file.assert_not_called()

    def test_cross_cluster_filename_round_trips_through_both_requests(self):
        for filename in (self.filename, 'archive/log with spaces & # ? % + =.txt',
                         'archive/unicode-\u2603.txt', 'all_archives.tar.gz'):
            with self.subTest(filename=filename):
                self.db.execute_one_dict.side_effect = [
                    {'cluster_name': 'job-cluster'},
                    {'root_url': 'https://job-cluster.example.test'},
                ]
                self.download(filename=filename)
                self.storage.download_archive.assert_called_with('job-id/' + filename)
                url = self.get.call_args.args[0]
                options = self.get.call_args.kwargs
                self.assertEqual(url, 'https://job-cluster.example.test/api/v1/projects/'
                                 'project-id/jobs/job-id/archive/download')
                prepared = requests.Request('GET', url, params=options['params']).prepare()
                self.assertEqual(parse_qs(urlsplit(prepared.url).query), {'filename': [filename]})
                self.assertEqual(options['headers'], {'Authorization': 'bearer request-token'})
                self.assertEqual(options['timeout'], 120)
                self.assertFalse(options['allow_redirects'])
                self.assertEqual(self.send_file.call_args.args[0].getvalue(), b'real log contents')
                self.assertEqual(self.send_file.call_args.kwargs['attachment_filename'],
                                 os.path.basename(filename))

    def test_local_archive_uses_exact_filename_and_does_not_forward(self):
        self.storage.download_archive.return_value = BytesIO(b'local log contents')
        result = self.download()
        self.assertIs(result, self.send_file.return_value)
        self.get.assert_not_called()
        self.storage.download_archive.assert_called_once_with('job-id/' + self.filename)

    def test_local_and_forwarded_downloads_preserve_view_mode(self):
        for local in (True, False):
            for view in ('false', 'true'):
                with self.subTest(local=local, view=view):
                    self.db.execute_one_dict.side_effect = [
                        {'cluster_name': 'job-cluster'},
                        {'root_url': 'https://job-cluster.example.test'},
                    ]
                    self.storage.download_archive.return_value = BytesIO(b'log') if local else None
                    self.download(view=view)
                    self.assertEqual(self.send_file.call_args.kwargs['as_attachment'], view == 'false')
                    self.assertEqual(self.send_file.call_args.kwargs['mimetype'],
                                     mimetypes.guess_type(self.filename)[0])

    def test_remote_missing_archive_returns_404_not_a_log_file(self):
        self.get.return_value = Mock(status_code=404, content=b'{"message": "Not found"}')
        self.assert_failure(404)

    def test_remote_errors_and_redirects_return_502_not_a_log_file(self):
        for status in (301, 302, 401, 403, 500, 503):
            with self.subTest(status=status):
                self.db.execute_one_dict.side_effect = [
                    {'cluster_name': 'job-cluster'},
                    {'root_url': 'https://job-cluster.example.test'},
                ]
                self.get.return_value = Mock(status_code=status, content=b'error or login page')
                self.assert_failure(502)

    def test_network_failures_return_502(self):
        for error in (requests.Timeout(), requests.ConnectionError()):
            with self.subTest(error=type(error).__name__):
                self.db.execute_one_dict.side_effect = [
                    {'cluster_name': 'job-cluster'},
                    {'root_url': 'https://job-cluster.example.test'},
                ]
                self.get.side_effect = error
                self.assert_failure(502)

    def test_missing_local_archive_returns_404_without_forwarding(self):
        self.db.execute_one_dict.side_effect = [{'cluster_name': 'main-cluster'}]
        self.assert_failure(404)
        self.get.assert_not_called()

    def test_missing_filename_returns_404_without_storage_access(self):
        self.assert_failure(404, filename='')
        self.storage.download_archive.assert_not_called()
        self.get.assert_not_called()

    def test_missing_job_or_cluster_returns_404(self):
        for row in (None, {'cluster_name': None}):
            with self.subTest(row=row):
                self.db.execute_one_dict.side_effect = [row]
                self.assert_failure(404)
        self.storage.download_archive.assert_not_called()
        self.get.assert_not_called()

    def test_session_download_forwards_a_user_token(self):
        self.download(headers={})
        self.encode_user_token.assert_called_once_with('user-id')
        self.assertEqual(self.get.call_args.kwargs['headers'], {'Authorization': 'bearer user-token'})

    def test_public_download_does_not_require_a_user_token(self):
        self.download(headers={}, user=False)
        self.encode_user_token.assert_not_called()
        self.assertEqual(self.get.call_args.kwargs['headers'], {'Authorization': 'bearer '})


if __name__ == '__main__':
    unittest.main()
