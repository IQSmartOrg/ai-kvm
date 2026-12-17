"""USB HID usage tables: keyboard keys, modifiers, media keys, US-layout text.

Everything here is pure data plus a combo parser, so it can be tested on any
machine without the HID gadget.
"""

# Modifier bits in byte 0 of the keyboard report.
MODIFIERS = {
    "lctrl": 0x01,
    "lshift": 0x02,
    "lalt": 0x04,
    "lmeta": 0x08,
    "rctrl": 0x10,
    "rshift": 0x20,
    "ralt": 0x40,
    "rmeta": 0x80,
}
MODIFIER_ALIASES = {
    "ctrl": "lctrl",
    "control": "lctrl",
    "leftctrl": "lctrl",
    "rightctrl": "rctrl",
    "shift": "lshift",
    "leftshift": "lshift",
    "rightshift": "rshift",
    "alt": "lalt",
    "option": "lalt",
    "opt": "lalt",
    "leftalt": "lalt",
    "rightalt": "ralt",
    "altgr": "ralt",
    "roption": "ralt",
    "meta": "lmeta",
    "cmd": "lmeta",
    "command": "lmeta",
    "win": "lmeta",
    "windows": "lmeta",
    "super": "lmeta",
    "gui": "lmeta",
    "rcmd": "rmeta",
    "rwin": "rmeta",
}

# Keyboard/Keypad page (0x07) usage IDs.
KEYS = {}
for _i, _c in enumerate("abcdefghijklmnopqrstuvwxyz"):
    KEYS[_c] = 0x04 + _i
for _i, _c in enumerate("1234567890"):
    KEYS[_c] = 0x1E + _i
for _i in range(12):
    KEYS[f"f{_i + 1}"] = 0x3A + _i  # F1-F12
for _i in range(12):
    KEYS[f"f{_i + 13}"] = 0x68 + _i  # F13-F24
for _i in range(9):
    KEYS[f"kp_{_i + 1}"] = 0x59 + _i  # keypad 1-9
KEYS.update(
    {
        "enter": 0x28,
        "return": 0x28,
        "esc": 0x29,
        "escape": 0x29,
        "backspace": 0x2A,
        "tab": 0x2B,
        "space": 0x2C,
        "minus": 0x2D,
        "equal": 0x2E,
        "leftbracket": 0x2F,
        "rightbracket": 0x30,
        "backslash": 0x31,
        "nonus_hash": 0x32,
        "semicolon": 0x33,
        "apostrophe": 0x34,
        "quote": 0x34,
        "grave": 0x35,
        "backtick": 0x35,
        "comma": 0x36,
        "period": 0x37,
        "dot": 0x37,
        "slash": 0x38,
        "capslock": 0x39,
        "printscreen": 0x46,
        "prtsc": 0x46,
        "scrolllock": 0x47,
        "pause": 0x48,
        "insert": 0x49,
        "ins": 0x49,
        "home": 0x4A,
        "pageup": 0x4B,
        "pgup": 0x4B,
        "delete": 0x4C,
        "del": 0x4C,
        "forwarddelete": 0x4C,
        "end": 0x4D,
        "pagedown": 0x4E,
        "pgdn": 0x4E,
        "right": 0x4F,
        "left": 0x50,
        "down": 0x51,
        "up": 0x52,
        "arrowright": 0x4F,
        "arrowleft": 0x50,
        "arrowdown": 0x51,
        "arrowup": 0x52,
        "numlock": 0x53,
        "kp_divide": 0x54,
        "kp_multiply": 0x55,
        "kp_minus": 0x56,
        "kp_plus": 0x57,
        "kp_enter": 0x58,
        "kp_0": 0x62,
        "kp_period": 0x63,
        "kp_equal": 0x67,
        "nonus_backslash": 0x64,
        "menu": 0x65,
        "application": 0x65,
        "contextmenu": 0x65,
        "power": 0x66,
    }
)
# Modifiers can also be sent as ordinary keys (usage 0xE0-0xE7).
for _bit, _name in enumerate(
    ["lctrl", "lshift", "lalt", "lmeta", "rctrl", "rshift", "ralt", "rmeta"]
):
    KEYS[f"key_{_name}"] = 0xE0 + _bit

# Consumer page (0x0C) usages: media and system buttons.
CONSUMER = {
    "volumeup": 0x00E9,
    "volup": 0x00E9,
    "volumedown": 0x00EA,
    "voldown": 0x00EA,
    "mute": 0x00E2,
    "playpause": 0x00CD,
    "play": 0x00B0,
    "pausemedia": 0x00B1,
    "stop": 0x00B7,
    "nexttrack": 0x00B5,
    "next": 0x00B5,
    "prevtrack": 0x00B6,
    "previous": 0x00B6,
    "fastforward": 0x00B3,
    "rewind": 0x00B4,
    "eject": 0x00B8,
    "brightnessup": 0x006F,
    "brightnessdown": 0x0070,
    "browserhome": 0x0223,
    "browserback": 0x0224,
    "browserforward": 0x0225,
    "browserrefresh": 0x0227,
    "browsersearch": 0x0221,
    "calculator": 0x0192,
    "mail": 0x018A,
    "mycomputer": 0x0194,
}

