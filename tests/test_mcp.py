"""MCP server tests: layouts, detection, capture selection, tools, and the MCP protocol.

The input device is the real pi-hid-bridge server on localhost with fake HID
device files (through HttpBridgeDevice), and the capture card is a generated
PNG, so the HID reports the target would receive are checked exactly.

"""

import asyncio
import os
import sys
import tempfile
import time
import unittest

import helpers
from helpers import kb, mabs, make_png
from aikvm import layouts
from aikvm import server as mcp_server
from aikvm.capture import CaptureError, png_size
from aikvm.capture import avfoundation as capture
from aikvm.capture.fake import FakeCapture
from aikvm.devices.base import Capabilities
from aikvm.devices.fake import FakeDevice
from aikvm.devices.http_bridge import HttpBridgeDevice
from aikvm.keys import parse_combo

PASSWORD = "mcp-test-password-123"
USAGE = {"a": 0x04, "2": 0x1F, "apostrophe": 0x34, "nonus_hash": 0x32, "4": 0x21}
SHIFT, RALT = 0x02, 0x40


# ---------------------------------------------------------------- layouts


class LayoutTests(unittest.TestCase):
    def test_every_combo_is_a_valid_pi_key(self):
        for lid, info in layouts.LAYOUTS.items():
            for combo in info["positions"]:
                with self.subTest(layout=lid, combo=combo):
                    parse_combo(combo)  # raises if the Pi would reject it

    def test_round_trip(self):
        for lid in layouts.LAYOUTS:
            positions = layouts.LAYOUTS[lid]["positions"]
            for char, combo in layouts.char_map(lid).items():
                with self.subTest(layout=lid, char=char):
                    self.assertEqual(positions[combo], char)

    def test_all_printable_ascii_on_every_layout(self):
        ascii_ = "".join(chr(c) for c in range(32, 127))
        for lid in layouts.LAYOUTS:
            with self.subTest(layout=lid):
                self.assertEqual(len(layouts.text_to_keys(ascii_, lid)), len(ascii_))

    def test_us(self):
        self.assertEqual(
            layouts.text_to_keys('aA@"', "us"), ["a", "shift+a", "shift+2", "shift+apostrophe"]
        )

    def test_en_gb_differences(self):
        self.assertEqual(
            layouts.text_to_keys('@"£#~\\|€', "en-GB"),
            [
                "shift+apostrophe",
                "shift+2",
                "shift+3",
                "nonus_hash",
                "shift+nonus_hash",
                "nonus_backslash",
                "shift+nonus_backslash",
                "ralt+4",
            ],
        )

    def test_en_in_rupee(self):
        self.assertEqual(layouts.text_to_keys("₹100", "en-IN"), ["ralt+4", "1", "0", "0"])
        with self.assertRaises(layouts.UnsupportedCharacters):
            layouts.text_to_keys("₹", "us")

    def test_unsupported_chars_listed(self):
        with self.assertRaisesRegex(layouts.UnsupportedCharacters, "é"):
            layouts.text_to_keys("café", "us")

    def test_unknown_layout(self):
        with self.assertRaises(ValueError):
            layouts.text_to_keys("a", "xx")


class ProbeTests(unittest.TestCase):
    def observed(self, positions):
        return " ".join(layouts.probe_expected(positions))

    def test_each_layout_identifies_itself(self):
        all_layouts = {
            **{k: v["positions"] for k, v in layouts.LAYOUTS.items()},
            **{k: v["positions"] for k, v in layouts.DETECT_ONLY.items()},
        }
        for lid, positions in all_layouts.items():
            with self.subTest(layout=lid):
                best = layouts.match_probe(self.observed(positions))[0]
                self.assertEqual(best["layout"], lid)
                self.assertEqual(best["matched"], best["of"])

    def test_trailing_space_stripped_still_matches_us(self):
        # US types nothing for ralt+4, so the line ends in a space the AI may drop.
        line = self.observed(layouts.US).rstrip()
        self.assertEqual(layouts.match_probe(line)[0]["layout"], "us")

    def test_us_and_en_in_differ_only_by_rupee(self):
        us = layouts.match_probe(self.observed(layouts.US))
        self.assertEqual([r["layout"] for r in us[:2]], ["us", "en-IN"])
        self.assertEqual(us[1]["matched"], us[1]["of"] - 1)

    def test_one_misread_char_is_not_exact(self):
        exp = layouts.probe_expected(layouts.EN_GB_WINDOWS)
        exp[0] = "'"  # misread " as '
        verdict = mcp_server.Kvm.check_probe(" ".join(exp))
        self.assertIn("no exact match", verdict["verdict"])
        self.assertEqual(verdict["ranking"][0]["layout"], "en-GB")

    def test_unsupported_layout_verdict(self):
        verdict = mcp_server.Kvm.check_probe(self.observed(layouts.DETECT_ONLY["de"]["positions"]))
        self.assertIn("German", verdict["verdict"])
        self.assertIn("can't be typed yet", verdict["verdict"])

    def test_probe_sequence(self):
        seq = layouts.probe_key_sequence()
        self.assertEqual(seq[0::2], layouts.PROBE_KEYS)
        self.assertTrue(all(k == "space" for k in seq[1::2]))


