"""Use generated inboxes and child processes to exercise the client lock."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_link import LinkError
from lwo_link import open_guard

KIT = Path(__file__).resolve().parents[1] / "kits" / "lwo_link" / "python"
CHILD = """
import os
import sys
sys.path.insert(0, sys.argv[1])
from lwo_link import open_guard
from lwo_link.lwo3 import LinkError

try:
    with open_guard.exclusive(sys.argv[2]):
        if sys.argv[3] == "crash":
            os._exit(31)
except LinkError as error:
    assert str(error) == open_guard.BUSY
    sys.exit(21)
"""


class OpenGuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()

    def child(self, action):
        return subprocess.run(
            [sys.executable, "-B", "-c", CHILD, str(KIT), str(self.folder), action],
            capture_output=True, text=True, timeout=5,
        )

    def test_concurrent_client_refuses_without_waiting(self):
        with open_guard.exclusive(self.folder):
            result = self.child("try")
            self.assertEqual(result.returncode, 21, result.stderr)
        result = self.child("try")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.folder / open_guard.LOCK_NAME).is_file())

    def test_process_exit_releases_lock_without_deleting_file(self):
        result = self.child("crash")
        self.assertEqual(result.returncode, 31, result.stderr)
        with open_guard.exclusive(self.folder):
            self.assertTrue((self.folder / open_guard.LOCK_NAME).is_file())

    def test_exception_in_operation_releases_lock(self):
        with self.assertRaisesRegex(ValueError, "operation failed"):
            with open_guard.exclusive(self.folder):
                raise ValueError("operation failed")
        with open_guard.exclusive(self.folder):
            pass

    @unittest.skipIf(os.name == "nt", "Creating a symlink can need extra permissions")
    def test_redirected_lock_is_refused(self):
        other = self.folder / "Other"
        other.write_bytes(b"keep")
        (self.folder / open_guard.LOCK_NAME).symlink_to(other)
        with self.assertRaisesRegex(LinkError, "redirected"):
            with open_guard.exclusive(self.folder):
                self.fail("redirected lock was acquired")
        self.assertEqual(other.read_bytes(), b"keep")
