"""HID report descriptors, device writers and the input controller.

The Pi exposes four HID functions over its USB-C port (see gadget_setup.py):

  keyboard   boot keyboard, 8-byte report  [mods, 0, k1..k6]
  mouse_abs  absolute pointer, 7 bytes     [buttons, x16, y16, wheel, pan]
  mouse_rel  relative mouse, 5 bytes       [buttons, dx, dy, wheel, pan]
  consumer   media keys, 2 bytes           [usage16]

Absolute positioning (0..32767 on both axes) lets the AI click exact screen
coordinates without fighting pointer acceleration. The Pi stores no screen size:
every coordinate arrives with the width/height of the frame (screenshot) it was
measured in, and is converted to a fraction of the screen. The relative mouse is for
clicks/scrolls "where the pointer is" and for apps that ignore absolute input.
"""

import errno
import json
import os
import select
import struct
import threading
import time

import keymap

KEYBOARD_DESC = bytes(
    [
        0x05,
        0x01,
        0x09,
        0x06,
        0xA1,
        0x01,  # Generic Desktop, Keyboard
        0x05,
        0x07,
        0x19,
        0xE0,
        0x29,
        0xE7,  # modifiers E0-E7
        0x15,
        0x00,
        0x25,
        0x01,
        0x75,
        0x01,
        0x95,
        0x08,
        0x81,
        0x02,
        0x95,
        0x01,
        0x75,
        0x08,
        0x81,
        0x03,  # reserved byte
        0x95,
        0x05,
        0x75,
        0x01,
        0x05,
        0x08,
        0x19,
        0x01,
        0x29,
        0x05,
        0x91,
        0x02,  # 5 LEDs (output)
        0x95,
        0x01,
        0x75,
        0x03,
        0x91,
        0x03,  # LED padding
        0x95,
        0x06,
        0x75,
        0x08,
        0x15,
        0x00,
        0x26,
        0xFF,
        0x00,
        0x05,
        0x07,
        0x19,
        0x00,
        0x2A,
        0xFF,
        0x00,
        0x81,
        0x00,  # 6 key slots
        0xC0,
    ]
)

_BUTTONS_5 = [
    0x05,
    0x09,
    0x19,
    0x01,
    0x29,
    0x05,  # buttons 1-5
    0x15,
    0x00,
    0x25,
    0x01,
    0x95,
    0x05,
    0x75,
    0x01,
    0x81,
    0x02,
    0x95,
    0x01,
    0x75,
    0x03,
    0x81,
    0x03,  # padding
]
_WHEEL_PAN = [
    0x05,
    0x01,
    0x09,
    0x38,
    0x15,
    0x81,
    0x25,
    0x7F,
    0x75,
    0x08,
    0x95,
    0x01,
    0x81,
    0x06,  # vertical wheel, relative
    0x05,
    0x0C,
    0x0A,
    0x38,
    0x02,
    0x15,
    0x81,
    0x25,
    0x7F,
    0x75,
    0x08,
    0x95,
    0x01,
    0x81,
    0x06,  # AC Pan (horizontal)
]

MOUSE_ABS_DESC = bytes(
    [
        0x05,
        0x01,
        0x09,
        0x02,
        0xA1,
        0x01,
        0x09,
        0x01,
        0xA1,
        0x00,
        *_BUTTONS_5,
        0x05,
        0x01,
        0x09,
        0x30,
        0x09,
        0x31,
        0x16,
        0x00,
        0x00,
        0x26,
        0xFF,
        0x7F,  # 0..32767
        0x75,
        0x10,
        0x95,
        0x02,
        0x81,
        0x02,  # X, Y absolute
        *_WHEEL_PAN,
        0xC0,
        0xC0,
    ]
)

MOUSE_REL_DESC = bytes(
    [
        0x05,
        0x01,
        0x09,
        0x02,
        0xA1,
        0x01,
        0x09,
        0x01,
        0xA1,
        0x00,
        *_BUTTONS_5,
        0x05,
        0x01,
        0x09,
        0x30,
        0x09,
        0x31,
        0x15,
        0x81,
        0x25,
        0x7F,
        0x75,
        0x08,
        0x95,
        0x02,
        0x81,
        0x06,  # X, Y relative
        *_WHEEL_PAN,
        0xC0,
        0xC0,
    ]
)

