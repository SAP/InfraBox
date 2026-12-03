"""Verify migration Job completion is not held open by Cloud SQL Proxy."""
from pathlib import Path
import subprocess
import unittest

import yaml

CHART = Path(__file__).resolve().parents[3] / 'deploy' / 'infrabox'


class MigrationJobTest(unittest.TestCase):
    def render_job(self, version, cloudsql=True):
        values = {
            'host': 'infrabox.example.test',
            'admin': {'email': 'test@example.test', 'password': 'test-only',
                      'private_key': 'dGVzdA==', 'public_key': 'dGVzdA=='},
            'database': {'cloudsql': {
                'enabled': cloudsql, 'db': 'testdb', 'username': 'testuser',
                'password': 'test-only', 'service_account': 'dGVzdC1vbmx5',
                'instance_connection_name': 'project:region:instance'},
                'postgres': {'enabled': not cloudsql, 'host': 'postgres',
                             'db': 'testdb', 'username': 'testuser', 'password': 'test-only'}},
        }
        result = subprocess.run(
            ['helm', 'template', 'test', str(CHART), '--kube-version', version, '-f', '-'],
            input=yaml.safe_dump(values), text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return next(d for d in yaml.safe_load_all(result.stdout)
                    if d and d['kind'] == 'Job' and d['metadata']['name'] == 'infrabox-db-migration')

    def test_supported_clusters_stop_proxy_when_migration_finishes(self):
        for version in ('1.29.0', '1.36.5'):
            with self.subTest(version=version):
                job = self.render_job(version)
                spec = job['spec']['template']['spec']
                self.assertEqual([c['name'] for c in spec['containers']], ['migrate'])
                self.assertEqual(len(spec.get('initContainers', [])), 1)
                proxy = spec['initContainers'][0]
                self.assertEqual(proxy['name'], 'cloudsql-proxy')
                self.assertEqual(proxy['restartPolicy'], 'Always')
                self.assertEqual(proxy['image'], 'gcr.io/cloudsql-docker/gce-proxy:1.09')
                self.assertIn('-instances=project:region:instance=tcp:5432', proxy['command'])
                self.assertIn('-credential_file=/secrets/cloudsql/credentials.json', proxy['command'])
                self.assertTrue(any(m['mountPath'] == '/secrets/cloudsql' for m in proxy['volumeMounts']))
                self.assertEqual(spec['restartPolicy'], 'OnFailure')
                self.assertEqual(job['metadata']['annotations']['argocd.argoproj.io/hook'], 'Sync')
                self.assertEqual(job['metadata']['annotations']['argocd.argoproj.io/hook-delete-policy'], 'BeforeHookCreation')

    def test_older_clusters_keep_compatible_container_schema(self):
        spec = self.render_job('1.28.15')['spec']['template']['spec']
        self.assertFalse(spec.get('initContainers'))
        self.assertEqual([c['name'] for c in spec['containers']], ['cloudsql-proxy', 'migrate'])
        self.assertTrue(all('restartPolicy' not in c for c in spec['containers']))

    def test_postgres_migration_does_not_create_a_proxy(self):
        spec = self.render_job('1.36.5', cloudsql=False)['spec']['template']['spec']
        self.assertFalse(spec.get('initContainers'))
        self.assertEqual([c['name'] for c in spec['containers']], ['migrate'])


if __name__ == '__main__':
    unittest.main()
