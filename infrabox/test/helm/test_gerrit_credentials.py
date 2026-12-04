"""Render Gerrit credentials and verify Vault-backed consumers."""
from pathlib import Path
import base64
import subprocess
import unittest

import yaml

CHART = Path(__file__).resolve().parents[3] / 'deploy' / 'infrabox'


class GerritCredentialsTest(unittest.TestCase):
    def render(self, gerrit):
        values = {
            'host': 'infrabox.example.test',
            'ha': {'enabled': True, 'global_host': 'infrabox.example.test'},
            'admin': {'email': 'test@example.test', 'password': 'test-only',
                      'private_key': 'dGVzdA==', 'public_key': 'dGVzdA=='},
            'gerrit': gerrit,
        }
        return subprocess.run(
            ['helm', 'template', 'test', str(CHART), '-f', '-'],
            input=yaml.safe_dump(values), text=True, capture_output=True, check=False)

    def documents(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return [doc for doc in yaml.safe_load_all(result.stdout) if doc]

    def external_config(self):
        return {'enabled': True, 'hostname': 'gerrit.example.test',
                'external_secret': {'enabled': True, 'store_name': 'test-vault',
                                    'remote_key': 'system-access/Git/velobot',
                                    'private_key_property': 'id_rsa',
                                    'username_property': 'git_user'}}

    def test_external_mode_maps_vault_key_and_username_in_both_namespaces(self):
        docs = self.documents(self.render(self.external_config()))
        external = [d for d in docs if d['kind'] == 'ExternalSecret']
        self.assertEqual({d['metadata']['namespace'] for d in external},
                         {'infrabox-system', 'infrabox-worker'})
        for doc in external:
            self.assertEqual(doc['spec']['secretStoreRef'],
                             {'name': 'test-vault', 'kind': 'ClusterSecretStore'})
            self.assertEqual(doc['spec']['target'],
                             {'name': 'infrabox-gerrit-ssh', 'creationPolicy': 'Owner'})
            self.assertEqual(doc['spec']['data'], [
                {'secretKey': 'id_rsa', 'remoteRef':
                 {'key': 'system-access/Git/velobot', 'property': 'id_rsa'}},
                {'secretKey': 'username', 'remoteRef':
                 {'key': 'system-access/Git/velobot', 'property': 'git_user'}}])
        self.assertFalse(any(d['kind'] == 'Secret' and
                             d['metadata']['name'] == 'infrabox-gerrit-ssh' for d in docs))
        for doc in docs:
            if doc['kind'] != 'Deployment':
                continue
            for container in doc['spec']['template']['spec']['containers']:
                for env in container.get('env', []):
                    if env['name'] == 'INFRABOX_GERRIT_USERNAME':
                        self.assertEqual(env['valueFrom']['secretKeyRef'],
                                         {'name': 'infrabox-gerrit-ssh', 'key': 'username'})

    def test_legacy_mode_preserves_inline_secret(self):
        config = {'enabled': True, 'hostname': 'gerrit.example.test',
                  'username': 'legacy-user', 'private_key': 'dGVzdA=='}
        docs = self.documents(self.render(config))
        self.assertFalse(any(d['kind'] == 'ExternalSecret' for d in docs))
        secrets = [d for d in docs if d['kind'] == 'Secret' and
                   d['metadata']['name'] == 'infrabox-gerrit-ssh']
        self.assertEqual(len(secrets), 2)
        self.assertTrue(all(d['data']['id_rsa'] == config['private_key'] for d in secrets))

    def test_external_mode_requires_store_path_and_properties(self):
        for field in ('store_name', 'remote_key', 'private_key_property', 'username_property'):
            with self.subTest(field=field):
                config = self.external_config()
                config['external_secret'][field] = ''
                result = self.render(config)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('gerrit.external_secret.' + field + ' is required', result.stderr)


if __name__ == '__main__':
    unittest.main()