CONSUMER_DESC = bytes(
    [
        0x05,
        0x0C,
        0x09,
        0x01,
        0xA1,
        0x01,
        0x15,
        0x00,
        0x26,
        0xFF,
        0x03,
        0x19,
        0x00,
        0x2A,
        0xFF,
        0x03,
        0x75,
        0x10,
        0x95,
        0x01,
        0x81,
        0x00,
        0xC0,
    ]
)

# name -> (subclass, protocol, report_length, descriptor)
FUNCTIONS = {
    "keyboard": (1, 1, 8, KEYBOARD_DESC),
    "mouse_abs": (0, 0, 7, MOUSE_ABS_DESC),
    "mouse_rel": (0, 0, 5, MOUSE_REL_DESC),
    "consumer": (0, 0, 2, CONSUMER_DESC),
}

ABS_MAX = 32767
BUTTONS = {"left": 0x01, "right": 0x02, "middle": 0x04, "back": 0x08, "forward": 0x10}


class HidUnavailable(Exception):
    """The target computer is not connected, asleep, or not reading reports."""


class HidWriter:
    """Writes fixed-size reports to one /dev/hidgN, reopening after errors."""

    def __init__(self, name, path, timeout=1.0):
        self.name, self.path, self.timeout = name, path, timeout
        self._fd = None

    def _open(self):
        if self._fd is None:
            try:
                self._fd = os.open(self.path, os.O_WRONLY | os.O_NONBLOCK)
            except OSError as e:
                raise HidUnavailable(f"{self.name}: cannot open {self.path}: {e.strerror}")
        return self._fd

    def close(self):
        if self._fd is not None:
            try:
                os.close(self._fd)
            finally:
                self._fd = None

    LINK_DOWN = (errno.ESHUTDOWN, errno.EPIPE, errno.ENODEV, errno.EIO, errno.EBADF)

    def write(self, report):
        deadline = time.monotonic() + self.timeout
        reopened = False
        while True:
            fd = self._open()
            try:
                os.write(fd, report)
                return
            except BlockingIOError:
                # The host has not collected the previous report yet.
                left = deadline - time.monotonic()
                if left <= 0:
                    raise HidUnavailable(
                        f"{self.name}: target is not reading input "
                        "(unplugged, asleep, or not enumerated)"
                    )
                select.select([], [fd], [], min(left, 0.05))
            except OSError as e:
                self.close()
                if e.errno in self.LINK_DOWN:
                    if not reopened:
                        # The open fd may be stale, e.g. pihid-gadget restarted and
                        # recreated /dev/hidgN: reopen once and try again.
                        reopened = True
                        continue
                    raise HidUnavailable(f"{self.name}: USB link is down ({e.strerror})")
                raise

    def available(self):
        return os.path.exists(self.path) and os.access(self.path, os.W_OK)


def load_devices(path):
    """Read the name -> /dev/hidgN map written by gadget_setup.py."""
    with open(path) as f:
        devices = json.load(f)
    missing = [n for n in FUNCTIONS if n not in devices]
    if missing:
        raise RuntimeError(f"{path} is missing devices: {', '.join(missing)}")
    return devices


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _chunks(total, limit=127):
    """Split a signed amount into steps of at most +-limit."""
    sign = 1 if total >= 0 else -1
    left = abs(int(total))
    while left > 0:
        step = min(left, limit)
        yield sign * step
        left -= step


