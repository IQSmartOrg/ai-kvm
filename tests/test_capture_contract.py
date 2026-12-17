"""Contract tests every capture backend must pass: FakeCapture, and the real
ffmpeg pipeline of FfmpegAvfoundationCapture fed by ffmpeg's lavfi test pattern
instead of a capture card (the device list is faked, so no camera is opened)."""

import os
import shutil
import tempfile
import unittest
from unittest import mock

import helpers
from aikvm import capture
from aikvm.capture import avfoundation
from aikvm.capture.base import CaptureSource, png_size
from aikvm.capture.fake import FakeCapture

FAKE_LIST = [(0, "FaceTime HD Camera"), (1, "Capture screen 0"), (2, "USB3.0 Capture")]


class CaptureContract:
    expected_size = None

    def make_source(self):
        raise NotImplementedError

    def setUp(self):
        self.src = self.make_source()

    def test_interface(self):
        self.assertIsInstance(self.src, CaptureSource)
        self.assertTrue(self.src.type_name)

    def test_status_ok_without_capturing(self):
        st = self.src.status()
        self.assertTrue(st["ok"], st)
        self.assertIn("device", st)

    def test_grab_returns_png_and_its_size(self):
        png, w, h = self.src.grab()
        self.assertEqual(png_size(png), (w, h))
        self.assertEqual((w, h), self.expected_size)

    def test_list_sources(self):
        sources = self.src.list_sources()
        self.assertTrue(sources)
        for s in sources:
            self.assertTrue({"id", "name", "usable", "note"} <= set(s))
        self.assertTrue(any(s["usable"] for s in sources))

    def test_doctor_checks_shape(self):
        for c in self.src.doctor_checks():
            self.assertEqual(len(c), 4)


class FakeCaptureContract(CaptureContract, unittest.TestCase):
    expected_size = (321, 123)

    def make_source(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "frame.png")
        with open(path, "wb") as f:
            f.write(helpers.make_png(321, 123))
        return FakeCapture(path)

    def test_missing_file(self):
        bad = FakeCapture("/nonexistent/frame.png")
        self.assertFalse(bad.status()["ok"])
        with self.assertRaises(capture.CaptureError):
            bad.grab()


class LavfiCapture(avfoundation.FfmpegAvfoundationCapture):
    """The production pipeline with a test pattern as input."""

    def input_args(self, index, rate):
        return ["-f", "lavfi", "-i", f"testsrc=size=1920x1080:rate={rate}"]


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class FfmpegCaptureContract(CaptureContract, unittest.TestCase):
    expected_size = (1280, 720)  # 1920x1080 scaled to fit 1280x800

    def setUp(self):
        p = mock.patch.object(avfoundation, "list_devices", return_value=FAKE_LIST)
        p.start()
        self.addCleanup(p.stop)
        super().setUp()

    def make_source(self):
        return LavfiCapture()

    def test_never_uses_the_mac_camera(self):
        self.assertEqual(self.src.status()["device"], "USB3.0 Capture")
        notes = {s["name"]: s["usable"] for s in self.src.list_sources()}
        self.assertEqual(
            notes, {"FaceTime HD Camera": False, "Capture screen 0": False, "USB3.0 Capture": True}
        )


class RegistryTests(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("AIKVM_CAPTURE_FAKE", None)

    def test_default_is_avfoundation(self):
        self.assertIsInstance(capture.from_config({}), avfoundation.FfmpegAvfoundationCapture)

    def test_config_settings(self):
        src = capture.from_config(
            {
                "capture": {
                    "type": "avfoundation",
                    "device": "Cam Link",
                    "max_width": 1024,
                    "max_height": 768,
                }
            }
        )
        self.assertEqual((src.spec, src.max_width, src.max_height), ("Cam Link", 1024, 768))

    def test_fake_type_and_env_override(self):
        self.assertIsInstance(
            capture.from_config({"capture": {"type": "fake", "path": "x"}}), FakeCapture
        )
        os.environ["AIKVM_CAPTURE_FAKE"] = "/tmp/x.png"
        self.assertIsInstance(capture.from_config({}), FakeCapture)

    def test_unknown_type(self):
        with self.assertRaisesRegex(capture.CaptureError, "unknown capture type"):
            capture.from_config({"capture": {"type": "v4l2"}})


if __name__ == "__main__":
    unittest.main()