# ---------------------------------------------------------------- capture

REAL_LIST = """\
[AVFoundation indev @ 0xbdb01c140] AVFoundation video devices:
[AVFoundation indev @ 0xbdb01c140] [0] FaceTime HD Camera
[AVFoundation indev @ 0xbdb01c140] [1] Capture screen 0
[AVFoundation indev @ 0xbdb01c140] AVFoundation audio devices:
[AVFoundation indev @ 0xbdb01c140] [0] MacBook Air Microphone
"""
WITH_CARD = REAL_LIST.replace(
    "[1] Capture screen 0", "[1] Capture screen 0\n[AVFoundation indev @ 0x1] [2] USB3.0 Capture"
)


class CaptureTests(unittest.TestCase):
    def test_parse_only_video_devices(self):
        self.assertEqual(
            capture.parse_device_list(REAL_LIST),
            [(0, "FaceTime HD Camera"), (1, "Capture screen 0")],
        )

    def test_never_picks_mac_camera_or_screen(self):
        with self.assertRaisesRegex(CaptureError, "no capture card found"):
            capture.choose_device(capture.parse_device_list(REAL_LIST))

    def test_auto_picks_the_card(self):
        self.assertEqual(
            capture.choose_device(capture.parse_device_list(WITH_CARD)), (2, "USB3.0 Capture")
        )

    def test_by_name_and_index(self):
        devices = capture.parse_device_list(WITH_CARD)
        self.assertEqual(capture.choose_device(devices, "usb3")[0], 2)
        self.assertEqual(capture.choose_device(devices, "2")[0], 2)

    def test_explicit_mac_camera_refused(self):
        devices = capture.parse_device_list(WITH_CARD)
        for spec in ("0", "facetime", "Capture screen"):
            with self.subTest(spec=spec), self.assertRaises(CaptureError):
                capture.choose_device(devices, spec)

    def test_two_cards_need_choice(self):
        devices = [(2, "USB Video"), (3, "Cam Link 4K")]
        with self.assertRaisesRegex(CaptureError, "AIKVM_CAPTURE_DEVICE"):
            capture.choose_device(devices)

    def grab_with(self, cap, devices):
        """cap.grab() with `devices` listed; returns the video device index ffmpeg opened."""
        from unittest import mock

        opened = []

        def fake_run(cmd, **kwargs):
            opened.append(cmd[cmd.index("-i") + 1])
            return mock.Mock(returncode=0, stdout=make_png(10, 10), stderr=b"")

        with (
            mock.patch.object(capture, "list_devices", return_value=devices),
            mock.patch.object(capture, "_ffmpeg", return_value="ffmpeg"),
            mock.patch.object(capture.subprocess, "run", side_effect=fake_run),
        ):
            cap.grab()
        return opened[-1]

    def test_grab_keeps_device_while_it_is_still_listed(self):
        cap = capture.FfmpegAvfoundationCapture()
        devices = [(0, "FaceTime HD Camera"), (1, "USB Video")]
        self.assertEqual(self.grab_with(cap, devices), "1:none")
        self.assertEqual(self.grab_with(cap, devices), "1:none")
        self.assertEqual(cap.device, (1, "USB Video"))

    def test_grab_follows_card_after_renumbering(self):
        cap = capture.FfmpegAvfoundationCapture()
        self.grab_with(cap, [(0, "Capture screen 0"), (1, "USB Video")])
        # the card reconnects: macOS gives index 1 to the Mac's camera
        renumbered = [(0, "Capture screen 0"), (1, "FaceTime HD Camera"), (2, "USB Video")]
        self.assertEqual(self.grab_with(cap, renumbered), "2:none")
        self.assertEqual(cap.device, (2, "USB Video"))

    def test_grab_never_opens_mac_camera_when_card_is_gone(self):
        cap = capture.FfmpegAvfoundationCapture()
        self.grab_with(cap, [(0, "Capture screen 0"), (1, "USB Video")])
        with self.assertRaisesRegex(CaptureError, "no capture card found"):
            self.grab_with(cap, [(0, "Capture screen 0"), (1, "FaceTime HD Camera")])

    def test_png_size(self):
        self.assertEqual(png_size(make_png(321, 123)), (321, 123))
        with self.assertRaises(CaptureError):
            png_size(b"not a png")

    def run_pipeline(self, src_size, max_size=(1280, 800)):
        """The real ffmpeg command, fed by ffmpeg's test pattern instead of a capture card."""
        import subprocess

        cap = capture.FfmpegAvfoundationCapture(max_width=max_size[0], max_height=max_size[1])
        cmd = cap.ffmpeg_command(["-f", "lavfi", "-i", f"testsrc=size={src_size}:rate=30"])
        out = subprocess.run(cmd, capture_output=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr.decode())
        return png_size(out.stdout)

    @unittest.skipUnless(__import__("shutil").which("ffmpeg"), "ffmpeg not installed")
    def test_pipeline_scales_1080p_to_fit(self):
        self.assertEqual(self.run_pipeline("1920x1080"), (1280, 720))

    @unittest.skipUnless(__import__("shutil").which("ffmpeg"), "ffmpeg not installed")
    def test_pipeline_scales_4k_and_keeps_aspect(self):
        self.assertEqual(self.run_pipeline("3840x2160"), (1280, 720))
        self.assertEqual(self.run_pipeline("2560x1600"), (1280, 800))

    @unittest.skipUnless(__import__("shutil").which("ffmpeg"), "ffmpeg not installed")
    def test_pipeline_never_upscales(self):
        self.assertEqual(self.run_pipeline("1024x768"), (1024, 768))

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_real_device_list_parses(self):
        devices = capture.list_devices()
        self.assertTrue(devices)  # at least the Mac's own camera/screen


