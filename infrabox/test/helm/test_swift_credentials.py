"""Render with Helm and PyYAML: python -m unittest discover -s infrabox/test/helm."""
import base64
from pathlib import Path
import subprocess
import unittest

import yaml

CHART = Path(__file__).resolve().parents[3] / 'deploy' / 'infrabox'


class SwiftCredentialsTest(unittest.TestCase):
    def render(self, swift):
        values = {
            'host': 'infrabox.example.test',
            'ha': {'enabled': True, 'global_host': 'infrabox.example.test'},
            'admin': {'email': 'test@example.test', 'password': 'test-only',
                      'private_key': 'dGVzdA==', 'public_key': 'dGVzdA=='},
            'storage': {'swift': swift},
        }
        return subprocess.run(
            ['helm', 'template', 'test', str(CHART), '-f', '-'],
            input=yaml.safe_dump(values), text=True, capture_output=True, check=False)

    def external_config(self):
        return {'enabled': True, 'external_secret': {
            'enabled': True, 'store_name': 'test-vault', 'remote_key': 'ci/swift',
            'username_property': 'user', 'password_property': 'password'}}

    def documents(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return [doc for doc in yaml.safe_load_all(result.stdout) if doc]

    def assert_consumers(self, docs, expected_secret):
        found = {}
        for doc in docs:
            if doc['kind'] != 'Deployment':
                continue
            for container in doc['spec']['template']['spec']['containers']:
                for env in container.get('env', []):
                    if env['name'].endswith(('SWIFT_USERNAME', 'SWIFT_PASSWORD')):
                        ref = env['valueFrom']['secretKeyRef']
                        self.assertEqual(ref['name'], expected_secret)
                        found.setdefault(doc['metadata']['name'], set()).add(ref['key'])
        self.assertEqual(found, {name: {'username', 'password'} for name in (
            'infrabox-api', 'infrabox-checker', 'infrabox-gc', 'infrabox-docker-registry')})

    def test_external_credentials_need_no_plaintext_values(self):
        docs = self.documents(self.render(self.external_config()))
        external = [d for d in docs if d['kind'] == 'ExternalSecret']
        self.assertEqual(len(external), 1)
        spec = external[0]['spec']
        self.assertEqual(spec['secretStoreRef'], {'name': 'test-vault', 'kind': 'ClusterSecretStore'})
        self.assertEqual(spec['target']['name'], 'infrabox-swift-external-credentials')
        self.assertEqual(spec['target']['creationPolicy'], 'Owner')
        self.assertEqual(spec['data'], [
            {'secretKey': 'username', 'remoteRef': {'key': 'ci/swift', 'property': 'user'}},
            {'secretKey': 'password', 'remoteRef': {'key': 'ci/swift', 'property': 'password'}}])
        self.assertFalse(any(d['kind'] == 'Secret' and 'swift' in d['metadata']['name'] for d in docs))
        self.assert_consumers(docs, 'infrabox-swift-external-credentials')

    def test_external_mode_does_not_render_leftover_inline_credentials(self):
        config = self.external_config()
        config.update(username='unused-username-marker', password='unused-password-marker')
        result = self.render(config)
        self.documents(result)
        for value in (config['username'], config['password']):
            self.assertFalse(value in result.stdout, 'Inline credential was rendered')
            self.assertFalse(base64.b64encode(value.encode()).decode() in result.stdout,
                             'Base64 inline credential was rendered')

    def test_legacy_credentials_and_consumer_references_are_preserved(self):
        docs = self.documents(self.render({'enabled': True, 'username': 'legacy-user', 'password': 'test-only'}))
        self.assertFalse(any(d['kind'] == 'ExternalSecret' for d in docs))
        secret = next(d for d in docs if d['metadata']['name'] == 'infrabox-swift-credentials')
        self.assertEqual(base64.b64decode(secret['data']['password']).decode(), 'test-only')
        self.assert_consumers(docs, 'infrabox-swift-credentials')

    def test_disabled_swift_creates_no_credential_resources(self):
        config = self.external_config()
        config['enabled'] = False
        docs = self.documents(self.render(config))
        self.assertFalse(any(d['kind'] in ('Secret', 'ExternalSecret') and 'swift' in d['metadata']['name'] for d in docs))

    def test_external_mode_requires_store_and_path(self):
        for field in ('store_name', 'remote_key'):
            with self.subTest(field=field):
                config = self.external_config()
                config['external_secret'][field] = ''
                result = self.render(config)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('storage.swift.external_secret.' + field + ' is required', result.stderr)


if __name__ == '__main__':
    unittest.main()
