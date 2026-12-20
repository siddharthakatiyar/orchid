from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

from tmux.sessions import TmuxManager


class TmuxManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        # Unix socket limits count the resolved absolute path, even when TMPDIR is nested.
        self.temporary_directory = tempfile.TemporaryDirectory(dir="/tmp", prefix="orchid-tmux-")
        self.socket = Path(self.temporary_directory.name) / "tmux" / "test.sock"
        self.manager = TmuxManager(self.socket, namespace="isolated")

    def tearDown(self) -> None:
        try:
            self.manager.kill_server_for_test()
        finally:
            self.temporary_directory.cleanup()

    def test_create_start_inspect_capture_and_terminate_named_session(self) -> None:
        created = self.manager.create_session("worker")
        self.assertEqual(created.name, "isolated-worker")
        self.assertEqual(created.window_count, 1)

        pane = self.manager.start_command(
            "worker",
            (sys.executable, "-c", "print('hello from isolated tmux')"),
            window_name="job",
        )
        self.assertTrue(pane.pane_id.startswith("%"))
        output = self._capture_until("worker", "hello from isolated tmux", target=pane.pane_id)
        self.assertIn("hello from isolated tmux", output)

        inspected = self.manager.inspect_session("worker")
        self.assertIsNotNone(inspected)
        assert inspected is not None
        self.assertEqual(inspected.name, "isolated-worker")
        self.assertGreaterEqual(len(inspected.panes), 2)
        self.assertTrue(self.manager.terminate_session("worker"))
        self.assertIsNone(self.manager.inspect_session("worker"))

    def test_reconciliation_reports_orphans_without_deleting_them(self) -> None:
        self.manager.create_session("expected")
        self.manager.create_session("orphan")

        reconciliation = self.manager.reconcile(["expected", "missing"])

        self.assertEqual(reconciliation.missing, ("isolated-missing",))
        self.assertEqual(reconciliation.orphaned, ("isolated-orphan",))
        orphaned = self.manager.detect_orphan_sessions(["expected", "missing"])
        self.assertEqual([session.name for session in orphaned], ["isolated-orphan"])
        self.assertIsNotNone(self.manager.inspect_session("orphan"))

    def _capture_until(self, session: str, expected: str, *, target: str) -> str:
        deadline = time.monotonic() + 3
        output = ""
        while time.monotonic() < deadline:
            output = self.manager.capture_recent_output(session, lines=50, target=target)
            if expected in output:
                return output
            time.sleep(0.05)
        self.fail(f"did not capture {expected!r}; captured {output!r}")


if __name__ == "__main__":
    unittest.main()
