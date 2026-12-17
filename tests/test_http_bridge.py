"""HttpBridgeDevice (the Mac-side client of pi-hid-bridge) against a local server
with fake HID devices."""

import os
import unittest

import helpers
from helpers import kb, mabs
from aikvm import devices
from aikvm.devices.base import NoCredentials, smoke
from aikvm.devices.bridge import BridgeError
from aikvm.devices.http_bridge import HttpBridgeDevice

TOKEN = "client-test-token-0123456789"


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.pi = helpers.LocalPi(TOKEN)
        self.dev = self.pi.dev
        self.api = HttpBridgeDevice(self.pi.url, TOKEN)

    def tearDown(self):
        self.pi.close()
        for k in ("AIKVM_PI_PASSWORD", "AIKVM_PI_URL"):
            os.environ.pop(k, None)

    def test_round_trip(self):
        self.assertTrue(self.api.status().ok)
        self.api.click("left", 1, 1919, 1079, 1920, 1080)
        self.api.transport.call("keyboard/type", {"text": "ok", "delay_ms": 0})
        self.api.press("ctrl+a")
        self.api.scroll(-1)
        self.api.drag(0, 0, 10, 10, 1920, 1080)
        self.api.run([{"press": "tab"}])
        self.api.release_all()
        self.assertEqual(kb(self.dev.reports("keyboard")[-1]), (0, []))
        self.assertEqual(mabs(self.dev.reports("mouse_abs")[-1])[0], 0)

    def test_errors_carry_status(self):
        with self.assertRaises(BridgeError) as cm:
            self.api.transport.call("keyboard/press", {"keys": "ctrl+banana"})
        self.assertEqual(cm.exception.status, 400)
        self.assertIn("banana", str(cm.exception))
        # The device validates on the Mac first: nothing is sent.
        with self.assertRaisesRegex(ValueError, "banana"):
            self.api.press("ctrl+banana")
        self.assertEqual(self.dev.reports("keyboard"), [])

    def test_password_required(self):
        api = HttpBridgeDevice(self.pi.url, None)
        st = api.status()
        self.assertFalse(st.ok)
        self.assertIn("AIKVM_PI_PASSWORD", st.error)
        with self.assertRaises(NoCredentials):
            api.press("a")

    def test_non_ascii_password_refused_before_sending(self):
        api = HttpBridgeDevice(self.pi.url, "pässwörd€-long-enough")
        with self.assertRaisesRegex(NoCredentials, "ASCII"):
            api.press("a")

    def test_password_from_env(self):
        os.environ["AIKVM_PI_PASSWORD"] = TOKEN
        os.environ["AIKVM_PI_URL"] = self.pi.url + "/"
        dev = devices.from_config({})
        self.assertEqual((dev.address, dev.transport.password), (self.pi.url, TOKEN))
        self.assertEqual(dev.instance_id, f"pi-http:{self.pi.url}")
        self.assertTrue(dev.status().ok)

    def test_wrong_password(self):
        st = HttpBridgeDevice(self.pi.url, "wrong-password-0000").status()
        self.assertTrue(st.reachable)
        self.assertFalse(st.auth_ok)
        self.assertIn("rejected the password", st.error)

    def test_smoke_passes_except_usb_link(self):
        lines = []
        smoke(self.api, out=lines.append)
        failed = [line for line in lines if line.strip().startswith("FAIL")]
        # There is no real USB controller on a dev machine; everything else passes.
        self.assertEqual(len(failed), 1, "\n".join(lines))
        self.assertIn("target connected", failed[0])
        self.assertTrue(any("wrong password rejected" in line and "PASS" in line for line in lines))


if __name__ == "__main__":
    unittest.main()
