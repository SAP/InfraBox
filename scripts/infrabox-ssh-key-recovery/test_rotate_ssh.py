import importlib.util
from pathlib import Path
import unittest

MODULE = Path(__file__).with_name('infrabox-rotate-ssh.py')

class RotationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if MODULE.exists():
            spec = importlib.util.spec_from_file_location('rotate_ssh', MODULE)
            cls.module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cls.module)
        else:
            cls.module = None

    def coordinator(self):
        self.assertIsNotNone(self.module, 'Rotation implementation is missing')
        return self.module.rotate

    def test_healthy_key_does_not_rotate(self):
        events = []
        result = self.coordinator()('old', ['old'], lambda: events.append('create'),
            lambda: events.append('verify'), lambda: events.append('update'),
            lambda: 'old', lambda key: events.append('delete'))
        self.assertEqual(result, 'unchanged')
        self.assertEqual(events, [])

    def test_verification_failure_does_not_update_database(self):
        events = []
        def verify():
            events.append('verify')
            raise RuntimeError('SSH rejected')
        with self.assertRaises(RuntimeError):
            self.coordinator()('old', [], lambda: events.append('create') or ('new', 123),
                verify, lambda: events.append('update'), lambda: 'old',
                lambda key: events.append(('delete', key)))
        self.assertEqual(events, ['create', 'verify', ('delete', 123)])

    def test_success_verifies_before_database_update(self):
        events = []
        result = self.coordinator()('old', [], lambda: events.append('create') or ('new', 123),
            lambda: events.append('verify'), lambda: events.append('update'),
            lambda: 'new', lambda key: events.append(('delete', key)))
        self.assertEqual(result, 'updated')
        self.assertEqual(events, ['create', 'verify', 'update'])

    def test_concurrent_update_preserved(self):
        removed = []
        def update():
            raise RuntimeError('compare-and-set conflict')
        with self.assertRaises(RuntimeError):
            self.coordinator()('old', [], lambda: ('new', 123), lambda: None,
                update, lambda: 'other', removed.append)
        self.assertEqual(removed, [])

    def test_inflight_update_keeps_key_when_readback_still_has_old_value(self):
        removed = []
        def update():
            raise TimeoutError('remote transaction may still commit')
        with self.assertRaisesRegex(RuntimeError, 'retain new deploy key 123'):
            self.coordinator()('old', [], lambda: ('new', 123), lambda: None,
                update, lambda: 'old', removed.append)
        self.assertEqual(removed, [])

    def test_lost_commit_reply_with_committed_key_is_success(self):
        removed = []
        def update():
            raise RuntimeError('connection lost after commit')
        result = self.coordinator()('old', [], lambda: ('new', 123), lambda: None,
            update, lambda: 'new', removed.append)
        self.assertEqual(result, 'updated')
        self.assertEqual(removed, [])

    def test_unknown_commit_does_not_revoke_possibly_active_key(self):
        removed = []
        def unavailable():
            raise RuntimeError('unavailable')
        with self.assertRaises(RuntimeError):
            self.coordinator()('old', [], lambda: ('new', 123), lambda: None,
                unavailable, unavailable, removed.append)
        self.assertEqual(removed, [])

if __name__ == '__main__':
    unittest.main()
