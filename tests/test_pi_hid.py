import os
import unittest

import helpers
from helpers import FakeDevices, consumer, kb, mabs, mrel
import hid
from keymap import MODIFIERS as M


class DescriptorTests(unittest.TestCase):
    def test_report_lengths_match_descriptors(self):
        for name, (_, _, length, desc) in hid.FUNCTIONS.items():
            with self.subTest(name=name):
                self.assertEqual(helpers.input_report_bytes(desc), length)

    def test_collections_balanced(self):
        for name, (_, _, _, desc) in hid.FUNCTIONS.items():
            with self.subTest(name=name):
                self.assertTrue(helpers.collections_balanced(desc))

    def test_keyboard_is_boot_protocol(self):
        subclass, protocol, _, _ = hid.FUNCTIONS["keyboard"]
        self.assertEqual((subclass, protocol), (1, 1))


class ControllerTestCase(unittest.TestCase):
    def setUp(self):
        self.dev = FakeDevices()
        self.c = hid.Controller(self.dev.paths, key_delay=0)

    def tearDown(self):
        for w in (self.c.kb, self.c.abs, self.c.rel, self.c.consumer):
            w.close()
        self.dev.cleanup()


class KeyboardTests(ControllerTestCase):
    def test_press_single_key(self):
        self.c.press("a")
        self.assertEqual([kb(r) for r in self.dev.reports("keyboard")], [(0, [0x04]), (0, [])])

    def test_press_combo_sends_modifier_first(self):
        self.c.press("ctrl+c")
        ctrl = M["lctrl"]
        self.assertEqual(
            [kb(r) for r in self.dev.reports("keyboard")],
            [(ctrl, []), (ctrl, [0x06]), (ctrl, []), (0, [])],
        )

    def test_press_repeat(self):
        self.c.press("down", repeat=3)
        reports = [kb(r) for r in self.dev.reports("keyboard")]
        self.assertEqual(reports, [(0, [0x51]), (0, [])] * 3)

    def test_type_text(self):
        n = self.c.type_text("Hi!")
        self.assertEqual(n, 3)
        shift = M["lshift"]
        self.assertEqual(
            [kb(r) for r in self.dev.reports("keyboard")],
            [(shift, [0x0B]), (0, []), (0, [0x0C]), (0, []), (shift, [0x1E]), (0, []), (0, [])],
        )

    def test_type_repeated_letter_releases_between(self):
        self.c.type_text("ll")
        reports = [kb(r) for r in self.dev.reports("keyboard")]
        self.assertEqual(reports[:4], [(0, [0x0F]), (0, []), (0, [0x0F]), (0, [])])

    def test_type_rejects_unsupported_without_sending_anything(self):
        with self.assertRaises(ValueError):
            self.c.type_text("ok ✓")
        self.assertEqual(self.dev.reports("keyboard"), [])

    def test_hold_and_release(self):
        self.c.key_down("shift")
        self.c.key_down("a")
        self.c.key_up("a")
        self.c.key_up("shift")
        self.assertEqual(
            [kb(r) for r in self.dev.reports("keyboard")],
            [(M["lshift"], []), (M["lshift"], [0x04]), (M["lshift"], []), (0, [])],
        )

    def test_type_while_holding_modifier_keeps_it(self):
        self.c.key_down("ctrl")
        self.dev.clear()
        self.c.type_text("a")
        reports = [kb(r) for r in self.dev.reports("keyboard")]
        self.assertTrue(all(mods & M["lctrl"] for mods, _ in reports))
        self.assertEqual(reports[-1], (M["lctrl"], []))

    def test_cannot_hold_more_than_six(self):
        self.c.key_down("a+b+c+d+e+f")
        with self.assertRaises(ValueError):
            self.c.key_down("g")

    def test_media_key(self):
        self.c.press("volumeup")
        self.assertEqual([consumer(r) for r in self.dev.reports("consumer")], [0xE9, 0])
        self.assertEqual(self.dev.reports("keyboard"), [])


