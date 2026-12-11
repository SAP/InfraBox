from os import getcwd, stat, remove

import json
import os
from unittest.mock import Mock, patch

from pyinfraboxutils.github_app import GitHubAppError, GitHubAppTransientError
from pyinfraboxutils.secrets import encrypt_secret
from pyinfraboxutils.storage import storage
from temp_tools import TestClient, TestUtils
from test_template import ApiTestTemplate


class JobApiTest(ApiTestTemplate):

    url_ns = 'api/job'

    def test_job(self):
        filename = 'temp_file.json'
        filesize = 100

        TestClient.execute("""INSERT INTO source_upload (id, project_id, filename, filesize)
                           VALUES (%s, %s, %s, %s)
                           """, [self.source_upload_id, self.project_id, filename, filesize])
        r = TestClient.get(self.url_ns + '/job', self.job_headers)
        self.assertEqual(r['project']['id'], self.project_id)
        self.assertEqual(r['job']['id'], self.job_id)

    def test_github_auth_bootstrap_error_status_and_recovery(self):
        TestClient.execute("""INSERT INTO source_upload (id, project_id, filename, filesize)
                           VALUES (%s, %s, %s, %s)
                           """, [self.source_upload_id, self.project_id, 'temp_file.json', 100])
        for error, status in ((GitHubAppTransientError('GitHub App token request HTTP 503'), 503),
                              (GitHubAppError('GitHub App token request HTTP 403'), 400)):
            with self.subTest(status=status), patch(
                    'api.handlers.job_api.configure_github_job_auth', side_effect=[error, None]):
                response = TestClient.app.get('/' + self.url_ns + '/job', headers=self.job_headers)
                self.assertEqual(response.status_code, status)
                response = TestClient.app.get('/' + self.url_ns + '/job', headers=self.job_headers)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()['job']['id'], self.job_id)

    def test_github_app_auth_uses_stored_repository_owner_and_short_name(self):
        TestClient.execute("UPDATE project SET type = 'github' WHERE id = %s", [self.project_id])
        TestClient.execute('UPDATE job SET name = %s WHERE id = %s',
                           [self.job_name + '.1', self.job_id])
        policy = {self.project_id: {
            'repository': 'velocity/testrepo',
            'jobs': [self.job_name],
            'repositories': ['velocity/dependency'],
        }}
        app = Mock()
        app.get_contents_token.return_value = 'contents-token'
        with patch.dict(os.environ, {'INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS': json.dumps(policy)}), \
                patch('pyinfraboxutils.github_job_auth.get_github_app', return_value=app) as get_app:
            for github_owner, status in ((None, 400), ('different', 400), ('velocity', 200)):
                with self.subTest(github_owner=github_owner):
                    TestClient.execute('UPDATE repository SET github_owner = %s WHERE id = %s',
                                       [github_owner, self.repo_id])
                    response = TestClient.app.get('/' + self.url_ns + '/job', headers=self.job_headers)
                    self.assertEqual(response.status_code, status)
                    if status != 200:
                        get_app.assert_not_called()
                        continue
                    repository = response.get_json()['repository']
                    self.assertEqual(repository['name'], 'testrepo')
                    self.assertEqual(repository['owner'], self.author_name)
                    self.assertEqual(repository['github_owner'], 'velocity')
                    self.assertEqual(repository['github_contents_token'], 'contents-token')
                    self.assertNotIn('github_api_token', repository)
        app.get_contents_token.assert_called_once_with('velocity/testrepo', ['velocity/dependency'])

    def pr_secret_policy(self, job_name):
        return {self.project_id: {
            'repository': 'velocity/testrepo', 'jobs': [job_name],
            'pull_requests_secret': 'BOT_GITHUB_ACCESS_TOKEN', 'allow_pull_requests': True,
        }}

    def pr_secret_child(self, name='bootstrap'):
        return {'jobs': [{
            'id': '6544af82-1c4f-5bb5-b1da-a54a0ced5e6f', 'type': 'docker',
            'name': name, 'docker_file': '', 'build_only': False,
            'resources': {'limits': {'cpu': 1, 'memory': 512}},
            'environment': {'BOT_GITHUB_ACCESS_TOKEN': {'$secret': 'BOT_GITHUB_ACCESS_TOKEN'}},
        }]}

    def configure_pr_secret_project(self):
        TestClient.execute("UPDATE project SET type = 'github' WHERE id = %s", [self.project_id])
        TestClient.execute("UPDATE repository SET github_owner = 'velocity' WHERE id = %s", [self.repo_id])
        TestClient.execute('UPDATE commit SET pull_request_id = %s WHERE id = %s',
                           ['7544af82-1c4f-5bb5-b1da-a54a0ced5e6f', self.sha])

    def test_pr_secret_generated_job_creation_and_bootstrap(self):
        self.configure_pr_secret_project()
        # Both generated children (including retries) and top-level jobs use full names.
        for parent, policy_name, expected_name in (
                ('generator.2', 'generator/bootstrap', 'generator.2/bootstrap'),
                ('Create Jobs', 'bootstrap', 'bootstrap')):
            with self.subTest(parent=parent):
                TestClient.execute('UPDATE job SET name = %s WHERE id = %s', [parent, self.job_id])
                payload = self.pr_secret_child()
                child_id = payload['jobs'][0]['id']
                policy = self.pr_secret_policy(policy_name)
                app = Mock()
                app.get_pull_requests_token.return_value = 'fresh-pr-token'
                with patch.dict(os.environ, {'INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS': json.dumps(policy)}), \
                        patch('pyinfraboxutils.github_job_auth.get_github_app', return_value=app):
                    response = TestClient.app.post('/api/job/create_jobs', json=payload, headers=self.job_headers)
                    self.assertEqual(response.status_code, 200, response.get_json())
                    app.get_pull_requests_token.assert_not_called()
                    row = TestClient.execute_one('SELECT name, env_var_ref, definition FROM job WHERE id = %s',
                                                 [child_id])
                    self.assertEqual(row['name'], expected_name)
                    self.assertEqual(row['env_var_ref'], {'BOT_GITHUB_ACCESS_TOKEN': 'BOT_GITHUB_ACCESS_TOKEN'})
                    response = TestClient.app.get('/api/job/job', headers=TestClient.get_job_authorization(child_id))
                    self.assertEqual(response.status_code, 200, response.get_json())
                    data = response.get_json()
                    self.assertEqual(data['secrets'], {'BOT_GITHUB_ACCESS_TOKEN': 'fresh-pr-token'})
                    self.assertTrue(data['build']['is_pull_request'])
                    self.assertNotIn('github_api_token', data['repository'])
                    self.assertNotIn('github_contents_token', data['repository'])
                    app.get_pull_requests_token.assert_called_once_with('velocity/testrepo')
                    app.get_contents_token.assert_not_called()
                    self.assertNotIn('fresh-pr-token', json.dumps(row['definition']))
                    self.assertEqual(TestClient.execute_one('SELECT count(*) FROM secret')[0], 0)
                TestClient.execute('DELETE FROM job WHERE id = %s', [child_id])

    def test_pr_secret_missing_reference_requires_exact_project_job_and_github_type(self):
        self.configure_pr_secret_project()
        selected = self.pr_secret_policy(self.job_name + '/bootstrap')
        for projects, project_type, child_name in (
                ({}, 'github', 'bootstrap'),
                ({self.project_id_github: selected[self.project_id]}, 'github', 'bootstrap'),
                (selected, 'github', 'other'),
                (selected, 'upload', 'bootstrap')):
            with self.subTest(projects=projects, project_type=project_type, child_name=child_name), \
                    patch.dict(os.environ, {'INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS': json.dumps(projects)}), \
                    patch('pyinfraboxutils.github_job_auth.get_github_app') as get_app:
                TestClient.execute('UPDATE project SET type = %s WHERE id = %s', [project_type, self.project_id])
                response = TestClient.app.post('/api/job/create_jobs', json=self.pr_secret_child(child_name),
                                               headers=self.job_headers)
                self.assertEqual(response.status_code, 400)
                self.assertIn("Secret 'BOT_GITHUB_ACCESS_TOKEN' not found", response.get_json()['message'])
                get_app.assert_not_called()

    def test_pr_secret_binding_overrides_stored_secret_only_for_selected_jobs(self):
        self.configure_pr_secret_project()
        TestClient.execute('UPDATE job SET env_var_ref = %s WHERE id = %s',
                           [json.dumps({'BOT_GITHUB_ACCESS_TOKEN': 'BOT_GITHUB_ACCESS_TOKEN'}), self.job_id])
        TestClient.execute('INSERT INTO secret (project_id, name, value) VALUES (%s, %s, %s)',
                           [self.project_id, 'BOT_GITHUB_ACCESS_TOKEN', encrypt_secret('existing-secret')])
        policy = self.pr_secret_policy(self.job_name)
        for projects, expected in (({}, 'existing-secret'), (policy, 'fresh-pr-token')):
            with self.subTest(selected=bool(projects)), \
                    patch.dict(os.environ, {'INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS': json.dumps(projects)}), \
                    patch('pyinfraboxutils.github_job_auth.get_github_app') as get_app:
                get_app.return_value.get_pull_requests_token.return_value = 'fresh-pr-token'
                response = TestClient.app.get('/api/job/job', headers=self.job_headers)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()['secrets']['BOT_GITHUB_ACCESS_TOKEN'], expected)
                if not projects:
                    get_app.assert_not_called()
        with patch.dict(os.environ, {'INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS': json.dumps(policy)}), \
                patch('pyinfraboxutils.github_job_auth.get_github_app') as get_app:
            for error, status in ((GitHubAppError('denied'), 400), (GitHubAppTransientError('unavailable'), 503)):
                get_app.return_value.get_pull_requests_token.side_effect = error
                response = TestClient.app.get('/api/job/job', headers=self.job_headers)
                self.assertEqual(response.status_code, status)
                self.assertNotIn('existing-secret', response.get_data(as_text=True))
                self.assertNotIn('fresh-pr-token', response.get_data(as_text=True))
        # Opting out restores the existing reference; no stored value was changed.
        with patch.dict(os.environ, {'INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS': '{}'}):
            response = TestClient.app.get('/api/job/job', headers=self.job_headers)
            self.assertEqual(response.get_json()['secrets']['BOT_GITHUB_ACCESS_TOKEN'], 'existing-secret')

    def test_source(self):
        data = {"data": "dummy_data"}
        file_name = "test_source.tmp_test_file"

        with open(file_name, "w") as source_data_file:
            json.dump(data, source_data_file)

        file_size = stat(file_name).st_size

        TestClient.execute("""INSERT INTO source_upload (id, project_id, filename, filesize)
                              VALUES (%s, %s, %s, %s)
                           """, [self.source_upload_id, self.project_id, file_name, file_size])

        TestClient.execute("""UPDATE build SET source_upload_id = %s
                              WHERE id = %s""", [self.source_upload_id, self.build_id])

        with open(file_name, 'rb') as source_data:
            storage.upload_project(source_data, file_name)
        remove(file_name)

        response = TestClient.get(self.url_ns + '/source', self.job_headers)
        response_size = TestUtils.get_stream_file_size(response.data)
        self.assertEqual(response_size, file_size)

    def test_cache(self):
        filename = 'cache.tar.snappy'

        file_path = getcwd() + '/' + filename

        test_data = open(file_path, 'rb')
        files = {'cache.tar.snappy': test_data}

        r = TestClient.post(self.url_ns + '/cache', data=files, headers=self.job_headers,
                            content_type='multipart/form-data')
        self.assertEqual(r, {})

        r = TestClient.get(self.url_ns + '/cache?filename=%s' % filename, headers=self.job_headers)
        actual_cache_size = stat(file_path).st_size
        received_cache_size = TestUtils.get_stream_file_size(r.data)

        # Ensure downloaded and uploaded file sizes are equal
        self.assertEqual(received_cache_size, actual_cache_size)

    def test_output(self):
        filename = 'output.tar.snappy'

        file_path = getcwd() + '/' + filename

        test_data = open(file_path, 'rb')
        files = {'output.tar.snappy': test_data}

        r = TestClient.post(self.url_ns + '/output', data=files, headers=self.job_headers,
                            content_type='multipart/form-data')
        self.assertEqual(r, {})

    def test_create_jobs(self):
        job_id = "6544af82-1c4f-5bb5-b1da-a54a0ced5e6f"
        data = {"jobs": [{
            "id": job_id,
            "type": "docker",
            "name": "test_job1",
            "docker_file": "",
            "build_only": False,
            "resources": {"limits": {"cpu": 1, "memory": 512}}
        }]}
        r = TestClient.post(self.url_ns + '/create_jobs', data, self.job_headers)
        self.assertEqual(r, 'Successfully create jobs')

        jobs = TestClient.execute_many("""SELECT id, name, type FROM job
                                          WHERE id = %s""", [job_id])
        self.assertEqual(jobs[0][0], data["jobs"][0]["id"])
        self.assertEqual(jobs[0][1], self.job_name + "/" + data["jobs"][0]["name"])
        # If type was equal to "docker" then it should replace it with "run_project_container" type
        self.assertEqual(jobs[0][2], "run_project_container")

        num_jobs = len(jobs)
        self.assertEqual(num_jobs, 1)

    def test_stats(self):
        data = {"stats": {}}
        r = TestClient.post(self.url_ns + '/stats', data=data, headers=self.job_headers)
        self.assertEqual(r, {})

        r = TestClient.execute_one("""SELECT stats FROM job
                                       WHERE id = %s""", [self.job_id])
        self.assertEqual(r["stats"], '%s' % data["stats"])

    def test_markup(self):
        markup_data = {
            "version": 1,
            "title": "dummy_title",
            "elements": [{
                "type": "text",
                "text": "dummy_text"
            }]
        }
        file_name = "test_markup.tmp_test_file.json"

        with open(file_name, 'w') as markup_data_file:
            json.dump(markup_data, markup_data_file)

        with open(file_name, 'rb') as markup_data_file:
            markup_data_file.seek(0)
            data = {"file1": markup_data_file}
            r = TestClient.post(self.url_ns + '/markup', data=data, headers=self.job_headers,
                                content_type='multipart/form-data')
        remove(file_name)
        self.assertEqual(r, {})

        r = TestClient.execute_one("""SELECT job_id, project_id, name, data FROM job_markup
                                       WHERE job_id = %s""", [self.job_id])
        # check job_id
        self.assertEqual(r[0], self.job_id)
        # check project_id
        self.assertEqual(r[1], self.project_id)
        # check name
        self.assertEqual(r[2], "file1")
        received_data = json.loads(r[3])
        # check data (title)
        self.assertEqual(received_data["title"], markup_data["title"])
        # check data (elements)
        self.assertEqual(received_data["elements"], markup_data["elements"])

    def test_badge(self):
        job_data = {
            "version": 1,
            "subject": "subject_val",
            "status": "status_val1",
            "color": "green"
        }

        file_name = "test_badge.tmp_test_file.json"
        with open(file_name, 'w') as job_data_file:
            # Write data into json file
            json.dump(job_data, job_data_file)

        with open(file_name, 'rb') as job_data_file:
            data = {"file1": job_data_file}
            result = TestClient.post(self.url_ns + '/badge', data=data, headers=self.job_headers,
                                     content_type='multipart/form-data')
        remove(file_name)
        self.assertEqual(result, {})

        r = TestClient.execute_one("""SELECT * from job_badge
                                       WHERE job_id = %s""", [self.job_id])
        self.assertEqual(r["job_id"], self.job_id)
        self.assertEqual(r["project_id"], self.project_id)
        self.assertEqual(r["subject"], job_data["subject"])
        self.assertEqual(r["status"], job_data["status"])
        self.assertEqual(r["color"], job_data["color"])

    def test_testresult(self):
        #test empty data
        data = {"data": {}}
        result = TestClient.post(self.url_ns + '/testresult', data=data, headers=self.job_headers)
        self.assertEqual(result['message'], 'data not set')

        # test wrong file format
        test_filename = 'dummy_results.xml'
        with open(test_filename, 'w') as test_file:
            # just create file, there's no need to write anything into file
            pass

        with open(test_filename, 'rb') as test_file:
            data = {"data": test_file}
            r = TestClient.post(self.url_ns + '/testresult', data=data, headers=self.job_headers,
                                content_type='multipart/form-data')
        self.assertEqual(r['message'], 'file ending not allowed')
        remove(test_filename)

        # test data
        testresult_data = {
            "version": 1,
            "tests": [
                {
                    "suite":"api_test_suite",
                    "name": "test_name1",
                    "status": "ok",
                    "duration": 5,
                    "message": "test_message1",
                    "stack":"stack1",
                    "measurements":[]
                }, {
                    "suite":"api_test_suite",
                    "name": "test_name2",
                    "status": "failure",
                    "duration": 21,
                    "message": "test_message2",
                    "stack":"stack2",
                    "measurements":[]
                }]
        }
        test_filename = 'dummy_test_result.json'
        with open(test_filename, 'w') as test_file:
            json.dump(testresult_data, test_file)

        TestClient.execute("""TRUNCATE test_run""")

        with open(test_filename, 'rb') as test_file:
            data = {"data": test_file}
            r = TestClient.post(self.url_ns + '/testresult', data=data, headers=self.job_headers,
                                content_type='multipart/form-data')
        self.assertEqual(r, {})
        remove(test_filename)

        r = TestClient.execute_many("""SELECT state, duration, message, stack FROM test_run
                                       WHERE job_id = %s""", [self.job_id])

        # We receive doubles from the SQL query results so we need to convert values manually to be able to test it
        for test in testresult_data["tests"]:
            test["duration"] = float(test["duration"])

        keys = ['status', 'duration', 'message', 'stack']
        for i, received_row in enumerate(r):
            # create dictionary from the list to compare it easier
            row_dictionary = dict(zip(keys, received_row))
            self.assertTrue(all(item in testresult_data["tests"][i].items()
                                for item in row_dictionary.items()))