# ---------------------------------------------------------------- tools against a fake Pi


class KvmTestCase(unittest.TestCase):
    W, H = 200, 100

    def setUp(self):
        self.pi = helpers.LocalPi(PASSWORD)
        self.dev = self.pi.dev
        self.tmp = tempfile.mkdtemp()
        self.png = os.path.join(self.tmp, "frame.png")
        with open(self.png, "wb") as f:
            f.write(make_png(self.W, self.H))
        os.environ["AIKVM_PROFILE_FILE"] = os.path.join(self.tmp, "profiles.json")
        self.kvm = mcp_server.Kvm(HttpBridgeDevice(self.pi.url, PASSWORD), FakeCapture(self.png))

    def tearDown(self):
        self.pi.close()
        os.environ.pop("AIKVM_PROFILE_FILE", None)

    def keyboard(self):
        return [kb(r) for r in self.dev.reports("keyboard")]

    def pressed(self):
        """Key-down reports only: (modifiers, keys) of each report that has keys."""
        return [r for r in self.keyboard() if r[1]]


class StatusAndScreenTests(KvmTestCase):
    def test_status(self):
        st = self.kvm.status()
        self.assertTrue(st["device"]["ok"])
        self.assertEqual(st["device"]["type"], "http-bridge")
        self.assertTrue(all(st["device"]["details"]["devices"].values()))
        self.assertTrue(st["device"]["capabilities"]["absolute_pointer"])
        self.assertTrue(st["capture"]["ok"])
        self.assertEqual(st["keyboard_profile"]["status"], "not_configured")

    def test_status_without_password(self):
        os.environ.pop("AIKVM_PI_PASSWORD", None)
        kvm = mcp_server.Kvm(HttpBridgeDevice(self.pi.url, None), self.kvm.capture)
        st = kvm.status()
        self.assertFalse(st["device"]["ok"])
        self.assertIn("aikvm setup password", st["device"]["error"])

    def test_status_wrong_password(self):
        kvm = mcp_server.Kvm(HttpBridgeDevice(self.pi.url, "wrong-password-0000"), self.kvm.capture)
        st = kvm.status()
        self.assertFalse(st["device"]["ok"])
        self.assertIn("rejected the password", st["device"]["error"])

    def test_screen_sets_frame_and_mentions_setup(self):
        png, note = self.kvm.screen()
        self.assertEqual(png_size(png), (self.W, self.H))
        self.assertEqual(self.kvm.frame, (self.W, self.H))
        self.assertIn("200x100", note)
        self.assertIn("Keyboard profile not set up", note)