class MouseTests(ControllerTestCase):
    def test_coordinate_scaling(self):
        self.assertEqual(self.c.to_abs(0, 0, 1920, 1080), (0, 0))
        self.assertEqual(self.c.to_abs(1919, 1079, 1920, 1080), (32767, 32767))
        self.assertEqual(self.c.to_abs(959.5, 539.5, 1920, 1080), (16384, 16384))

    def test_scaling_with_reference_frame(self):
        # A 1280x720 screenshot of a 1920x1080 screen: same relative position.
        self.assertEqual(self.c.to_abs(1279, 719, 1280, 720), (32767, 32767))
        self.assertEqual(self.c.to_abs(0, 0, 1280, 720), (0, 0))

    def test_frame_is_required(self):
        with self.assertRaisesRegex(ValueError, "width"):
            self.c.to_abs(1, 1, None, None)
        with self.assertRaisesRegex(ValueError, "width"):
            self.c.move(1, 1, None, None)

    def test_out_of_bounds_rejected(self):
        for x, y in [(-1, 0), (0, -1), (1920, 0), (0, 1080)]:
            with self.subTest(x=x, y=y), self.assertRaises(ValueError):
                self.c.to_abs(x, y, 1920, 1080)

    def test_move(self):
        self.c.move(1919, 0, 1920, 1080)
        self.assertEqual([mabs(r) for r in self.dev.reports("mouse_abs")], [(0, 32767, 0, 0, 0)])

    def test_click_at_point(self):
        self.c.click("left", x=1919, y=1079, width=1920, height=1080)
        self.assertEqual(
            [mabs(r) for r in self.dev.reports("mouse_abs")],
            [(0, 32767, 32767, 0, 0), (1, 32767, 32767, 0, 0), (0, 32767, 32767, 0, 0)],
        )
        self.assertEqual(self.dev.reports("mouse_rel"), [])

    def test_click_in_place_uses_relative_mouse(self):
        self.c.click("right")
        self.assertEqual(
            [mrel(r) for r in self.dev.reports("mouse_rel")], [(2, 0, 0, 0, 0), (0, 0, 0, 0, 0)]
        )
        self.assertEqual(self.dev.reports("mouse_abs"), [])

    def test_double_and_triple_click(self):
        self.c.click("left", count=2, x=10, y=10, width=1920, height=1080, interval_ms=0)
        buttons = [mabs(r)[0] for r in self.dev.reports("mouse_abs")]
        self.assertEqual(buttons, [0, 1, 0, 1, 0])
        self.dev.clear()
        self.c.click("left", count=3, interval_ms=0)
        self.assertEqual([mrel(r)[0] for r in self.dev.reports("mouse_rel")], [1, 0, 1, 0, 1, 0])

    def test_all_buttons(self):
        for name, bit in hid.BUTTONS.items():
            with self.subTest(button=name):
                self.dev.clear()
                self.c.click(name)
                self.assertEqual(mrel(self.dev.reports("mouse_rel")[0])[0], bit)

    def test_unknown_button(self):
        with self.assertRaisesRegex(ValueError, "unknown button"):
            self.c.click("thumb")

    def test_bad_click_count(self):
        with self.assertRaises(ValueError):
            self.c.click(count=4)

    def test_down_up_at_point(self):
        self.c.button_down("left", 0, 0, 1920, 1080)
        self.c.button_up("left")
        self.assertEqual([mabs(r)[0] for r in self.dev.reports("mouse_abs")], [1, 0])

    def test_up_releases_whichever_device_holds_it(self):
        self.c.button_down("left")  # relative
        self.c.button_down("left", 5, 5, 1920, 1080)  # absolute
        self.dev.clear()
        self.c.button_up("left")
        self.assertEqual([mabs(r)[0] for r in self.dev.reports("mouse_abs")], [0])
        self.assertEqual([mrel(r)[0] for r in self.dev.reports("mouse_rel")], [0])

    def test_relative_move_is_chunked(self):
        self.c.move_relative(300, -10)
        reports = [mrel(r) for r in self.dev.reports("mouse_rel")]
        self.assertEqual([(dx, dy) for _, dx, dy, _, _ in reports], [(127, -10), (127, 0), (46, 0)])

    def test_scroll(self):
        self.c.scroll(dy=-3, dx=2)
        self.assertEqual([mrel(r) for r in self.dev.reports("mouse_rel")], [(0, 0, 0, -3, 2)])

    def test_scroll_at_point_moves_first(self):
        self.c.scroll(dy=5, x=100, y=100, width=1920, height=1080)
        self.assertEqual(len(self.dev.reports("mouse_abs")), 1)
        self.assertEqual(mrel(self.dev.reports("mouse_rel")[0])[3], 5)

    def test_drag(self):
        self.c.drag(0, 0, 1919, 1079, steps=4, duration_ms=0, width=1920, height=1080)
        reports = [mabs(r) for r in self.dev.reports("mouse_abs")]
        self.assertEqual(reports[0], (0, 0, 0, 0, 0))  # move to start
        self.assertEqual(reports[1], (1, 0, 0, 0, 0))  # press
        self.assertEqual(reports[-2], (1, 32767, 32767, 0, 0))  # arrive held
        self.assertEqual(reports[-1], (0, 32767, 32767, 0, 0))  # release
        self.assertEqual(len(reports), 2 + 4 + 1)
        xs = [r[1] for r in reports[2:-1]]
        self.assertEqual(xs, sorted(xs))


class SafetyTests(ControllerTestCase):
    def test_release_all(self):
        self.c.key_down("ctrl+shift+a")
        self.c.button_down("left", 1, 1, 1920, 1080)
        self.c.button_down("right")
        self.dev.clear()
        self.assertEqual(self.c.release_all(), [])
        self.assertEqual(kb(self.dev.reports("keyboard")[-1]), (0, []))
        self.assertEqual(mabs(self.dev.reports("mouse_abs")[-1])[0], 0)
        self.assertEqual(mrel(self.dev.reports("mouse_rel")[-1])[0], 0)
        self.assertEqual(consumer(self.dev.reports("consumer")[-1]), 0)
        held = self.c.status()["held"]
        self.assertEqual((held["modifiers"], held["keys"]), (0, []))

    def test_missing_device_raises_unavailable(self):
        os.remove(self.dev.paths["keyboard"])
        self.c.kb.close()
        with self.assertRaises(hid.HidUnavailable):
            self.c.press("a")

    def test_release_all_reports_errors_but_continues(self):
        os.remove(self.dev.paths["keyboard"])
        self.c.kb.close()
        errors = self.c.release_all()
        self.assertEqual(len(errors), 1)
        self.assertEqual(len(self.dev.reports("mouse_rel")), 1)

    def test_load_devices_requires_all(self):
        import json
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"keyboard": "/dev/hidg0"}, f)
        try:
            with self.assertRaisesRegex(RuntimeError, "missing"):
                hid.load_devices(f.name)
        finally:
            os.remove(f.name)


if __name__ == "__main__":
    unittest.main()
