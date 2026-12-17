"""The device-independent key vocabulary.

Every input device backend speaks the same language: physical key positions
named after their US-layout labels ("a", "shift+2", "ralt+4", "nonus_hash",
"enter", "volumeup"), joined with "+" into combos. Which character a key
produces is decided by the target's OS layout, which layouts.py handles; a
backend only has to press the positions it is told.

The vocabulary is defined once, in a standard-library-only file that is also
shipped to the Raspberry Pi (provisioning/pi/payload/keymap.py). It is loaded here
as plain data under a private name, so nothing Pi-specific is imported.
"""

import importlib.util
import os

_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "provisioning", "pi", "payload", "keymap.py"
)
_spec = importlib.util.spec_from_file_location("aikvm._keymap", _PATH)
_keymap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_keymap)

Combo = _keymap.Combo
MODIFIERS = _keymap.MODIFIERS
KEYS = _keymap.KEYS
CONSUMER = _keymap.CONSUMER
MAX_KEYS = _keymap.MAX_KEYS


def parse_combo(combo):
    """'ctrl+shift+t' -> Combo(modifiers, keys, consumer). ValueError if unknown."""
    return _keymap.parse_combo(combo)


def all_key_names():
    """{"keys": [...], "modifiers": [...], "media": [...]}."""
    return _keymap.all_key_names()
