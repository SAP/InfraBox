"""Check Cloud SQL credential resources and every proxy consumer with Helm."""
from pathlib import Path
import subprocess
import unittest

import yaml

CHART = Path(__file__).resolve().parents[3] / 'deploy' / 'infrabox'


class CloudSQLCredentialsTest(unittest.TestCase):
    def render(self, cloudsql):
        values = {
            'host': 'infrabox.example.test',
            'ha': {'enabled': True, 'global_host': 'infrabox.example.test'},
            'admin': {'email': 'test@example.test', 'password': 'test-only',
                      'private_key': 'dGVzdA==', 'public_key': 'dGVzdA=='},
            'database': {'cloudsql': cloudsql},
            'github': {'enabled': True, 'client_id': 'test-only',
                       'client_secret': 'test-only', 'webhook_secret': 'test-only'},
            'gerrit': {'enabled': True, 'private_key': 'dGVzdA==',
                       'hostname': 'gerrit.example.test', 'username': 'testuser'},
        }
        return subprocess.run(
            ['helm', 'template', 'test', str(CHART), '--kube-version', '1.36.5', '-f', '-'],
            input=yaml.safe_dump(values), text=True, capture_output=True, check=False)

    def config(self):
        return {'enabled': True, 'db': 'testdb', 'username': 'testuser',
                'password': 'test-only', 'instance_connection_name': 'project:region:instance',
                'external_secret': {'enabled': True, 'store_name': 'test-vault',
                                    'remote_key': 'ci/cloudsql', 'property': 'credential'}}

    def documents(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return [doc for doc in yaml.safe_load_all(result.stdout) if doc]

    def assert_consumers(self, docs, expected_secret):
        found = set()
        for doc in docs:
            if doc['kind'] not in ('Deployment', 'Job'):
                continue
            spec = doc['spec']['template']['spec']
            for container in spec.get('initContainers', []) + spec['containers']:
                if container['name'] != 'cloudsql-proxy':
                    continue
                self.assertIn('-credential_file=/secrets/cloudsql/credentials.json', container['command'])
                mount = next(m for m in container['volumeMounts'] if m['mountPath'] == '/secrets/cloudsql')
                volume = next(v for v in spec['volumes'] if v['name'] == mount['name'])
                self.assertEqual(volume['secret']['secretName'], expected_secret)
                found.add(doc['metadata']['name'])
        self.assertEqual(found, {'infrabox-api', 'infrabox-checker', 'infrabox-gc',
                                'infrabox-docker-registry', 'infrabox-github',
                                'infrabox-scheduler', 'infrabox-db-migration',
                                'infrabox-gerrit-review', 'infrabox-gerrit-trigger'})

    def test_external_mode_maps_vault_json_and_all_proxy_consumers(self):
        docs = self.documents(self.render(self.config()))
        external = [d for d in docs if d['kind'] == 'ExternalSecret']
        self.assertEqual(len(external), 1)
        spec = external[0]['spec']
        self.assertEqual(spec['secretStoreRef'], {'name': 'test-vault', 'kind': 'ClusterSecretStore'})
        self.assertEqual(spec['target'], {'name': 'infrabox-cloudsql-external-credentials', 'creationPolicy': 'Owner'})
        self.assertEqual(spec['data'], [{'secretKey': 'credentials.json',
            'remoteRef': {'key': 'ci/cloudsql', 'property': 'credential'}}])
        self.assertEqual(external[0]['metadata']['annotations']['argocd.argoproj.io/sync-wave'], '-1')
        self.assertFalse(any(d['kind'] == 'Secret' and 'cloudsql' in d['metadata']['name'] for d in docs))
        self.assert_consumers(docs, 'infrabox-cloudsql-external-credentials')

    def test_external_mode_ignores_leftover_inline_credential(self):
        config = self.config()
        config['service_account'] = 'aW5saW5lLXNlY3JldC1tYXJrZXI='
        result = self.render(config)
        self.documents(result)
        self.assertFalse(config['service_account'] in result.stdout, 'Inline credential was rendered')

    def test_external_secret_namespace_is_created_before_sync(self):
        docs = self.documents(self.render(self.config()))
        namespace = next(d for d in docs if d['kind'] == 'Namespace' and d['metadata']['name'] == 'infrabox-system')
        external = next(d for d in docs if d['kind'] == 'ExternalSecret')
        namespace_wave = int(namespace['metadata'].get('annotations', {}).get('argocd.argoproj.io/sync-wave', '0'))
        external_wave = int(external['metadata']['annotations']['argocd.argoproj.io/sync-wave'])
        self.assertLess(namespace_wave, external_wave)

    def test_legacy_mode_preserves_secret_and_consumers(self):
        config = self.config()
        del config['external_secret']
        config['service_account'] = 'dGVzdC1vbmx5'
        docs = self.documents(self.render(config))
        self.assertFalse(any(d['kind'] == 'ExternalSecret' for d in docs))
        secret = next(d for d in docs if d['metadata']['name'] == 'infrabox-cloudsql-instance-credentials')
        self.assertEqual(secret['data']['credentials.json'], config['service_account'])
        self.assert_consumers(docs, 'infrabox-cloudsql-instance-credentials')

    def test_disabled_cloudsql_creates_no_credential_resources(self):
        config = self.config()
        config['enabled'] = False
        docs = self.documents(self.render(config))
        self.assertFalse(any(d['kind'] in ('Secret', 'ExternalSecret') and 'cloudsql' in d['metadata']['name'] for d in docs))

    def test_external_mode_requires_store_path_and_property(self):
        for field in ('store_name', 'remote_key', 'property'):
            with self.subTest(field=field):
                config = self.config()
                config['external_secret'][field] = ''
                result = self.render(config)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('database.cloudsql.external_secret.' + field + ' is required', result.stderr)


if __name__ == '__main__':
    unittest.main()