# US layout: character -> (usage ID, needs shift).
SHIFT = True
CHARS = {" ": (0x2C, False), "\n": (0x28, False), "\t": (0x2B, False)}
for _c in "abcdefghijklmnopqrstuvwxyz":
    CHARS[_c] = (KEYS[_c], False)
    CHARS[_c.upper()] = (KEYS[_c], SHIFT)
for _c in "1234567890":
    CHARS[_c] = (KEYS[_c], False)
for _plain, _shifted, _name in [
    ("1", "!", "1"),
    ("2", "@", "2"),
    ("3", "#", "3"),
    ("4", "$", "4"),
    ("5", "%", "5"),
    ("6", "^", "6"),
    ("7", "&", "7"),
    ("8", "*", "8"),
    ("9", "(", "9"),
    ("0", ")", "0"),
    ("-", "_", "minus"),
    ("=", "+", "equal"),
    ("[", "{", "leftbracket"),
    ("]", "}", "rightbracket"),
    ("\\", "|", "backslash"),
    (";", ":", "semicolon"),
    ("'", '"', "apostrophe"),
    ("`", "~", "grave"),
    (",", "<", "comma"),
    (".", ">", "period"),
    ("/", "?", "slash"),
]:
    CHARS[_plain] = (KEYS[_name], False)
    CHARS[_shifted] = (KEYS[_name], SHIFT)
# Names for shifted symbols, so combos like "ctrl+plus" read naturally.
SHIFTED_NAMES = {
    "plus": "+",
    "underscore": "_",
    "colon": ":",
    "question": "?",
    "exclamation": "!",
    "at": "@",
    "hash": "#",
    "dollar": "$",
    "percent": "%",
    "caret": "^",
    "ampersand": "&",
    "asterisk": "*",
    "lessthan": "<",
    "greaterthan": ">",
    "tilde": "~",
    "pipe": "|",
    "doublequote": '"',
}

MAX_KEYS = 6  # boot-keyboard report holds 6 simultaneous non-modifier keys


class Combo:
    """A parsed key combination: modifier bits, key usages, or a media key."""

    def __init__(self, modifiers=0, keys=(), consumer=None):
        self.modifiers = modifiers
        self.keys = tuple(keys)
        self.consumer = consumer

    def __repr__(self):
        return f"Combo(mods=0x{self.modifiers:02x}, keys={self.keys}, consumer={self.consumer})"


def _split(combo):
    combo = combo.strip()
    if combo == "+":
        return ["+"]
    if combo.endswith("++"):
        return [p for p in combo[:-2].split("+")] + ["+"]
    return combo.split("+")


def parse_combo(combo):
    """Parse "ctrl+shift+t", "cmd+space", "f5", "volumeup", "ctrl+?" ...

    Raises ValueError with a readable message for anything unknown.
    """
    if not isinstance(combo, str) or not combo.strip():
        raise ValueError("key combo must be a non-empty string")
    mods, keys, consumer = 0, [], None
    for raw in _split(combo):
        token = raw.strip()
        if not token:
            raise ValueError(f"empty key name in {combo!r}")
        name = token.lower()
        name = MODIFIER_ALIASES.get(name, name)
        if name in MODIFIERS:
            mods |= MODIFIERS[name]
        elif name in KEYS:
            keys.append(KEYS[name])
        elif name in CONSUMER:
            consumer = CONSUMER[name]
        elif len(token) == 1 and token in CHARS:
            usage, shift = CHARS[token]
            keys.append(usage)
            if shift:
                mods |= MODIFIERS["lshift"]
        elif name in SHIFTED_NAMES:
            usage, _ = CHARS[SHIFTED_NAMES[name]]
            keys.append(usage)
            mods |= MODIFIERS["lshift"]
        else:
            raise ValueError(f"unknown key {token!r} in {combo!r}")
    if consumer is not None and (mods or keys):
        raise ValueError(f"media key cannot be combined with other keys: {combo!r}")
    keys = list(dict.fromkeys(keys))  # drop duplicates, keep order
    if len(keys) > MAX_KEYS:
        raise ValueError(f"at most {MAX_KEYS} non-modifier keys at once: {combo!r}")
    return Combo(mods, keys, consumer)


def text_to_strokes(text):
    """Map text to [(usage, shift)] for a US layout. Raises on unsupported chars."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    bad = sorted({c for c in text if c not in CHARS})
    if bad:
        raise ValueError(
            "cannot type these characters with a US keyboard layout: "
            + ", ".join(repr(c) for c in bad)
        )
    return [CHARS[c] for c in text]


def all_key_names():
    return {
        "modifiers": sorted(set(MODIFIERS) | set(MODIFIER_ALIASES)),
        "keys": sorted(KEYS),
        "media": sorted(CONSUMER),
        "shifted_symbols": sorted(SHIFTED_NAMES),
    }
