"""Contract tests every input device backend must pass.

To check a new backend: subclass DeviceContract + unittest.TestCase, and
implement make_device(capabilities=None) (return a ready device; pass
capabilities through so the degradation tests can switch features off),
sent() (how many things reached the target so far) and key_presses() (how many
key-down events reached the target so far).

Runs against FakeDevice, HttpBridgeDevice (the real pi-hid-bridge server on
localhost with fake HID files) and SerialBridgeDevice (a pty with a fake
firmware that runs the same command handlers).
"""

import unittest

import helpers
from helpers import kb
from aikvm.devices.base import Capabilities, DeviceStatus, InputDevice, NotSupported
from aikvm.devices.fake import FakeDevice
from aikvm.devices.http_bridge import HttpBridgeDevice
from aikvm.devices.serial_bridge import SerialBridgeDevice

PASSWORD = "contract-test-password"
W, H = 200, 100


class DeviceContract:
    def make_device(self, capabilities=None):
        raise NotImplementedError

    def sent(self):
        raise NotImplementedError

    def key_presses(self):
        raise NotImplementedError

    def setUp(self):
        self.d = self.make_device()

    # ---------------- identity and status

    def test_identity(self):
        self.assertIsInstance(self.d, InputDevice)
        self.assertIsInstance(self.d.capabilities, Capabilities)
        self.assertTrue(self.d.instance_id.startswith(self.d.type_name + ":"))
        self.assertIn(str(self.d.address), self.d.instance_id)

    def test_status(self):
        st = self.d.status()
        self.assertIsInstance(st, DeviceStatus)
        self.assertTrue(st.reachable and st.auth_ok and st.ok, st.error)
        self.assertIn(st.target_connected, (True, False, None))
        self.assertTrue(st.to_dict()["ok"])

    def test_supported_keys(self):
        k = self.d.supported_keys()
        for name in ("a", "enter", "f5", "nonus_hash", "space"):
            self.assertIn(name, k["keys"])
        for name in ("shift", "ralt", "cmd"):
            self.assertIn(name, k["modifiers"])

    # ---------------- actions that work

    def test_pointer_actions(self):
        before = self.sent()
        self.d.move(10, 10, W, H)
        self.d.click("left", 1, W - 1, H - 1, W, H)
        self.d.click("right", 2)
        self.d.button_down("left", 5, 5, W, H)
        self.d.button_up("left")
        self.d.scroll(-3)
        self.d.scroll(2, 1, 50, 50, W, H)
        self.d.drag(0, 0, W - 1, H - 1, W, H)
        self.d.move_relative(5, -5)
        self.assertGreater(self.sent(), before)

    def test_keys(self):
        self.d.press("ctrl+a")
        self.d.press("down", repeat=3)
        self.d.key_down("x")
        self.d.key_up("x")
        self.assertEqual(self.key_presses(), 1 + 3 + 1)

    def test_run_batch_with_sleep_and_split(self):
        n = self.d.capabilities.max_batch + 5
        actions = [{"press": "a"}] * n + [{"sleep": 1}, {"press": "shift+2"}]
        self.assertEqual(self.d.run(actions), n + 2)
        self.assertEqual(self.key_presses(), n + 1)

    def test_release_all(self):
        self.d.key_down("ctrl")
        self.assertEqual(self.d.release_all(), [])

    # ---------------- invalid input: ValueError, nothing sent

    def test_invalid_input_sends_nothing(self):
        bad = [
            lambda: self.d.press("ctrl+banana"),
            lambda: self.d.key_down("nope"),
            lambda: self.d.move(W, 5, W, H),  # outside the frame
            lambda: self.d.move(5, 5, None, None),  # no frame size
            lambda: self.d.click("left", 1, 5, None, W, H),
            lambda: self.d.click("sideways"),
            lambda: self.d.click("left", 4),
            lambda: self.d.drag(0, 0, W + 10, 5, W, H),
            lambda: self.d.scroll(0, 0),
            lambda: self.d.run([]),
            lambda: self.d.run([{"press": "a"}, {"press": "nope"}]),  # checked before sending
            lambda: self.d.run([{"jump": 1}]),
            lambda: self.d.run([{"sleep": 99999}]),
        ]
        before = self.sent()
        for i, call in enumerate(bad):
            with self.subTest(i=i), self.assertRaises(ValueError):
                call()
        self.assertEqual(self.sent(), before)

    # ---------------- missing capabilities: clear errors, no guessing

    def test_without_absolute_pointer(self):
        d = self.make_device(Capabilities(absolute_pointer=False))
        before = self.sent()
        for call in (
            lambda: d.click("left", 1, 5, 5, W, H),
            lambda: d.move(5, 5, W, H),
            lambda: d.drag(0, 0, 5, 5, W, H),
        ):
            with self.assertRaisesRegex(NotSupported, "absolute pointer"):
                call()
        self.assertEqual(self.sent(), before)
        d.click("left")  # where the pointer is still works
        self.assertGreater(self.sent(), before)

    def test_without_media_keys(self):
        d = self.make_device(Capabilities(media_keys=False))
        with self.assertRaisesRegex(ValueError, "media"):
            d.press("volumeup")

    def test_max_keys_per_report(self):
        d = self.make_device(Capabilities(max_keys_per_report=2))
        with self.assertRaisesRegex(ValueError, "at most 2"):
            d.press("a+b+c")
        d.press("ctrl+a+b")


