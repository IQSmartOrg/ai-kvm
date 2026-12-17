"""BridgeDevice: the hid-bridge wire protocol, over any Transport.

The protocol (docs/device-protocol.md) is the JSON command set served by
pi-hid-bridge: "mouse/move", "keyboard/press", "sequence", "release_all",
"health", "keys", ... A Transport carries one command and returns its JSON
reply. Two transports exist:

  HttpTransport    (http_bridge.py)   HTTP + Bearer password, e.g. a Raspberry Pi
                                      or an ESP32-S3 / Pico W on Wi-Fi
  SerialTransport  (serial_bridge.py) one JSON line each way over a USB serial
                                      port, e.g. an ESP32-S3 or Pico on a cable

This class validates everything on the Mac before sending (unknown keys,
points outside the frame, missing capabilities raise ValueError and nothing is
sent) and maps protocol errors to DeviceError subclasses.
"""

import abc

from aikvm.devices.base import (
    Capabilities,
    DeviceAuthError,
    DeviceError,
    DeviceStatus,
    DeviceUnavailable,
    InputDevice,
    NoCredentials,
    check_actions,
    check_button,
    check_combo,
    check_point,
    optional_point,
    require,
)

PROTOCOL_VERSION = 1
# GET-style commands (no body); everything else is a POST-style command with a body.
QUERIES = ("health", "keys")


class BridgeError(Exception):
    """A protocol-level error reply: HTTP-style status code and message."""

    def __init__(self, status, message):
        super().__init__(f"{status}: {message}")
        self.status, self.message = status, message


class Transport(abc.ABC):
    address = "?"

    @abc.abstractmethod
    def call(self, op, body=None):
        """Send one command, return the reply body (a dict with "ok": true).
        Raises BridgeError for error replies and OSError if the device can't be reached."""

    @abc.abstractmethod
    def check_wrong_password_rejected(self):
        """Prove the device refuses a wrong password (for `aikvm smoke`). Raises if not."""

    def close(self):  # noqa: B027  (optional hook; most transports hold nothing)
        pass


def _to_device_error(e, address):
    if isinstance(e, BridgeError):
        if e.status == 400:
            return ValueError(e.message)
        if e.status == 401:
            return DeviceAuthError(f"{address} rejected the password ({e.message})")
        if e.status == 503:
            return DeviceUnavailable(e.message)
        return DeviceError(f"{address}: {e}")
    return DeviceError(f"cannot reach {address}: {getattr(e, 'reason', None) or e}")


class BridgeDevice(InputDevice):
    type_name = "bridge"
    # Defaults match pi-hid-bridge. A device may report its own in health/hello
    # under "capabilities" (see docs/device-protocol.md).
    default_capabilities = Capabilities()

    def __init__(self, transport, capabilities=None, type_name=None):
        self.transport = transport
        self.capabilities = capabilities or self.default_capabilities
        if type_name:
            self.type_name = type_name

    @property
    def address(self):
        return self.transport.address

    def _call(self, op, body=None):
        try:
            return self.transport.call(op, body)
        except (BridgeError, OSError) as e:
            raise _to_device_error(e, self.address) from None

    # ---------------- status

    def status(self):
        try:
            h = self._call("health")
        except NoCredentials as e:
            return DeviceStatus(False, False, None, error=str(e))
        except DeviceAuthError as e:
            return DeviceStatus(True, False, None, error=str(e))
        except (DeviceError, ValueError) as e:
            return DeviceStatus(False, False, None, error=str(e))
        if isinstance(h.get("capabilities"), dict):
            self.capabilities = Capabilities.from_dict(h["capabilities"], self.capabilities)
        usb = h.get("usb", {}) or {}
        devices = {n: d.get("writable") for n, d in (h.get("devices") or {}).items()}
        connected = (
            ("configured" in usb.values()) if self.capabilities.host_connection_signal else None
        )
        details = {"protocol": h.get("protocol"), "usb": usb, "devices": devices}
        return DeviceStatus(True, True, connected, details)

    # ---------------- pointer

    def move(self, x, y, frame_w, frame_h):
        require(self.capabilities, "absolute_pointer", "move to a point")
        check_point(x, y, frame_w, frame_h)
        self._call("mouse/move", {"x": x, "y": y, "width": frame_w, "height": frame_h})

    def move_relative(self, dx, dy):
        require(self.capabilities, "relative_pointer", "move the pointer relatively")
        self._call("mouse/move_relative", {"dx": int(dx), "dy": int(dy)})

    def _point_body(self, x, y, frame_w, frame_h):
        if optional_point(x, y, frame_w, frame_h):
            require(self.capabilities, "absolute_pointer", "click at a point")
            return {"x": x, "y": y, "width": frame_w, "height": frame_h}
        return {}

    def click(self, button="left", count=1, x=None, y=None, frame_w=None, frame_h=None):
        check_button(button)
        if not 1 <= int(count) <= 3:
            raise ValueError("count must be 1, 2 or 3")
        body = self._point_body(x, y, frame_w, frame_h)
        if not body:
            require(self.capabilities, "relative_pointer", "click where the pointer is")
        self._call("mouse/click", {"button": button, "count": int(count), **body})

    def button_down(self, button="left", x=None, y=None, frame_w=None, frame_h=None):
        check_button(button)
        self._call("mouse/down", {"button": button, **self._point_body(x, y, frame_w, frame_h)})

    def button_up(self, button="left"):
        check_button(button)
        self._call("mouse/up", {"button": button})

    def scroll(self, dy=0, dx=0, x=None, y=None, frame_w=None, frame_h=None):
        if not dy and not dx:
            raise ValueError("give dy and/or dx (wheel notches; dy > 0 is up)")
        self._call(
            "mouse/scroll",
            {"dy": int(dy), "dx": int(dx), **self._point_body(x, y, frame_w, frame_h)},
        )

    def drag(self, x1, y1, x2, y2, frame_w, frame_h, button="left"):
        require(self.capabilities, "absolute_pointer", "drag between points")
        check_button(button)
        check_point(x1, y1, frame_w, frame_h)
        check_point(x2, y2, frame_w, frame_h)
        self._call(
            "mouse/drag",
            {
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
                "width": frame_w,
                "height": frame_h,
                "button": button,
            },
        )

    # ---------------- keyboard

    def press(self, combo, repeat=1):
        check_combo(combo, self.capabilities)
        if not 1 <= int(repeat) <= 100:
            raise ValueError("repeat must be 1..100")
        self._call("keyboard/press", {"keys": combo, "repeat": int(repeat)})

    def key_down(self, combo):
        check_combo(combo, self.capabilities)
        self._call("keyboard/down", {"keys": combo})

    def key_up(self, combo):
        check_combo(combo, self.capabilities)
        self._call("keyboard/up", {"keys": combo})

    def run(self, actions):
        check_actions(actions, self.capabilities)
        steps = [
            {"action": "keyboard/press", "keys": a["press"]}
            if "press" in a
            else {"action": "sleep", "ms": a["sleep"]}
            for a in actions
        ]
        n = max(1, int(self.capabilities.max_batch))
        for i in range(0, len(steps), n):
            self._call("sequence", {"actions": steps[i : i + n]})
        return len(steps)

    def release_all(self):
        return self._call("release_all", {}).get("errors", [])

    def supported_keys(self):
        return {k: v for k, v in self._call("keys").items() if k != "ok"}

    def smoke_steps(self):
        return [("wrong password rejected", self.transport.check_wrong_password_rejected)]