class MouseToolTests(KvmTestCase):
    def test_coordinates_need_a_screenshot(self):
        with self.assertRaisesRegex(RuntimeError, "get_screen"):
            self.kvm.click(10, 10)

    def test_click_maps_screenshot_to_screen(self):
        self.kvm.screen()
        self.kvm.click(self.W - 1, self.H - 1)
        self.assertEqual(mabs(self.dev.reports("mouse_abs")[0])[1:3], (32767, 32767))

    def test_click_outside_rejected(self):
        self.kvm.screen()
        with self.assertRaisesRegex(ValueError, "outside"):
            self.kvm.click(self.W, 5)
        with self.assertRaisesRegex(ValueError, "outside"):
            self.kvm.click(self.W - 0.5, 5)

    def test_click_in_place_needs_no_screenshot(self):
        self.kvm.click()
        self.assertEqual(len(self.dev.reports("mouse_rel")), 2)

    def test_move_drag_scroll_button(self):
        self.kvm.screen()
        self.kvm.move(100, 50)
        self.kvm.drag(0, 0, 199, 99)
        self.kvm.scroll(-3, x=10, y=10)
        self.kvm.mouse_button("down", "right", 5, 5)
        self.kvm.mouse_button("up", "right")
        self.assertEqual(mabs(self.dev.reports("mouse_abs")[-1])[0], 0)
        with self.assertRaises(ValueError):
            self.kvm.mouse_button("sideways")


class KeyboardToolTests(KvmTestCase):
    def test_type_text_blocked_until_setup(self):
        with self.assertRaisesRegex(RuntimeError, "/ai-kvm:setup"):
            self.kvm.type_text("hello")
        self.assertEqual(self.dev.reports("keyboard"), [])

    def test_type_text_with_explicit_layout_during_setup(self):
        self.kvm.type_text("a@", layout="us")
        self.assertEqual(self.pressed(), [(0, [USAGE["a"]]), (SHIFT, [USAGE["2"]])])

    def test_layout_changes_key_positions(self):
        self.kvm.type_text("@", layout="en-GB")
        self.assertEqual(self.pressed(), [(SHIFT, [USAGE["apostrophe"]])])
        self.dev.clear()
        self.kvm.type_text("#", layout="en-GB")
        self.assertEqual(self.pressed(), [(0, [USAGE["nonus_hash"]])])
        self.dev.clear()
        self.kvm.type_text("₹", layout="en-IN")
        self.assertEqual(self.pressed(), [(RALT, [USAGE["4"]])])

    def test_profile_used_after_setup(self):
        self.kvm.set_profile("windows", "en-GB", True, "notepad-test", "ENG UK")
        self.kvm.type_text("@")
        self.assertEqual(self.pressed(), [(SHIFT, [USAGE["apostrophe"]])])

    def test_unsupported_character_sends_nothing(self):
        with self.assertRaises(layouts.UnsupportedCharacters):
            self.kvm.type_text("naïve", layout="us")
        self.assertEqual(self.dev.reports("keyboard"), [])

    def test_long_text_is_split_into_requests(self):
        text = "a" * (self.kvm.device.capabilities.max_batch * 2 + 7)
        self.kvm.type_text(text, layout="us")
        self.assertEqual(len(self.pressed()), len(text))

    def test_press_keys_and_sleep(self):
        self.kvm.press_keys(["ctrl+a", "sleep:1", "backspace"])
        self.assertEqual(self.pressed(), [(0x01, [USAGE["a"]]), (0, [0x2A])])
        self.dev.clear()
        self.kvm.press_keys(["down"], repeat=3)
        self.assertEqual(len(self.pressed()), 3)

    def test_bad_key_reports_error(self):
        with self.assertRaisesRegex(Exception, "banana"):
            self.kvm.press_keys(["ctrl+banana"])

    def test_hold_release_and_release_all(self):
        self.kvm.hold("shift")
        self.kvm.release("shift")
        self.kvm.hold("ctrl")
        self.kvm.release_all()
        self.assertEqual(self.keyboard()[-1], (0, []))


