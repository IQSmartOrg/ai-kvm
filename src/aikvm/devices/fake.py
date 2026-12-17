"""FakeDevice: an in-memory input device that records every call. For tests and
dry runs (config.json {"device": {"type": "fake"}})."""

from aikvm.devices.base import (
    Capabilities,
    DeviceStatus,
    InputDevice,
    check_actions,
    check_button,
    check_combo,
    check_point,
    optional_point,
    require,
)


class FakeDevice(InputDevice):
    type_name = "fake"

    def __init__(self, name="fake", capabilities=None, target_connected=True):
        self.name = name
        self.capabilities = capabilities or Capabilities()
        self.target_connected = target_connected
        self.calls = []  # [(method, args...)]

    @property
    def address(self):
        return self.name

    def _rec(self, *call):
        self.calls.append(call)

    def status(self):
        connected = self.target_connected if self.capabilities.host_connection_signal else None
        return DeviceStatus(True, True, connected, {"calls": len(self.calls)})

    def move(self, x, y, frame_w, frame_h):
        require(self.capabilities, "absolute_pointer", "move to a point")
        check_point(x, y, frame_w, frame_h)
        self._rec("move", x / (frame_w - 1), y / (frame_h - 1))

    def move_relative(self, dx, dy):
        require(self.capabilities, "relative_pointer", "move the pointer relatively")
        self._rec("move_relative", int(dx), int(dy))

    def _point(self, x, y, frame_w, frame_h):
        if optional_point(x, y, frame_w, frame_h):
            require(self.capabilities, "absolute_pointer", "click at a point")
            return (x / (frame_w - 1), y / (frame_h - 1))
        return None

    def click(self, button="left", count=1, x=None, y=None, frame_w=None, frame_h=None):
        check_button(button)
        if not 1 <= int(count) <= 3:
            raise ValueError("count must be 1, 2 or 3")
        at = self._point(x, y, frame_w, frame_h)
        if at is None:
            require(self.capabilities, "relative_pointer", "click where the pointer is")
        self._rec("click", button, int(count), at)

    def button_down(self, button="left", x=None, y=None, frame_w=None, frame_h=None):
        check_button(button)
        self._rec("button_down", button, self._point(x, y, frame_w, frame_h))

    def button_up(self, button="left"):
        check_button(button)
        self._rec("button_up", button)

    def scroll(self, dy=0, dx=0, x=None, y=None, frame_w=None, frame_h=None):
        if not dy and not dx:
            raise ValueError("give dy and/or dx (wheel notches; dy > 0 is up)")
        self._rec("scroll", int(dy), int(dx), self._point(x, y, frame_w, frame_h))

    def drag(self, x1, y1, x2, y2, frame_w, frame_h, button="left"):
        require(self.capabilities, "absolute_pointer", "drag between points")
        check_button(button)
        check_point(x1, y1, frame_w, frame_h)
        check_point(x2, y2, frame_w, frame_h)
        self._rec(
            "drag",
            button,
            (x1 / (frame_w - 1), y1 / (frame_h - 1)),
            (x2 / (frame_w - 1), y2 / (frame_h - 1)),
        )

    def press(self, combo, repeat=1):
        check_combo(combo, self.capabilities)
        if not 1 <= int(repeat) <= 100:
            raise ValueError("repeat must be 1..100")
        for _ in range(int(repeat)):
            self._rec("press", combo)

    def key_down(self, combo):
        check_combo(combo, self.capabilities)
        self._rec("key_down", combo)

    def key_up(self, combo):
        check_combo(combo, self.capabilities)
        self._rec("key_up", combo)

    def run(self, actions):
        check_actions(actions, self.capabilities)
        for a in actions:  # no real sleeping in the fake
            self._rec(*(("press", a["press"]) if "press" in a else ("sleep", a["sleep"])))
        return len(actions)

    def release_all(self):
        self._rec("release_all")
        return []

    def pressed(self):
        """Combos pressed so far, in order."""
        return [c[1] for c in self.calls if c[0] == "press"]
