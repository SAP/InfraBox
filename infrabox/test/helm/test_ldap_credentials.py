"""Render LDAP credentials and verify Vault-backed and legacy consumers."""
from pathlib import Path
import base64
import subprocess
import unittest

import yaml

CHART = Path(__file__).resolve().parents[3] / 'deploy' / 'infrabox'


class LDAPCredentialsTest(unittest.TestCase):
    def render(self, ldap):
        values = {
            'host': 'infrabox.example.test',
            'ha': {'enabled': True, 'global_host': 'infrabox.example.test'},
            'admin': {'email': 'test@example.test', 'password': 'test-only',
                      'private_key': 'dGVzdA==', 'public_key': 'dGVzdA=='},
            'account': {'ldap': ldap},
        }
        return subprocess.run(
            ['helm', 'template', 'test', str(CHART), '-f', '-'],
            input=yaml.safe_dump(values), text=True, capture_output=True, check=False)

    def documents(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return [doc for doc in yaml.safe_load_all(result.stdout) if doc]

    def external_config(self):
        return {'enabled': True, 'url': 'ldaps://ldap.example.test:636',
                'base': 'DC=example,DC=test',
                'external_secret': {'enabled': True, 'store_name': 'test-vault',
                                    'remote_key': 'system-access/t_users/test-ldap'}}

    def test_external_mode_maps_credentials_and_preserves_api_references(self):
        docs = self.documents(self.render(self.external_config()))
        external = [d for d in docs if d['kind'] == 'ExternalSecret']
        self.assertEqual(len(external), 1)
        doc = external[0]
        self.assertEqual(doc['metadata']['name'], 'infrabox-ldap')
        self.assertEqual(doc['metadata']['namespace'], 'infrabox-system')
        self.assertEqual(doc['metadata']['annotations']['argocd.argoproj.io/sync-wave'], '-1')
        self.assertEqual(doc['spec']['refreshInterval'], '1h')
        self.assertEqual(doc['spec']['secretStoreRef'],
                         {'name': 'test-vault', 'kind': 'ClusterSecretStore'})
        self.assertEqual(doc['spec']['target'], {
            'name': 'infrabox-ldap', 'creationPolicy': 'Owner',
            'template': {'engineVersion': 'v2', 'type': 'Opaque',
                         'data': {'dn': '{{ .dn }}', 'password': '{{ .password }}'}}})
        self.assertEqual(doc['spec']['data'], [
            {'secretKey': key, 'remoteRef':
             {'key': 'system-access/t_users/test-ldap', 'property': key}}
            for key in ('dn', 'password')])
        self.assertFalse(any(d['kind'] == 'Secret' and
                             d['metadata']['name'] == 'infrabox-ldap' for d in docs))
        system = next(d for d in docs if d['kind'] == 'Namespace' and
                      d['metadata']['name'] == 'infrabox-system')
        self.assertEqual(system['metadata']['annotations']['argocd.argoproj.io/sync-wave'], '-2')
        refs = {}
        for deployment in docs:
            if deployment['kind'] != 'Deployment':
                continue
            for container in deployment['spec']['template']['spec']['containers']:
                for env in container.get('env', []):
                    if env['name'] in ('INFRABOX_ACCOUNT_LDAP_DN', 'INFRABOX_ACCOUNT_LDAP_PASSWORD'):
                        refs[env['name']] = env['valueFrom']['secretKeyRef']
        self.assertEqual(refs, {
            'INFRABOX_ACCOUNT_LDAP_DN': {'name': 'infrabox-ldap', 'key': 'dn'},
            'INFRABOX_ACCOUNT_LDAP_PASSWORD': {'name': 'infrabox-ldap', 'key': 'password'}})

    def test_short_username_template_and_custom_vault_fields(self):
        config = self.external_config()
        template = 'CN={{ .dn }},OU=ServiceAccounts,DC=example,DC=test'
        config['external_secret'].update({
            'dn_property': 'user', 'password_property': 'bind_password',
            'dn_template': template, 'refresh_interval': '5m', 'store_kind': 'SecretStore'})
        docs = self.documents(self.render(config))
        spec = next(d['spec'] for d in docs if d['kind'] == 'ExternalSecret')
        self.assertEqual(spec['target']['template']['data']['dn'], template)
        self.assertEqual(spec['refreshInterval'], '5m')
        self.assertEqual(spec['secretStoreRef']['kind'], 'SecretStore')
        self.assertEqual([item['remoteRef']['property'] for item in spec['data']],
                         ['user', 'bind_password'])

    def test_legacy_mode_preserves_inline_secret(self):
        config = self.external_config()
        del config['external_secret']
        config.update({'dn': 'CN=legacy,DC=example,DC=test', 'password': 'legacy-test-only'})
        docs = self.documents(self.render(config))
        self.assertFalse(any(d['kind'] == 'ExternalSecret' for d in docs))
        secrets = [d for d in docs if d['kind'] == 'Secret' and
                   d['metadata']['name'] == 'infrabox-ldap']
        self.assertEqual(len(secrets), 1)
        self.assertEqual({k: base64.b64decode(v).decode() for k, v in secrets[0]['data'].items()},
                         {key: config[key] for key in ('dn', 'password')})

    def test_disabled_ldap_emits_no_credentials_or_namespace_wave(self):
        docs = self.documents(self.render({'enabled': False, 'external_secret': {'enabled': True}}))
        self.assertFalse(any(d['metadata']['name'] == 'infrabox-ldap' for d in docs))
        for doc in docs:
            if doc['kind'] == 'Namespace':
                self.assertNotIn('argocd.argoproj.io/sync-wave', doc['metadata'].get('annotations', {}))

    def test_external_mode_requires_store_path_properties_and_dn_template(self):
        for field in ('store_name', 'remote_key', 'dn_property', 'password_property', 'dn_template'):
            with self.subTest(field=field):
                config = self.external_config()
                config['external_secret'][field] = ''
                result = self.render(config)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('account.ldap.external_secret.' + field + ' is required', result.stderr)


if __name__ == '__main__':
    unittest.main()
