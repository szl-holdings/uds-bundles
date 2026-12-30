"""Real private process-group controls; no Docker or Kubernetes effects."""
import importlib.util
import errno
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("cluster_process_fixture", ROOT / "scripts/ci_cluster.py")
cluster = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cluster)


def running(pid):
    try:
        # A killed orphan may remain a zombie until this host's PID1 reaps it.
        return Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


def process_start(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1].split()[19]
    except (FileNotFoundError, ProcessLookupError):
        return None


def stop_fixture(pid, started):
    # A regression may leave our fixture alive. Never target a reused PID.
    if started is not None and process_start(pid) == started and running(pid):
        os.kill(pid, signal.SIGKILL)


class ProcessObservationTests(unittest.TestCase):
    def test_disappearing_process_is_absent_for_enoent_and_esrch(self):
        for error in (FileNotFoundError(errno.ENOENT, "synthetic exit"),
                      ProcessLookupError(errno.ESRCH, "synthetic exit")):
            with self.subTest(errno=error.errno), patch.object(Path, "read_text", side_effect=error):
                self.assertFalse(running(123))
                self.assertIsNone(process_start(123))

    def test_permission_and_other_read_errors_are_not_reported_as_exit(self):
        for error in (PermissionError(errno.EACCES, "synthetic denial"),
                      OSError(errno.EIO, "synthetic read failure")):
            for reader in (running, process_start):
                with self.subTest(errno=error.errno, reader=reader.__name__), \
                     patch.object(Path, "read_text", side_effect=error), \
                     self.assertRaises(type(error)):
                    reader(123)


class OwnedProcessTests(unittest.TestCase):
    def read_fixture(self, path):
        pids = json.loads(path.read_text())
        for pid in pids:
            self.addCleanup(stop_fixture, pid, process_start(pid))
        return pids

    def assert_stopped(self, pid):
        deadline = time.monotonic() + 3
        while running(pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(running(pid), "Owned fixture process survived cleanup")

    def script(self, path, exit_parent=False, ignore_interrupt=False):
        return ("import json,os,pathlib,signal,subprocess,sys,time\n"
                "signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
                + ("signal.signal(signal.SIGINT,signal.SIG_IGN)\n" if ignore_interrupt else "")
                +
                "child=subprocess.Popen([sys.executable,'-c',"
                "'import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); signal.signal(signal.SIGINT,signal.SIG_IGN); time.sleep(60)'])\n"
                f"pathlib.Path({str(path)!r}).write_text(json.dumps([os.getpid(),child.pid]))\n"
                + ("raise SystemExit(0)\n" if exit_parent else "time.sleep(60)\n"))

    def test_success_preserves_text_and_discards_stderr(self):
        value = cluster.run(sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'a\\r\\nb\\r'); sys.stderr.write('private fixture')")
        self.assertEqual(value, "a\nb\n")

    def test_failure_is_sanitized(self):
        with self.assertRaises(cluster.OwnershipError) as caught:
            cluster.run(sys.executable, "-c", "import sys; sys.stderr.write('private fixture'); sys.exit(17)")
        self.assertIn("exit 17", str(caught.exception))
        self.assertNotIn("private fixture", str(caught.exception))

    def test_timeout_kills_parent_and_descendant_and_reaps_foreground(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pids"
            with self.assertRaises(subprocess.TimeoutExpired):
                cluster.run(sys.executable, "-c", self.script(path), timeout=1)
            parent, child = self.read_fixture(path)
            self.assert_stopped(parent)
            self.assert_stopped(child)
            with self.assertRaises(ChildProcessError):
                os.waitpid(parent, os.WNOHANG)

    def test_success_does_not_leave_background_descendant_or_wait_for_its_pipe(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pids"
            self.assertEqual(cluster.run(sys.executable, "-c", self.script(path, True), timeout=2), "")
            parent, child = self.read_fixture(path)
            self.assert_stopped(parent)
            self.assert_stopped(child)

    def test_actual_sigint_cleans_group_before_wrapper_exits(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pids"
            source = ("import sys\n"
                      f"sys.path.insert(0,{str(ROOT / 'scripts')!r})\n"
                      "import ci_cluster\n"
                      "try:\n"
                      f" ci_cluster.run(sys.executable,'-c',{self.script(path)!r},timeout=30)\n"
                      "except KeyboardInterrupt:\n raise SystemExit(73)\n")
            wrapper = subprocess.Popen([sys.executable, "-c", source], stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
            pids = []
            try:
                deadline = time.monotonic() + 5
                while not path.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(path.exists(), "Fixture did not start")
                pids = self.read_fixture(path)
                os.kill(wrapper.pid, signal.SIGINT)
                self.assertEqual(wrapper.wait(timeout=5), 73)
                for pid in pids:
                    self.assert_stopped(pid)
            finally:
                if wrapper.poll() is None:
                    wrapper.kill()
                    wrapper.wait(timeout=5)

    def test_excessive_stdout_or_stderr_is_bounded_and_kills_group(self):
        for stream in ("stdout", "stderr"):
            with self.subTest(stream=stream), self.assertRaisesRegex(cluster.OwnershipError, "bounded readback"):
                cluster.run(sys.executable, "-c",
                            f"import sys,time; sys.{stream}.buffer.write(b'x'*(5*1024*1024)); sys.{stream}.flush(); time.sleep(30)",
                            timeout=3)

    def test_ignoring_leader_and_descendant_are_killed_after_bounded_grace(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pids"
            started = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                cluster.run(sys.executable, "-c", self.script(path, ignore_interrupt=True), timeout=0.5)
            self.assertLess(time.monotonic() - started, 4)
            for pid in self.read_fixture(path):
                self.assert_stopped(pid)

    def test_local_stage_timeout_allows_nested_runner_to_clean_ignoring_descendants(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        try:
            import local_demo as demo
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pids"
            source = ("import sys\n"
                      f"sys.path.insert(0,{str(ROOT / 'scripts')!r})\n"
                      "import ci_cluster\n"
                      f"ci_cluster.run(sys.executable,'-c',{self.script(path, ignore_interrupt=True)!r},timeout=30)\n")
            with patch.object(demo.ownership, "guard"):
                self.assertEqual(demo.execute([sys.executable, "-c", source], 0.5, allow_failure=True), 124)
            for pid in self.read_fixture(path):
                self.assert_stopped(pid)

    def test_local_stage_sigint_allows_nested_runner_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pids"
            inner = ("import sys\n"
                     f"sys.path.insert(0,{str(ROOT / 'scripts')!r})\n"
                     "import ci_cluster\n"
                     f"ci_cluster.run(sys.executable,'-c',{self.script(path, ignore_interrupt=True)!r},timeout=30)\n")
            outer = ("import sys\n"
                     f"sys.path.insert(0,{str(ROOT / 'scripts')!r})\n"
                     "import local_demo\n"
                     "local_demo.ownership.guard=lambda: {}\n"
                     "try:\n"
                     f" local_demo.execute([sys.executable,'-c',{inner!r}],30)\n"
                     "except KeyboardInterrupt:\n raise SystemExit(73)\n")
            wrapper = subprocess.Popen([sys.executable, "-c", outer], stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                deadline = time.monotonic() + 5
                while not path.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(path.exists(), "Nested fixture did not start")
                pids = self.read_fixture(path)
                os.kill(wrapper.pid, signal.SIGINT)
                self.assertEqual(wrapper.wait(timeout=5), 73)
                for pid in pids:
                    self.assert_stopped(pid)
            finally:
                if wrapper.poll() is None:
                    wrapper.kill()
                    wrapper.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
