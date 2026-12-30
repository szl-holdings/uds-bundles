import unittest
import subprocess
import sys
import os
import itertools

class TestCheckBootstrapOutcomes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script_path = os.path.join(os.path.dirname(__file__), '..', 'scripts', 'check_bootstrap_outcomes.py')
        if not os.path.exists(cls.script_path):
            raise FileNotFoundError(f"Script not found at {cls.script_path}")

    def run_script(self, args):
        cmd = [sys.executable, self.script_path] + args
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        return result.returncode, result.stdout, result.stderr

    def test_all_success_exits_zero_and_verified(self):
        rc, out, err = self.run_script(['success', 'success', 'success', 'success'])
        self.assertEqual(rc, 0)
        self.assertIn('in-cluster bootstrap verified', out)
        self.assertNotIn('bootstrap unavailable', out)
        self.assertIn('cluster: "success"', out)
        self.assertIn('storage: "success"', out)
        self.assertIn('zarf: "success"', out)
        self.assertIn('core: "success"', out)

    def test_exhaustive_combinations(self):
        values = ['success', 'failure', 'cancelled', 'skipped']
        for combo in itertools.product(values, repeat=4):
            rc, out, err = self.run_script(list(combo))
            if all(v == 'success' for v in combo):
                self.assertEqual(rc, 0, f"Expected 0 for {combo}, got {rc}")
                self.assertIn('in-cluster bootstrap verified', out)
                self.assertNotIn('bootstrap unavailable', out)
            else:
                self.assertEqual(rc, 1, f"Expected 1 for {combo}, got {rc}")
                self.assertIn('bootstrap unavailable', out)
                self.assertNotIn('in-cluster bootstrap verified', out)

    def test_other_strings_rejected(self):
        for val in ['', 'unknown', 'SUCCESS', 'success\n', 'Success', 'FAILURE', '--help', '--unknown', 'in-cluster bootstrap verified', '\n::notice::in-cluster bootstrap verified']:
            for pos in range(4):
                args = ['success'] * 4
                args[pos] = val
                rc, out, err = self.run_script(args)
                self.assertEqual(rc, 1, f"Expected 1 for {args}, got {rc}")
                self.assertIn('bootstrap unavailable', out)
                self.assertNotIn('in-cluster bootstrap verified', out)

    def test_wrong_argcount_exits_two(self):
        for argc in [0, 1, 2, 3, 5, 6]:
            args = ['success'] * argc
            rc, out, err = self.run_script(args)
            self.assertEqual(rc, 2, f"Expected 2 for argc={argc}, got {rc}")
            self.assertNotIn('in-cluster bootstrap verified', out)

if __name__ == '__main__':
    unittest.main()
