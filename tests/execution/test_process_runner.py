from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

from execution.process import LocalProcessRunner, ProcessState


class LocalProcessRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.runner = LocalProcessRunner(Path(self.temporary_directory.name) / "logs", cancellation_grace_seconds=0.1)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_captures_stdout_stderr_pid_and_successful_exit(self) -> None:
        handle = self.runner.start(
            (
                sys.executable,
                "-c",
                "import sys; print('stdout evidence'); print('stderr evidence', file=sys.stderr)",
            ),
            run_id="success",
        )

        result = self.runner.wait(handle, timeout_seconds=3)

        self.assertEqual(result.state, ProcessState.SUCCEEDED)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.pid, handle.pid)
        self.assertIn("stdout evidence", result.stdout_path.read_text(encoding="utf-8"))
        self.assertIn("stderr evidence", result.stderr_path.read_text(encoding="utf-8"))
        self.assertTrue(result.metadata_path.is_file())

    def test_timeout_is_enforced_without_polling_and_logs_are_preserved(self) -> None:
        handle = self.runner.start(
            (
                sys.executable,
                "-c",
                "import sys, time; print('before timeout', flush=True); time.sleep(30)",
            ),
            timeout_seconds=0.15,
            run_id="timeout",
        )

        result = self.runner.wait(handle, timeout_seconds=3)

        self.assertEqual(result.state, ProcessState.TIMED_OUT)
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("before timeout", result.stdout_path.read_text(encoding="utf-8"))
        self.assertTrue(result.stdout_path.is_file())
        self.assertTrue(result.stderr_path.is_file())

    def test_cancel_and_nonzero_exit_are_classified(self) -> None:
        failing = self.runner.start((sys.executable, "-c", "raise SystemExit(7)"), run_id="failure")
        failure_result = self.runner.wait(failing, timeout_seconds=3)
        self.assertEqual(failure_result.state, ProcessState.FAILED)
        self.assertEqual(failure_result.exit_code, 7)

        running = self.runner.start((sys.executable, "-c", "import time; time.sleep(30)"), run_id="cancel")
        deadline = time.monotonic() + 2
        while running._process.poll() is None and time.monotonic() < deadline:
            break
        cancellation = self.runner.cancel(running)
        self.assertEqual(cancellation.state, ProcessState.CANCELLED)
        self.assertNotEqual(cancellation.exit_code, 0)

    def test_explicit_environment_mode_does_not_merge_ambient_values(self) -> None:
        handle = self.runner.start(
            (
                sys.executable,
                "-c",
                (
                    "import os,sys; "
                    "sys.stdout.write(os.environ.get('ORCHID_ALLOWED', '') + '|' + "
                    "str('PATH' in os.environ))"
                ),
            ),
            environment={"ORCHID_ALLOWED": "yes"},
            inherit_ambient_environment=False,
            run_id="explicit-environment",
        )
        result = self.runner.wait(handle, timeout_seconds=3)

        self.assertEqual(result.state, ProcessState.SUCCEEDED)
        self.assertEqual(result.stdout_path.read_text(encoding="utf-8"), "yes|False")


if __name__ == "__main__":
    unittest.main()
