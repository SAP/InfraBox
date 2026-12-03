"""Render credential resources and check the mounts used by GCS consumers."""
from pathlib import Path
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[3]


class GCSCredentialsTest(unittest.TestCase):
    def config(self):
        return {'enabled': True, 'bucket': 'test-bucket',
                'external_secret': {'enabled': True, 'store_name': 'test-vault',
                                    'remote_key': 'ci/gcs', 'property': 'credential'}}

    def render(self, gcs):
        values = {'host': 'infrabox.example.test',
                  'ha': {'enabled': True, 'global_host': 'infrabox.example.test'},
                  'admin': {'email': 'test@example.test', 'password': 'test-only',
                            'private_key': 'dGVzdA==', 'public_key': 'dGVzdA=='},
                  'storage': {'gcs': gcs}}
        return subprocess.run(
            ['helm', 'template', 'test', str(ROOT / 'deploy/infrabox'), '-f', '-'],
            input=yaml.safe_dump(values), text=True, capture_output=True, check=False)

    def documents(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return [d for d in yaml.safe_load_all(result.stdout) if d]

    def assert_consumers(self, docs, expected):
        found = set()
        for doc in docs:
            if doc['kind'] != 'Deployment':
                continue
            spec = doc['spec']['template']['spec']
            for container in spec['containers']:
                credential_paths = [e['value'] for e in container.get('env', [])
                                    if e['name'] in ('GOOGLE_APPLICATION_CREDENTIALS', 'REGISTRY_STORAGE_GCS_KEYFILE')]
                for path in credential_paths:
                    self.assertTrue(any(m['mountPath'] == str(Path(path).parent)
                                        for m in container.get('volumeMounts') or []),
                                    doc['metadata']['name'] + '/' + container['name'] + ' has no GCS credential mount')
                for mount in container.get('volumeMounts') or []:
                    if mount['mountPath'] != '/etc/infrabox/gcs':
                        continue
                    volume = next(v for v in spec['volumes'] if v['name'] == mount['name'])
                    self.assertEqual(volume['secret']['secretName'], expected)
                    found.add(doc['metadata']['name'])
        self.assertEqual(found, {'infrabox-api', 'infrabox-checker', 'infrabox-docker-registry', 'infrabox-gc'})

    def test_external_mode_maps_vault_json_and_all_consumers(self):
        docs = self.documents(self.render(self.config()))
        external = [d for d in docs if d['kind'] == 'ExternalSecret']
        self.assertEqual(len(external), 1)
        spec = external[0]['spec']
        self.assertEqual(spec['secretStoreRef'], {'name': 'test-vault', 'kind': 'ClusterSecretStore'})
        self.assertEqual(spec['target'], {'name': 'infrabox-gcs-external-credentials', 'creationPolicy': 'Owner'})
        self.assertEqual(spec['data'], [{'secretKey': 'gcs_service_account.json',
            'remoteRef': {'key': 'ci/gcs', 'property': 'credential'}}])
        self.assertEqual(external[0]['metadata']['annotations']['argocd.argoproj.io/sync-wave'], '-1')
        namespace = next(d for d in docs if d['kind'] == 'Namespace' and d['metadata']['name'] == 'infrabox-system')
        self.assertLess(int(namespace['metadata'].get('annotations', {}).get('argocd.argoproj.io/sync-wave', '0')), -1)
        self.assertFalse(any(d['kind'] == 'Secret' and 'gcs' in d['metadata']['name'] for d in docs))
        self.assert_consumers(docs, 'infrabox-gcs-external-credentials')

    def test_external_mode_does_not_render_leftover_inline_key(self):
        config = self.config()
        config['service_account'] = 'aW5saW5lLWtleS1tYXJrZXI='
        result = self.render(config)
        self.documents(result)
        self.assertFalse(config['service_account'] in result.stdout, 'Inline GCS credential was rendered')

    def test_legacy_mode_preserves_secret_and_mounts(self):
        config = self.config()
        del config['external_secret']
        config['service_account'] = 'dGVzdC1vbmx5'
        docs = self.documents(self.render(config))
        self.assertFalse(any(d['kind'] == 'ExternalSecret' for d in docs))
        secret = next(d for d in docs if d['metadata']['name'] == 'infrabox-gcs')
        self.assertEqual(secret['data']['gcs_service_account.json'], config['service_account'])
        self.assert_consumers(docs, 'infrabox-gcs')

    def test_disabled_gcs_creates_no_credential_resources(self):
        config = self.config()
        config['enabled'] = False
        docs = self.documents(self.render(config))
        self.assertFalse(any(d['kind'] in ('Secret', 'ExternalSecret') and 'gcs' in d['metadata']['name'] for d in docs))

    def test_external_mode_requires_store_path_and_property(self):
        for field in ('store_name', 'remote_key', 'property'):
            with self.subTest(field=field):
                config = self.config()
                config['external_secret'][field] = ''
                result = self.render(config)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('storage.gcs.external_secret.' + field + ' is required', result.stderr)


class GCPServiceCredentialsTest(unittest.TestCase):
    def test_service_mounts_selected_secret_at_existing_credential_path(self):
        for name in (None, 'infrabox-service-gcp-external-credentials'):
            with self.subTest(secret=name):
                cmd = ['helm', 'template', 'test', str(ROOT / 'src/services/gcp/infrabox-service-gcp')]
                if name:
                    cmd += ['--set', 'serviceAccountSecretName=' + name]
                result = subprocess.run(cmd, text=True, capture_output=True, check=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                docs = [d for d in yaml.safe_load_all(result.stdout) if d]
                deployment = next(d for d in docs if d['kind'] == 'Deployment')
                spec = deployment['spec']['template']['spec']
                mount = next(m for m in spec['containers'][0]['volumeMounts'] if m['mountPath'] == '/var/run/infrabox.net/gcp')
                volume = next(v for v in spec['volumes'] if v['name'] == mount['name'])
                self.assertEqual(volume['secret']['secretName'], name or 'infrabox-service-gcp-sa')


if __name__ == '__main__':
    unittest.main()
