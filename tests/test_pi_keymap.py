import unittest

import helpers  # noqa: F401  (sets sys.path)
import keymap
from keymap import MODIFIERS as M, parse_combo


class ParseComboTests(unittest.TestCase):
    def test_single_letter(self):
        c = parse_combo("a")
        self.assertEqual((c.modifiers, c.keys, c.consumer), (0, (0x04,), None))

    def test_modifier_aliases(self):
        for name, bit in [
            ("ctrl", M["lctrl"]),
            ("control", M["lctrl"]),
            ("cmd", M["lmeta"]),
            ("command", M["lmeta"]),
            ("win", M["lmeta"]),
            ("super", M["lmeta"]),
            ("option", M["lalt"]),
            ("alt", M["lalt"]),
            ("altgr", M["ralt"]),
            ("shift", M["lshift"]),
        ]:
            with self.subTest(name=name):
                self.assertEqual(parse_combo(name).modifiers, bit)

    def test_combo(self):
        c = parse_combo("ctrl+alt+delete")
        self.assertEqual(c.modifiers, M["lctrl"] | M["lalt"])
        self.assertEqual(c.keys, (0x4C,))

    def test_case_and_spaces(self):
        c = parse_combo(" Cmd + Shift + T ")
        self.assertEqual(c.modifiers, M["lmeta"] | M["lshift"])
        self.assertEqual(c.keys, (0x17,))

    def test_function_keys(self):
        self.assertEqual(parse_combo("f1").keys, (0x3A,))
        self.assertEqual(parse_combo("f12").keys, (0x45,))
        self.assertEqual(parse_combo("f13").keys, (0x68,))
        self.assertEqual(parse_combo("f24").keys, (0x73,))

    def test_navigation_keys(self):
        for name, usage in [
            ("enter", 0x28),
            ("escape", 0x29),
            ("backspace", 0x2A),
            ("tab", 0x2B),
            ("space", 0x2C),
            ("up", 0x52),
            ("down", 0x51),
            ("left", 0x50),
            ("right", 0x4F),
            ("home", 0x4A),
            ("end", 0x4D),
            ("pageup", 0x4B),
            ("pagedown", 0x4E),
            ("insert", 0x49),
            ("capslock", 0x39),
            ("printscreen", 0x46),
            ("menu", 0x65),
            ("kp_enter", 0x58),
        ]:
            with self.subTest(name=name):
                self.assertEqual(parse_combo(name).keys, (usage,))

    def test_shifted_symbol_adds_shift(self):
        c = parse_combo("ctrl+?")
        self.assertEqual(c.modifiers, M["lctrl"] | M["lshift"])
        self.assertEqual(c.keys, (0x38,))

    def test_plus_key(self):
        c = parse_combo("ctrl++")
        self.assertEqual(c.modifiers, M["lctrl"] | M["lshift"])
        self.assertEqual(c.keys, (0x2E,))
        self.assertEqual(parse_combo("+").keys, (0x2E,))
        self.assertEqual(parse_combo("cmd+plus").keys, (0x2E,))

    def test_media_keys(self):
        self.assertEqual(parse_combo("volumeup").consumer, 0xE9)
        self.assertEqual(parse_combo("mute").consumer, 0xE2)
        self.assertEqual(parse_combo("playpause").consumer, 0xCD)

    def test_media_key_cannot_combine(self):
        with self.assertRaises(ValueError):
            parse_combo("ctrl+volumeup")

    def test_unknown_key(self):
        with self.assertRaisesRegex(ValueError, "unknown key"):
            parse_combo("ctrl+banana")

    def test_empty(self):
        for bad in ["", "   ", "ctrl+", None, 5]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_combo(bad)

    def test_too_many_keys(self):
        with self.assertRaisesRegex(ValueError, "at most 6"):
            parse_combo("a+b+c+d+e+f+g")

    def test_duplicates_collapse(self):
        self.assertEqual(parse_combo("a+a").keys, (0x04,))


class TextTests(unittest.TestCase):
    def test_every_printable_ascii_char_is_typeable(self):
        for code in range(32, 127):
            with self.subTest(char=chr(code)):
                self.assertEqual(len(keymap.text_to_strokes(chr(code))), 1)

    def test_shift_rules(self):
        self.assertEqual(
            keymap.text_to_strokes("aA!1"),
            [(0x04, False), (0x04, True), (0x1E, True), (0x1E, False)],
        )

    def test_newlines(self):
        self.assertEqual(
            keymap.text_to_strokes("a\r\nb\rc"),
            [(0x04, False), (0x28, False), (0x05, False), (0x28, False), (0x06, False)],
        )

    def test_unsupported_chars_rejected_up_front(self):
        with self.assertRaisesRegex(ValueError, "é"):
            keymap.text_to_strokes("café")

    def test_key_names_listing(self):
        names = keymap.all_key_names()
        self.assertIn("enter", names["keys"])
        self.assertIn("cmd", names["modifiers"])
        self.assertIn("volumeup", names["media"])


if __name__ == "__main__":
    unittest.main()
