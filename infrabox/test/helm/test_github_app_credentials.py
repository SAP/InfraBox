from pathlib import Path
import json
import subprocess
import unittest

import yaml

CHART = Path(__file__).resolve().parents[3] / 'deploy' / 'infrabox'


class GitHubAppCredentialsTest(unittest.TestCase):
    def render(self, enabled=True, external=True, remote_key='system-access/infrabox/app',
               installation_id_property=None, job_auth=None, github_enabled=True):
        values = {'host': 'infrabox.example.test',
                  'ha': {'enabled': True, 'global_host': 'infrabox.example.test'},
                  'admin': {'email': 'test@example.test', 'password': 'test-only',
                            'private_key': 'dGVzdA==', 'public_key': 'dGVzdA=='},
                  'github': {'enabled': github_enabled, 'client_id': 'test', 'client_secret': 'test',
                      'webhook_secret': 'test', 'app': {'enabled': enabled,
                      'external_secret': {'enabled': external, 'remote_key': remote_key}}}}
        if installation_id_property is not None:
            values['github']['app']['external_secret']['installation_id_property'] = installation_id_property
        if job_auth is not None:
            values['github']['app']['job_auth'] = job_auth
        result = subprocess.run(['helm', 'template', 'test', str(CHART), '-f', '-'],
                                input=yaml.safe_dump(values), text=True, capture_output=True)
        return result

    def test_vault_fields_are_mounted_only_in_github_services(self):
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        secret = next(d for d in docs if d['kind'] == 'ExternalSecret'
                      and d['metadata']['name'] == 'infrabox-github-app')
        self.assertEqual(secret['metadata']['namespace'], 'infrabox-system')
        namespace = next(d for d in docs if d['kind'] == 'Namespace' and d['metadata']['name'] == 'infrabox-system')
        self.assertLess(int(namespace['metadata']['annotations']['argocd.argoproj.io/sync-wave']),
                        int(secret['metadata']['annotations']['argocd.argoproj.io/sync-wave']))
        self.assertEqual(secret['spec']['secretStoreRef'], {'name': 'vault-backend', 'kind': 'ClusterSecretStore'})
        self.assertEqual(secret['spec']['target']['name'], 'infrabox-github-app')
        self.assertEqual(secret['spec']['data'], [
            {'secretKey': name, 'remoteRef': {'key': 'system-access/infrabox/app', 'property': name}}
            for name in ('app_id', 'installation_id', 'private_key')])
        deployment = next(d for d in docs if d['kind'] == 'Deployment' and d['metadata']['name'] == 'infrabox-github')
        pod = deployment['spec']['template']['spec']
        volume = next(v for v in pod['volumes'] if v['name'] == 'github-app-credentials')
        self.assertEqual(volume['secret']['secretName'], 'infrabox-github-app')
        for container in pod['containers']:
            mounts = [v for v in container.get('volumeMounts', []) if v['name'] == 'github-app-credentials']
            self.assertEqual(len(mounts), 1 if container['name'] in ('github-trigger', 'github-review') else 0)
            if mounts:
                self.assertEqual(mounts[0]['mountPath'], '/var/run/secrets/infrabox.net/github-app')
                self.assertTrue(mounts[0]['readOnly'])
                env = {entry['name']: entry.get('value') for entry in container['env']}
                self.assertEqual(env['INFRABOX_GITHUB_APP_ENABLED'], 'true')
                self.assertEqual(env['INFRABOX_GITHUB_APP_CREDENTIALS_PATH'], mounts[0]['mountPath'])
        self.assertFalse(any(d['kind'] == 'Secret' and d['metadata']['name'] == 'infrabox-github-app' for d in docs))
        api = next(d for d in docs if d['kind'] == 'Deployment' and d['metadata']['name'] == 'infrabox-api')
        self.assertNotIn('github-app-credentials', repr(api))
        self.assertNotIn('INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS', repr(api))

    def test_job_auth_mounts_key_only_in_api_and_github_services(self):
        projects = {'project-id': {'repository': 'velocity/vflow', 'repositories': ['velocity/roger'],
                                   'jobs': ['g/validation/mod'],
                                   'allow_pull_requests': False},
                    'pr-project-id': {'repository': 'bdh/datahub-app-base',
                                      'jobs': ['generator/bootstrap'],
                                      'pull_requests_secret': 'BOT_GITHUB_ACCESS_TOKEN',
                                      'allow_pull_requests': True}}
        result = self.render(job_auth={'enabled': True, 'projects': projects})
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        api = next(d for d in docs if d['kind'] == 'Deployment' and d['metadata']['name'] == 'infrabox-api')
        pod = api['spec']['template']['spec']
        volume = next(v for v in pod['volumes'] if v['name'] == 'github-app-credentials')
        self.assertEqual(volume['secret']['secretName'], 'infrabox-github-app')
        mounts = []
        for deployment in (d for d in docs if d['kind'] == 'Deployment'):
            for container in deployment['spec']['template']['spec']['containers']:
                for mount in container.get('volumeMounts') or []:
                    if mount['name'] != 'github-app-credentials':
                        continue
                    mounts.append((deployment['metadata']['name'], container['name']))
                    self.assertTrue(mount['readOnly'])
                    if deployment is api:
                        env = {e['name']: e.get('value') for e in container['env']}
                        self.assertEqual(env['INFRABOX_GITHUB_APP_ENABLED'], 'true')
                        self.assertEqual(env['INFRABOX_GITHUB_APP_CREDENTIALS_PATH'], mount['mountPath'])
                        self.assertEqual(json.loads(env['INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS']), projects)
        self.assertCountEqual(mounts, [('infrabox-api', 'api'), ('infrabox-github', 'github-trigger'),
                                      ('infrabox-github', 'github-review')])

    def test_job_auth_requires_enabled_github_app(self):
        for options in ({'enabled': False}, {'github_enabled': False}):
            with self.subTest(options=options):
                result = self.render(job_auth={'enabled': True}, **options)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('github.app.job_auth requires github.enabled and github.app.enabled', result.stderr)

    def test_disabled_app_has_no_credentials_or_mount(self):
        result = self.render(enabled=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('github-app-credentials', result.stdout)
        self.assertNotIn('infrabox-github-app', result.stdout)

    def test_repository_discovery_needs_only_app_id_and_private_key(self):
        result = self.render(installation_id_property='')
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        secret = next(d for d in docs if d['kind'] == 'ExternalSecret'
                      and d['metadata']['name'] == 'infrabox-github-app')
        self.assertEqual(secret['spec']['data'], [
            {'secretKey': name, 'remoteRef': {'key': 'system-access/infrabox/app', 'property': name}}
            for name in ('app_id', 'private_key')])

    def test_existing_secret_mode_needs_no_vault_path(self):
        result = self.render(external=False, remote_key='')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue('secretName: "infrabox-github-app"' in result.stdout)
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        self.assertFalse(any(d['kind'] == 'ExternalSecret' for d in docs))

    def test_external_mode_rejects_missing_path(self):
        result = self.render(remote_key='')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('github.app.external_secret.remote_key is required', result.stderr)


if __name__ == '__main__':
    unittest.main()