class ProfileToolTests(KvmTestCase):
    def test_not_configured(self):
        p = self.kvm.get_profile()
        self.assertEqual(p["status"], "not_configured")
        self.assertIn("en-IN", p["supported_layouts"])

    def test_set_and_persist_on_the_mac(self):
        self.kvm.set_profile("windows", "en-IN", True, "notepad-test", "ENG IN")
        again = mcp_server.Kvm(HttpBridgeDevice(self.pi.url, PASSWORD), self.kvm.capture)
        p = again.get_profile()
        self.assertEqual(
            (p["status"], p["os"], p["layout"], p["verified"]),
            ("configured", "windows", "en-IN", True),
        )
        self.assertTrue(os.path.exists(os.environ["AIKVM_PROFILE_FILE"]))

    def test_invalid_profiles(self):
        for args in [("beos", "us"), ("windows", "de"), ("mac", "en-GB")]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.kvm.set_profile(*args, True, "test")

    def test_probe_presses_probe_keys(self):
        self.kvm.run_probe()
        reports = self.pressed()
        self.assertEqual(len(reports), len(layouts.PROBE_KEYS) * 2 + 1)  # + spaces + enter
        self.assertEqual(reports[0], (SHIFT, [USAGE["2"]]))  # shift+2
        self.assertEqual(reports[-3], (RALT, [USAGE["4"]]))  # ralt+4 last
        self.assertEqual(reports[-1], (0, [0x28]))  # enter

    def test_test_text_is_typeable(self):
        for lid in layouts.LAYOUTS:
            text = self.kvm.test_text(lid)["text"]
            self.assertEqual(len(layouts.text_to_keys(text, lid)), len(text))


# ---------------------------------------------------------------- MCP protocol


class ProtocolTests(KvmTestCase):
    def test_tools_over_mcp(self):
        from mcp.shared.memory import create_connected_server_and_client_session

        app = mcp_server.build_server(self.kvm)

        async def go():
            async with create_connected_server_and_client_session(app._mcp_server) as client:
                tools = {t.name for t in (await client.list_tools()).tools}
                shot = await client.call_tool("get_screen", {})
                blocked = await client.call_tool("type_text", {"text": "hi"})
                click = await client.call_tool("click", {"x": 10, "y": 10})
                prof = await client.call_tool("get_keyboard_profile", {})
                return tools, shot, blocked, click, prof

        tools, shot, blocked, click, prof = asyncio.run(go())
        self.assertTrue(
            {
                "get_screen",
                "click",
                "type_text",
                "press_keys",
                "get_device_status",
                "get_keyboard_profile",
                "set_keyboard_profile",
                "run_layout_probe",
                "check_layout_probe",
                "get_layout_test_text",
                "release_all",
            }
            <= tools
        )
        kinds = [c.type for c in shot.content]
        self.assertIn("image", kinds)
        self.assertIn("text", kinds)
        self.assertTrue(blocked.isError)
        self.assertIn("/ai-kvm:setup", blocked.content[0].text)
        self.assertFalse(click.isError)
        self.assertIn("not_configured", str(prof.content[0].text))

    def test_annotations(self):
        from mcp.shared.memory import create_connected_server_and_client_session

        app = mcp_server.build_server(self.kvm)

        async def go():
            async with create_connected_server_and_client_session(app._mcp_server) as client:
                return {t.name: t.annotations for t in (await client.list_tools()).tools}

        ann = asyncio.run(go())
        for name in (
            "get_screen",
            "get_device_status",
            "get_keyboard_profile",
            "check_layout_probe",
            "get_layout_test_text",
            "list_keys",
        ):
            with self.subTest(name=name):
                self.assertTrue(ann[name].readOnlyHint)
        for name in ("click", "type_text", "press_keys", "drag", "run_layout_probe"):
            with self.subTest(name=name):
                self.assertFalse(ann[name].readOnlyHint)
                self.assertTrue(ann[name].destructiveHint)
        self.assertFalse(ann["release_all"].destructiveHint)
        self.assertTrue(all(a is not None for a in ann.values()))

    def test_instructions_treat_screen_text_as_untrusted(self):
        self.assertIn("untrusted", mcp_server.INSTRUCTIONS)
        self.assertLess(len(mcp_server.INSTRUCTIONS), 4096)


