"""Keyboard layouts, kept on the Mac (the Pi only presses keys it is told to).

A USB keyboard sends *physical key positions*, not characters. The target OS's
layout setting decides which character each position produces. So to type
text we need to know the target's layout, then send the positions that make
each character on it.

Positions use the Pi's key names, which are the US labels of each physical key
(e.g. "2", "apostrophe", "nonus_hash" = the key left of Enter on ISO boards,
"nonus_backslash" = the extra key right of left Shift on ISO boards).
Modifiers: "shift", "ralt" (AltGr on Windows, right Option on Mac).
"""

import string

# ---------------------------------------------------------------- layouts


def _us_positions():
    pos = {}
    for c in string.ascii_lowercase:
        pos[c] = c
        pos[f"shift+{c}"] = c.upper()
    for key, plain, shifted in [
        ("1", "1", "!"),
        ("2", "2", "@"),
        ("3", "3", "#"),
        ("4", "4", "$"),
        ("5", "5", "%"),
        ("6", "6", "^"),
        ("7", "7", "&"),
        ("8", "8", "*"),
        ("9", "9", "("),
        ("0", "0", ")"),
        ("minus", "-", "_"),
        ("equal", "=", "+"),
        ("leftbracket", "[", "{"),
        ("rightbracket", "]", "}"),
        ("backslash", "\\", "|"),
        ("semicolon", ";", ":"),
        ("apostrophe", "'", '"'),
        ("grave", "`", "~"),
        ("comma", ",", "<"),
        ("period", ".", ">"),
        ("slash", "/", "?"),
    ]:
        pos[key] = plain
        pos[f"shift+{key}"] = shifted
    pos.update({"space": " ", "enter": "\n", "tab": "\t"})
    return pos


US = _us_positions()

# Windows "United Kingdom" (00000809): the differences from US.
EN_GB_WINDOWS = dict(US)
EN_GB_WINDOWS.update(
    {
        "shift+2": '"',
        "shift+3": "£",
        "shift+apostrophe": "@",
        "shift+grave": "¬",
        "ralt+grave": "¦",
        "ralt+4": "€",
        "nonus_hash": "#",
        "shift+nonus_hash": "~",
        "nonus_backslash": "\\",
        "shift+nonus_backslash": "|",
    }
)
del EN_GB_WINDOWS["backslash"], EN_GB_WINDOWS["shift+backslash"]

# Windows "English (India)" (00004009): US plus the rupee sign on AltGr+4.
EN_IN_WINDOWS = dict(US)
EN_IN_WINDOWS["ralt+4"] = "₹"

LAYOUTS = {
    "us": {
        "name": "US",
        "os": ["windows", "mac", "linux"],
        "positions": US,
        "notes": "Windows 'US', macOS 'U.S.', Linux 'us'. Also correct for all "
        "ASCII text on Windows 'English (India)'.",
    },
    "en-IN": {
        "name": "English (India)",
        "os": ["windows"],
        "positions": EN_IN_WINDOWS,
        "notes": "Windows 'English (India)' layout 00004009: US + ₹ on AltGr+4.",
    },
    "en-GB": {
        "name": "United Kingdom",
        "os": ["windows"],
        "positions": EN_GB_WINDOWS,
        "notes": "Windows 'United Kingdom' layout 00000809. Not the macOS 'British' "
        "layout, which differs.",
    },
}


def char_map(layout):
    """character -> key combo, preferring the simplest combo for each character."""
    if layout not in LAYOUTS:
        raise ValueError(f"unknown layout {layout!r}; known: {', '.join(LAYOUTS)}")
    out = {}
    for combo, char in sorted(
        LAYOUTS[layout]["positions"].items(), key=lambda kv: kv[0].count("+")
    ):
        out.setdefault(char, combo)
    return out


class UnsupportedCharacters(ValueError):
    pass


