"""Pi-side fixes: ASCII-only password, protocol version, HID reopen-and-retry,
and install.sh's password check (run with --check-only: no root, no changes)."""

import errno
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import helpers
from helpers import FakeDevices, kb
import hid
import server

INSTALL_SH = os.path.join(helpers.PAYLOAD, "install.sh")


class PasswordRuleTests(unittest.TestCase):
    def write(self, content):
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        self.addCleanup(os.remove, path)
        return path

    def test_non_ascii_password_stops_server(self):
        with self.assertRaisesRegex(SystemExit, "ASCII"):
            server.load_password(self.write("pässwörd€-long-enough\n"))

    def test_non_ascii_token_refused_by_make_server(self):
        dev = FakeDevices()
        self.addCleanup(dev.cleanup)
        c = hid.Controller(dev.paths, key_delay=0)
        with self.assertRaisesRegex(RuntimeError, "ASCII"):
            server.make_server(c, "pässwörd€-long-enough", "127.0.0.1", 0)

    def test_printable_ascii_with_symbols_ok(self):
        tricky = "p'a\"s$HOME`x`\\ !#;&|*?~ end"
        self.assertEqual(server.load_password(self.write(tricky + "\n")), tricky)


class ProtocolVersionTests(unittest.TestCase):
    def test_health_reports_protocol_version(self):
        pi = helpers.LocalPi("protocol-test-password")
        self.addCleanup(pi.close)
        from aikvm.devices.http_bridge import HttpBridgeDevice

        st = HttpBridgeDevice(pi.url, "protocol-test-password").status()
        self.assertEqual(st.details["protocol"], server.PROTOCOL_VERSION)
        self.assertEqual(server.PROTOCOL_VERSION, 1)


class HidWriterRetryTests(unittest.TestCase):
    def setUp(self):
        self.dev = FakeDevices()
        self.addCleanup(self.dev.cleanup)

    def test_stale_fd_is_reopened_once(self):
        # pihid-gadget restarted: the open fd reports ESHUTDOWN once; the write
        # must succeed after reopening, instead of failing the request.
        w = hid.HidWriter("keyboard", self.dev.paths["keyboard"])
        w.write(bytes(8))
        real_write, calls = os.write, []

        def flaky(fd, data):
            calls.append(fd)
            if len(calls) == 1:
                raise OSError(errno.ESHUTDOWN, "Cannot send after transport endpoint shutdown")
            return real_write(fd, data)

        with mock.patch.object(hid.os, "write", side_effect=flaky):
            w.write(bytes([2, 0, 4, 0, 0, 0, 0, 0]))
        self.assertEqual(len(calls), 2)
        self.assertEqual(kb(self.dev.reports("keyboard")[-1]), (2, [4]))

    def test_link_really_down_still_reports_unavailable(self):
        w = hid.HidWriter("keyboard", self.dev.paths["keyboard"])
        with mock.patch.object(hid.os, "write", side_effect=OSError(errno.ESHUTDOWN, "shutdown")):
            with self.assertRaisesRegex(hid.HidUnavailable, "USB link is down"):
                w.write(bytes(8))


@unittest.skipUnless(shutil.which("bash"), "bash not installed")
class InstallScriptPasswordTests(unittest.TestCase):
    def check(self, password):
        fd, path = tempfile.mkstemp()
        with os.fdopen(fd, "wb") as f:
            f.write(password.encode() + b"\n")
        self.addCleanup(os.remove, path)
        return subprocess.run(
            ["bash", INSTALL_SH, "--check-only", "--password-file", path],
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_accepts_printable_ascii(self):
        for pw in ["good-password-123", "p'a\"s$HOME`x`\\ !#;&|*?~ end"]:
            with self.subTest(pw=pw):
                out = self.check(pw)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIn("API password OK", out.stdout)

    def test_rejects(self):
        for pw, why in [
            ("short", "at least 12"),
            ("pässwörd€-long-enough", "printable ASCII"),
            ("tab\tinside-password", "printable ASCII"),
            (" leading-space-pw", "start or end"),
            ("trailing-space-pw ", "start or end"),
        ]:
            with self.subTest(pw=pw):
                out = self.check(pw)
                self.assertEqual(out.returncode, 1)
                self.assertIn(why, out.stderr)

    def test_without_check_only_needs_root(self):
        if os.geteuid() == 0:
            self.skipTest("running as root")
        out = subprocess.run(
            ["bash", INSTALL_SH, "--password-file", "/nonexistent"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(out.returncode, 1)
        self.assertIn("sudo", out.stderr)


if __name__ == "__main__":
    unittest.main()