class FakeDeviceContract(DeviceContract, unittest.TestCase):
    def setUp(self):
        self.devs = []
        super().setUp()

    def make_device(self, capabilities=None):
        self.devs.append(FakeDevice(capabilities=capabilities))
        return self.devs[-1]

    def sent(self):
        return sum(len(d.calls) for d in self.devs)

    def key_presses(self):
        return sum(1 for d in self.devs for c in d.calls if c[0] in ("press", "key_down"))


class HidCountingMixin:
    def sent(self):
        return self.hid.total()

    def key_presses(self):
        """Key-down transitions: keyboard reports whose (non-modifier) key set grew."""
        n, prev = 0, []
        for r in self.hid.reports("keyboard"):
            keys = kb(r)[1]
            n += any(k not in prev for k in keys)
            prev = keys
        return n


class HttpBridgeContract(HidCountingMixin, DeviceContract, unittest.TestCase):
    def setUp(self):
        self.pi = helpers.LocalPi(PASSWORD)
        self.hid = self.pi.dev
        super().setUp()

    def tearDown(self):
        self.pi.close()

    def make_device(self, capabilities=None):
        return HttpBridgeDevice(self.pi.url, PASSWORD, capabilities=capabilities)


class SerialBridgeContract(HidCountingMixin, DeviceContract, unittest.TestCase):
    def setUp(self):
        self.fw = helpers.FakeFirmware(PASSWORD)
        self.hid = self.fw.dev
        self.opened = []
        super().setUp()

    def tearDown(self):
        for d in self.opened:
            d.transport.close()
        self.fw.close()

    def make_device(self, capabilities=None):
        d = SerialBridgeDevice(self.fw.port, PASSWORD, timeout=5, capabilities=capabilities)
        self.opened.append(d)
        return d


class SerialSpecificTests(unittest.TestCase):
    def setUp(self):
        self.fw = helpers.FakeFirmware(
            PASSWORD, capabilities={"absolute_pointer": False, "host_connection_signal": False}
        )
        self.addCleanup(self.fw.close)

    def test_wrong_password(self):
        d = SerialBridgeDevice(self.fw.port, "wrong-password-000", timeout=5)
        self.addCleanup(d.transport.close)
        st = d.status()
        self.assertTrue(st.reachable)
        self.assertFalse(st.auth_ok)

    def test_capabilities_from_hello_and_unknown_host_link(self):
        d = SerialBridgeDevice(self.fw.port, PASSWORD, timeout=5)
        self.addCleanup(d.transport.close)
        st = d.status()
        self.assertTrue(st.ok)
        self.assertIsNone(st.target_connected)
        self.assertFalse(d.capabilities.absolute_pointer)
        with self.assertRaises(NotSupported):
            d.click("left", 1, 1, 1, W, H)

    def test_smoke_wrong_password_step_and_reconnect(self):
        d = SerialBridgeDevice(self.fw.port, PASSWORD, timeout=5)
        self.addCleanup(d.transport.close)
        d.transport.check_wrong_password_rejected()  # closes the session
        d.press("a")  # reopens and says hello again
        self.assertEqual(self.fw.requests.count("hello"), 3)

    def test_no_reply_times_out_as_device_error(self):
        from aikvm.devices.base import DeviceError
        import os

        master, slave = os.openpty()  # a "board" that never answers
        self.addCleanup(os.close, slave)
        self.addCleanup(os.close, master)
        d = SerialBridgeDevice(os.ttyname(slave), PASSWORD, timeout=0.5)
        self.addCleanup(d.transport.close)
        with self.assertRaisesRegex(DeviceError, "no reply"):
            d.press("a")
        self.assertFalse(d.status().reachable)


if __name__ == "__main__":
    unittest.main()