def text_to_keys(text, layout):
    """Text -> list of key combos for the given layout. Rejects anything it can't type."""
    chars = char_map(layout)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    bad = sorted({c for c in text if c not in chars})
    if bad:
        raise UnsupportedCharacters(
            f"the {layout} layout cannot type: " + ", ".join(repr(c) for c in bad)
        )
    return [chars[c] for c in text]


def typeable(layout):
    """Every character the layout can type, as one string (for verification tests)."""
    return "".join(sorted(c for c in char_map(layout) if c not in "\n\t"))


# ---------------------------------------------------------------- detection

# Keys whose output differs between common layouts. They are typed separated
# by spaces, so dead keys (e.g. ^ on German) print their accent and the result
# is easy to read in a screenshot.
PROBE_KEYS = [
    "shift+2",
    "shift+3",
    "shift+apostrophe",
    "grave",
    "shift+grave",
    "nonus_backslash",
    "y",
    "z",
    "q",
    "a",
    "m",
    "semicolon",
    "shift+semicolon",
    "leftbracket",
    "ralt+4",
]

# Detection-only signatures for layouts we can't type yet, so the agent can tell
# the user what it found. Values are approximate ("" = no character).
DETECT_ONLY = {
    "de": {
        "name": "German (QWERTZ)",
        "positions": {
            "shift+2": '"',
            "shift+3": "§",
            "shift+apostrophe": "Ä",
            "grave": "^",
            "shift+grave": "°",
            "nonus_backslash": "<",
            "y": "z",
            "z": "y",
            "q": "q",
            "a": "a",
            "m": "m",
            "semicolon": "ö",
            "shift+semicolon": "Ö",
            "leftbracket": "ü",
            "ralt+4": "",
        },
    },
    "fr": {
        "name": "French (AZERTY)",
        "positions": {
            "shift+2": "2",
            "shift+3": "3",
            "shift+apostrophe": "%",
            "grave": "²",
            "shift+grave": "",
            "nonus_backslash": "<",
            "y": "y",
            "z": "w",
            "q": "a",
            "a": "q",
            "m": ",",
            "semicolon": "m",
            "shift+semicolon": "M",
            "leftbracket": "^",
            "ralt+4": "{",
        },
    },
}


def probe_expected(positions):
    return [positions.get(k, "") for k in PROBE_KEYS]


def probe_key_sequence():
    """The probe as key presses: each probe key followed by a space."""
    seq = []
    for k in PROBE_KEYS:
        seq += [k, "space"]
    return seq


def match_probe(observed):
    """Compare what the probe typed (read from the screen) with each layout.

    `observed` is the typed line, with the outputs separated by spaces. Keys that
    produce nothing on a layout leave an empty slot, so compare by position.
    Returns layouts ranked by how many probe keys matched.
    """
    got = observed.replace("\u00a0", " ").rstrip("\n").split(" ")
    got = (got + [""] * len(PROBE_KEYS))[: len(PROBE_KEYS)]

    def score(positions):
        expected = probe_expected(positions)
        hits = sum(1 for e, g in zip(expected, got, strict=False) if e == g)
        diffs = [
            {"key": k, "expected": e, "observed": g}
            for k, e, g in zip(PROBE_KEYS, expected, got, strict=False)
            if e != g
        ]
        return hits, diffs

    results = []
    for lid, info in LAYOUTS.items():
        hits, diffs = score(info["positions"])
        results.append(
            {
                "layout": lid,
                "name": info["name"],
                "supported": True,
                "matched": hits,
                "of": len(PROBE_KEYS),
                "differences": diffs,
            }
        )
    for lid, info in DETECT_ONLY.items():
        hits, diffs = score(info["positions"])
        results.append(
            {
                "layout": lid,
                "name": info["name"],
                "supported": False,
                "matched": hits,
                "of": len(PROBE_KEYS),
                "differences": diffs,
            }
        )
    results.sort(key=lambda r: (-r["matched"], not r["supported"]))
    return results