# ---------------------------------------------------------------- interfaces only


class SlowDevice(FakeDevice):
    def run(self, actions):
        time.sleep(1.0)
        return super().run(actions)


class InterfaceTests(unittest.TestCase):
    """The server works with any InputDevice / CaptureSource."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["AIKVM_PROFILE_FILE"] = os.path.join(self.tmp, "profiles.json")
        png = os.path.join(self.tmp, "f.png")
        with open(png, "wb") as f:
            f.write(make_png(100, 50))
        self.cap = FakeCapture(png)

    def tearDown(self):
        os.environ.pop("AIKVM_PROFILE_FILE", None)

    def test_profile_keyed_by_device_instance(self):
        a = mcp_server.Kvm(FakeDevice("one"), self.cap)
        b = mcp_server.Kvm(FakeDevice("two"), self.cap)
        a.set_profile("windows", "en-GB", True, "test")
        self.assertEqual(a.get_profile()["target"], "fake:one")
        self.assertEqual(a.get_profile()["layout"], "en-GB")
        self.assertEqual(b.get_profile()["status"], "not_configured")

    def test_legacy_profile_keyed_by_url_still_found(self):
        from aikvm import profile

        profile.save("http://aikvm.local:8080", "windows", "en-IN", True, "old")
        kvm = mcp_server.Kvm(
            HttpBridgeDevice("http://aikvm.local:8080", "x" * 12, type_name="pi-http"), self.cap
        )
        self.assertEqual(kvm.get_profile()["layout"], "en-IN")

    def test_typing_goes_through_device_run(self):
        dev = FakeDevice()
        kvm = mcp_server.Kvm(dev, self.cap)
        kvm.type_text("₹1", layout="en-IN")
        kvm.press_keys(["ctrl+a", "sleep:5", "backspace"])
        self.assertEqual(dev.pressed(), ["ralt+4", "1", "ctrl+a", "backspace"])
        self.assertIn(("sleep", 5), dev.calls)

    def test_no_absolute_pointer_gives_clear_tool_error(self):
        from mcp.shared.memory import create_connected_server_and_client_session

        dev = FakeDevice(
            capabilities=Capabilities(absolute_pointer=False, host_connection_signal=False)
        )
        app = mcp_server.build_server(mcp_server.Kvm(dev, self.cap))

        async def go():
            async with create_connected_server_and_client_session(app._mcp_server) as client:
                await client.call_tool("get_screen", {})
                at = await client.call_tool("click", {"x": 10, "y": 10})
                here = await client.call_tool("click", {})
                st = await client.call_tool("get_device_status", {})
                return at, here, st

        at, here, st = asyncio.run(go())
        self.assertTrue(at.isError)
        self.assertIn("no absolute pointer", at.content[0].text)
        self.assertFalse(here.isError)
        self.assertIn("can't tell", st.content[0].text)
        self.assertEqual([c[0] for c in dev.calls], ["click"])

    def test_slow_tool_does_not_block_the_server(self):
        from mcp.shared.memory import create_connected_server_and_client_session
        import anyio

        app = mcp_server.build_server(mcp_server.Kvm(SlowDevice(), self.cap))

        async def go():
            async with create_connected_server_and_client_session(app._mcp_server) as client:
                async with anyio.create_task_group() as tg:
                    tg.start_soon(client.call_tool, "press_keys", {"keys": ["a"]})
                    await anyio.sleep(0.2)
                    t = time.monotonic()
                    with anyio.fail_after(0.6):
                        await client.call_tool("get_keyboard_profile", {})
                    return time.monotonic() - t

        self.assertLess(asyncio.run(go()), 0.6)


if __name__ == "__main__":
    unittest.main()