class Controller:
    """All keyboard and mouse operations, serialized by one lock."""

    def __init__(self, devices, key_delay=0.008, timeout=1.0):
        self.kb = HidWriter("keyboard", devices["keyboard"], timeout)
        self.abs = HidWriter("mouse_abs", devices["mouse_abs"], timeout)
        self.rel = HidWriter("mouse_rel", devices["mouse_rel"], timeout)
        self.consumer = HidWriter("consumer", devices["consumer"], timeout)
        self.key_delay = key_delay
        self.lock = threading.RLock()
        self.held_mods = 0
        self.held_keys = []
        self.abs_buttons = 0
        self.rel_buttons = 0
        self.abs_pos = (0, 0)  # last absolute position, in HID units

    # ---------------- status ----------------

    def status(self):
        return {
            "devices": {
                w.name: {"path": w.path, "writable": w.available()}
                for w in (self.kb, self.abs, self.rel, self.consumer)
            },
            "held": {
                "modifiers": self.held_mods,
                "keys": list(self.held_keys),
                "abs_buttons": self.abs_buttons,
                "rel_buttons": self.rel_buttons,
            },
        }

    # ---------------- keyboard ----------------

    def _kb_report(self, mods, keys):
        slots = list(keys)[: keymap.MAX_KEYS]
        slots += [0] * (keymap.MAX_KEYS - len(slots))
        self.kb.write(bytes([mods & 0xFF, 0, *slots]))

    def _send_held(self):
        self._kb_report(self.held_mods, self.held_keys)

    def _sleep(self, seconds=None):
        time.sleep(self.key_delay if seconds is None else seconds)

    def key_down(self, combo):
        c = keymap.parse_combo(combo)
        with self.lock:
            if c.consumer is not None:
                self.consumer.write(struct.pack("<H", c.consumer))
                return
            keys = self.held_keys + [k for k in c.keys if k not in self.held_keys]
            if len(keys) > keymap.MAX_KEYS:
                raise ValueError(f"cannot hold more than {keymap.MAX_KEYS} keys")
            self.held_mods |= c.modifiers
            self.held_keys = keys
            self._send_held()

    def key_up(self, combo):
        c = keymap.parse_combo(combo)
        with self.lock:
            if c.consumer is not None:
                self.consumer.write(struct.pack("<H", 0))
                return
            self.held_mods &= ~c.modifiers
            self.held_keys = [k for k in self.held_keys if k not in c.keys]
            self._send_held()

    def press(self, combo, repeat=1, hold_ms=None):
        """Press and release a combo: modifiers first, then keys, then release."""
        c = keymap.parse_combo(combo)
        hold = self.key_delay if hold_ms is None else hold_ms / 1000
        with self.lock:
            for i in range(repeat):
                if c.consumer is not None:
                    self.consumer.write(struct.pack("<H", c.consumer))
                    self._sleep(hold)
                    self.consumer.write(struct.pack("<H", 0))
                else:
                    mods = self.held_mods | c.modifiers
                    if c.modifiers:
                        self._kb_report(mods, self.held_keys)
                        self._sleep()
                    self._kb_report(mods, self.held_keys + list(c.keys))
                    self._sleep(hold)
                    if c.modifiers:
                        self._kb_report(mods, self.held_keys)
                        self._sleep()
                    self._send_held()
                if i + 1 < repeat:
                    self._sleep()

    def type_text(self, text, delay_ms=None):
        strokes = keymap.text_to_strokes(text)  # validates everything first
        delay = self.key_delay if delay_ms is None else delay_ms / 1000
        shift = keymap.MODIFIERS["lshift"]
        with self.lock:
            for usage, needs_shift in strokes:
                mods = self.held_mods | (shift if needs_shift else 0)
                self._kb_report(mods, [usage])
                self._sleep(delay)
                self._kb_report(self.held_mods, [])
                self._sleep(delay)
            self._send_held()
        return len(strokes)

    # ---------------- mouse ----------------

    @staticmethod
    def to_abs(x, y, width, height):
        """Pixel (x, y) in a width x height frame -> HID 0..32767 units."""
        if width is None or height is None:
            raise ValueError(
                "coordinates need the 'width' and 'height' of the frame "
                "(screenshot) they were measured in"
            )
        w, h = width, height
        if w < 2 or h < 2:
            raise ValueError("width and height must be at least 2")
        if not (0 <= x <= w - 1 and 0 <= y <= h - 1):
            raise ValueError(f"({x}, {y}) is outside the {w}x{h} frame")
        return (round(x * ABS_MAX / (w - 1)), round(y * ABS_MAX / (h - 1)))

    def _abs_report(self, wheel=0, pan=0):
        ax, ay = self.abs_pos
        self.abs.write(struct.pack("<BHHbb", self.abs_buttons, ax, ay, wheel, pan))

    def _rel_report(self, dx=0, dy=0, wheel=0, pan=0):
        self.rel.write(struct.pack("<Bbbbb", self.rel_buttons, dx, dy, wheel, pan))

    def move(self, x, y, width=None, height=None):
        pos = self.to_abs(x, y, width, height)
        with self.lock:
            self.abs_pos = pos
            self._abs_report()

    def move_relative(self, dx, dy):
        dx, dy = int(dx), int(dy)
        with self.lock:
            xs, ys = list(_chunks(dx)), list(_chunks(dy))
            for i in range(max(len(xs), len(ys))):
                self._rel_report(xs[i] if i < len(xs) else 0, ys[i] if i < len(ys) else 0)
                self._sleep()

    @staticmethod
    def _button(name):
        try:
            return BUTTONS[name]
        except KeyError:
            raise ValueError(f"unknown button {name!r}; use one of {', '.join(BUTTONS)}")

    def button_down(self, button="left", x=None, y=None, width=None, height=None):
        bit = self._button(button)
        with self.lock:
            if x is not None and y is not None:
                self.abs_pos = self.to_abs(x, y, width, height)
                self.abs_buttons |= bit
                self._abs_report()
            else:
                self.rel_buttons |= bit
                self._rel_report()

    def button_up(self, button="left"):
        bit = self._button(button)
        with self.lock:
            if self.abs_buttons & bit:
                self.abs_buttons &= ~bit
                self._abs_report()
            if self.rel_buttons & bit:
                self.rel_buttons &= ~bit
                self._rel_report()

    def click(
        self, button="left", count=1, x=None, y=None, width=None, height=None, interval_ms=60
    ):
        bit = self._button(button)
        if not 1 <= count <= 3:
            raise ValueError("count must be 1, 2 or 3")
        with self.lock:
            use_abs = x is not None and y is not None
            if use_abs:
                self.abs_pos = self.to_abs(x, y, width, height)
                self._abs_report()
                self._sleep(0.02)
            for i in range(count):
                if use_abs:
                    self.abs_buttons |= bit
                    self._abs_report()
                    self._sleep(0.02)
                    self.abs_buttons &= ~bit
                    self._abs_report()
                else:
                    self.rel_buttons |= bit
                    self._rel_report()
                    self._sleep(0.02)
                    self.rel_buttons &= ~bit
                    self._rel_report()
                if i + 1 < count:
                    self._sleep(interval_ms / 1000)

    def scroll(self, dy=0, dx=0, x=None, y=None, width=None, height=None):
        """Scroll by wheel notches. dy > 0 scrolls up, dx > 0 scrolls right."""
        with self.lock:
            if x is not None and y is not None:
                self.move(x, y, width, height)
                self._sleep(0.02)
            ys, xs = list(_chunks(dy)), list(_chunks(dx))
            for i in range(max(len(ys), len(xs))):
                self._rel_report(wheel=ys[i] if i < len(ys) else 0, pan=xs[i] if i < len(xs) else 0)
                self._sleep()

    def drag(
        self, x1, y1, x2, y2, button="left", steps=20, duration_ms=300, width=None, height=None
    ):
        bit = self._button(button)
        steps = max(1, min(int(steps), 500))
        start = self.to_abs(x1, y1, width, height)
        end = self.to_abs(x2, y2, width, height)
        with self.lock:
            self.abs_pos = start
            self._abs_report()
            self._sleep(0.03)
            self.abs_buttons |= bit
            self._abs_report()
            self._sleep(0.05)
            for i in range(1, steps + 1):
                self.abs_pos = (
                    round(start[0] + (end[0] - start[0]) * i / steps),
                    round(start[1] + (end[1] - start[1]) * i / steps),
                )
                self._abs_report()
                self._sleep(duration_ms / 1000 / steps)
            self._sleep(0.05)
            self.abs_buttons &= ~bit
            self._abs_report()

    # ---------------- safety ----------------

    def release_all(self):
        """Release every key and button. Errors are collected, not raised early."""
        errors = []
        with self.lock:
            self.held_mods, self.held_keys = 0, []
            self.abs_buttons = self.rel_buttons = 0
            for fn in (
                lambda: self._kb_report(0, []),
                lambda: self.consumer.write(struct.pack("<H", 0)),
                self._abs_report,
                self._rel_report,
            ):
                try:
                    fn()
                except HidUnavailable as e:
                    errors.append(str(e))
        return errors
