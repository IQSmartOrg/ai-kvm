"""The input device ("hands") interface.

An InputDevice presses keys and moves the mouse on the target computer. The
contract every backend implements is device-independent:

  * Keys are physical key positions with US names, joined with "+":
    "a", "shift+2", "ralt+4", "nonus_hash", "ctrl+alt+delete", "volumeup"
    (the vocabulary is aikvm.keys). layouts.py turns text into these names for
    the target's keyboard layout; a backend never needs to know the layout.
  * Coordinates are pixels in a frame (normally the last screenshot) and always
    come with that frame's width and height. The backend maps them to the real
    screen; it stores nothing about the target.
  * Invalid input (unknown key, point outside the frame, missing frame size,
    bad action) raises ValueError, and nothing is sent.
  * Problems reaching the device raise DeviceError (DeviceAuthError for a
    rejected password, DeviceUnavailable when the target isn't reading input).

Backends (see devices/__init__.py for the registry):
  bridge.py         BridgeDevice: the hid-bridge wire protocol (docs/device-protocol.md)
                    over a Transport. HttpBridgeDevice (http_bridge.py, the
                    Raspberry Pi today) and SerialBridgeDevice (serial_bridge.py,
                    for boards on a USB serial port) are two transports for it.
  fake.py           FakeDevice: in memory, for tests.
How a device gets set up (SD card, firmware...) is provisioning, kept apart in
aikvm/provisioning. tests/test_device_contract.py checks any backend.
"""

import abc
import dataclasses
import time

from aikvm import keys

BUTTONS = ("left", "right", "middle", "back", "forward")


class DeviceError(Exception):
    """The device could not be reached or refused the request."""


class DeviceAuthError(DeviceError):
    """The device rejected our credentials."""


class NoCredentials(DeviceAuthError):
    """No usable password is configured on the Mac (nothing was sent)."""


class DeviceUnavailable(DeviceError):
    """The device is up but the target computer isn't reading input."""


@dataclasses.dataclass
class DeviceStatus:
    reachable: bool
    auth_ok: bool
    target_connected: bool | None  # None: the device can't tell (no host-connection signal)
    details: dict = dataclasses.field(default_factory=dict)
    error: str | None = None

    @property
    def ok(self):
        return self.reachable and self.auth_ok

    def to_dict(self):
        d = dataclasses.asdict(self)
        d["ok"] = self.ok
        if d["error"] is None:
            del d["error"]
        return d


@dataclasses.dataclass(frozen=True)
class Capabilities:
    """What a device can do. Small boards may lack some of these; callers check
    them and fail clearly instead of guessing (e.g. no click at x/y without an
    absolute pointer)."""

    absolute_pointer: bool = True  # can click exact frame coordinates
    relative_pointer: bool = True  # move_relative, click where the pointer is
    media_keys: bool = True  # volumeup, mute, ...
    max_keys_per_report: int = 6  # non-modifier keys held at once
    host_connection_signal: bool = True  # can tell whether the target enumerated it
    max_batch: int = 450  # actions per run() round trip

    @classmethod
    def from_dict(cls, d, base=None):
        base = base or cls()
        fields = {f.name for f in dataclasses.fields(cls)}
        return dataclasses.replace(base, **{k: v for k, v in (d or {}).items() if k in fields})


# ---------------------------------------------------------------- validation helpers


def check_combo(combo, caps=None):
    c = keys.parse_combo(combo)  # ValueError if unknown
    if caps is not None:
        if c.consumer is not None and not caps.media_keys:
            raise ValueError(f"this device has no media keys: {combo!r}")
        if len(c.keys) > caps.max_keys_per_report:
            raise ValueError(
                f"this device holds at most {caps.max_keys_per_report} keys at once: {combo!r}"
            )
    return combo


class NotSupported(ValueError):
    """The device lacks the capability this call needs."""


def require(caps, capability, what):
    if not getattr(caps, capability):
        raise NotSupported(f"this input device can't {what} (no {capability.replace('_', ' ')})")


def check_button(button):
    if button not in BUTTONS:
        raise ValueError(f"unknown button {button!r}; use one of {', '.join(BUTTONS)}")
    return button


def check_frame(frame_w, frame_h):
    if frame_w is None or frame_h is None:
        raise ValueError(
            "coordinates need the width and height of the frame (screenshot) they were measured in"
        )
    if frame_w < 2 or frame_h < 2:
        raise ValueError("frame width and height must be at least 2")
    return frame_w, frame_h


def check_point(x, y, frame_w, frame_h):
    w, h = check_frame(frame_w, frame_h)
    if not (0 <= x <= w - 1 and 0 <= y <= h - 1):
        raise ValueError(f"({x}, {y}) is outside the {w}x{h} frame")
    return w, h


def optional_point(x, y, frame_w, frame_h):
    """True if a point was given (and is valid), False if none."""
    if (x is None) != (y is None):
        raise ValueError("give both x and y, or neither")
    if x is None:
        return False
    check_point(x, y, frame_w, frame_h)
    return True


def check_actions(actions, caps=None):
    """Validate a run() batch: [{"press": combo} | {"sleep": ms}, ...]."""
    if not isinstance(actions, list) or not actions:
        raise ValueError("actions must be a non-empty list")
    for i, a in enumerate(actions):
        if not isinstance(a, dict) or len(a) != 1:
            raise ValueError(f"actions[{i}] must be {{'press': combo}} or {{'sleep': ms}}")
        if "press" in a:
            check_combo(a["press"], caps)
        elif "sleep" in a:
            ms = a["sleep"]
            if isinstance(ms, bool) or not isinstance(ms, (int, float)) or not 0 <= ms <= 10000:
                raise ValueError(f"actions[{i}]: sleep must be 0..10000 ms")
        else:
            raise ValueError(f"actions[{i}]: unknown action {next(iter(a))!r}")
    return actions


# ---------------------------------------------------------------- the interface


class InputDevice(abc.ABC):
    type_name = "?"
    capabilities = Capabilities()

    @property
    @abc.abstractmethod
    def address(self):
        """Where this device instance is, e.g. its URL. Part of instance_id."""

    @property
    def instance_id(self):
        """Stable id of this device instance: keyboard profiles are keyed by it."""
        return f"{self.type_name}:{self.address}"

    def profile_aliases(self):
        """Older profile keys that mean this instance (migration)."""
        return ()

    @abc.abstractmethod
    def status(self) -> DeviceStatus: ...

    # pointer
    @abc.abstractmethod
    def move(self, x, y, frame_w, frame_h): ...

    @abc.abstractmethod
    def move_relative(self, dx, dy): ...

    @abc.abstractmethod
    def click(self, button="left", count=1, x=None, y=None, frame_w=None, frame_h=None): ...

    @abc.abstractmethod
    def button_down(self, button="left", x=None, y=None, frame_w=None, frame_h=None): ...

    @abc.abstractmethod
    def button_up(self, button="left"): ...

    @abc.abstractmethod
    def scroll(self, dy=0, dx=0, x=None, y=None, frame_w=None, frame_h=None): ...

    @abc.abstractmethod
    def drag(self, x1, y1, x2, y2, frame_w, frame_h, button="left"): ...

    # keyboard
    @abc.abstractmethod
    def press(self, combo, repeat=1): ...

    @abc.abstractmethod
    def key_down(self, combo): ...

    @abc.abstractmethod
    def key_up(self, combo): ...

    def run(self, actions):
        """Run a batch [{"press": combo} | {"sleep": ms}, ...] in order.
        Backends override this to send it in as few round trips as possible.
        Everything is validated before anything is sent."""
        check_actions(actions, self.capabilities)
        for a in actions:
            if "press" in a:
                self.press(a["press"])
            else:
                time.sleep(a["sleep"] / 1000)
        return len(actions)

    @abc.abstractmethod
    def release_all(self): ...

    def supported_keys(self):
        """Key names this device accepts (default: the whole shared vocabulary)."""
        return keys.all_key_names()

    def smoke_steps(self):
        """Extra backend-specific steps for `aikvm smoke`: [(name, fn)]."""
        return []


def smoke(device, out=print):
    """Harmless checks on the real target: no clicks, no typing. True if all pass."""
    results = []

    def step(name, fn):
        t = time.monotonic()
        try:
            fn()
            results.append((name, True, f"{(time.monotonic() - t) * 1000:.0f} ms"))
        except Exception as e:
            results.append((name, False, str(e)))

    st = device.status()
    results.append(("device reachable", st.reachable, st.error or device.address))
    if st.reachable:
        results.append(("credentials accepted", st.auth_ok, st.error or "ok"))
    if st.ok:
        if st.target_connected is None:
            results.append(("target connected", True, "unknown: this device can't tell"))
        else:
            results.append(
                (
                    "target connected",
                    st.target_connected,
                    ", ".join(f"{k}={v}" for k, v in st.details.items() if k in ("usb", "link"))
                    or ("yes" if st.target_connected else "no"),
                )
            )
        if device.capabilities.absolute_pointer:
            step("move pointer to centre", lambda: device.move(50, 50, 101, 101))
        if device.capabilities.relative_pointer:
            step(
                "relative wiggle",
                lambda: (device.move_relative(40, 0), device.move_relative(-40, 0)),
            )
        step("press shift (no-op key)", lambda: device.press("shift"))
        for name, fn in device.smoke_steps():
            step(name, fn)
        step("release all", device.release_all)

    width = max(len(n) for n, _, _ in results)
    for name, ok, detail in results:
        out(f"  {'PASS' if ok else 'FAIL'}  {name.ljust(width)}  {detail}")
    return all(ok for _, ok, _ in results)
