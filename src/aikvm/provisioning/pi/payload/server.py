#!/usr/bin/env python3
"""HTTP API for the Pi HID bridge. Standard library only.

Every request needs  Authorization: Bearer <password>. The password is set at
install time (install.sh / aikvm setup) and stored in PIHID_PASSWORD_FILE.
Bodies and responses are JSON. Coordinates are pixels in a frame (normally the
screenshot) and always come with that frame's "width" and "height". The Pi keeps
no screen size or other state about the target.

Environment:
  PIHID_HOST        bind address            (default 0.0.0.0)
  PIHID_PORT        port                    (default 8080)
  PIHID_PASSWORD_FILE  password file        (default /etc/pihid/password)
  PIHID_DEVICES     device map from gadget  (default /run/pihid/devices.json)
  PIHID_ALLOW       optional client IPs/CIDRs, comma separated
  PIHID_KEY_DELAY_MS  delay between key reports (default 8)
"""

import glob
import hmac
import ipaddress
import json
import logging
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from hid import Controller, HidUnavailable, load_devices
import keymap

log = logging.getLogger("pihid")

MIN_PASSWORD_LENGTH = 12
PROTOCOL_VERSION = 1  # docs/device-protocol.md; reported by GET /health

MAX_BODY = 256 * 1024
MAX_TEXT = 20000
MAX_SEQUENCE = 500
MAX_SEQUENCE_SLEEP_MS = 60000


class BadRequest(ValueError):
    pass


# ---------------- request validation ----------------


def _num(body, key, required=True, default=None, lo=None, hi=None, integer=False):
    if key not in body or body[key] is None:
        if required:
            raise BadRequest(f"missing field {key!r}")
        return default
    v = body[key]
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise BadRequest(f"{key!r} must be a number")
    if integer and v != int(v):
        raise BadRequest(f"{key!r} must be a whole number")
    if lo is not None and v < lo or hi is not None and v > hi:
        raise BadRequest(f"{key!r} must be between {lo} and {hi}")
    return int(v) if integer else v


def _str(body, key, required=True, default=None):
    if key not in body or body[key] is None:
        if required:
            raise BadRequest(f"missing field {key!r}")
        return default
    if not isinstance(body[key], str):
        raise BadRequest(f"{key!r} must be a string")
    return body[key]


def _frame(body):
    """Optional reference frame size, and an optional point within it."""
    w = _num(body, "width", required=False, lo=2, hi=100000, integer=True)
    h = _num(body, "height", required=False, lo=2, hi=100000, integer=True)
    if (w is None) != (h is None):
        raise BadRequest("give both 'width' and 'height', or neither")
    return w, h


def _point(body, required):
    x = _num(body, "x", required=required)
    y = _num(body, "y", required=required)
    if (x is None) != (y is None):
        raise BadRequest("give both 'x' and 'y', or neither")
    if x is not None and body.get("width") is None:
        raise BadRequest(
            "'x'/'y' need the 'width' and 'height' of the frame (screenshot) they were measured in"
        )
    return x, y


# ---------------- actions ----------------
# Each takes (controller, body) and returns a JSON-able dict.


def a_mouse_move(c, b):
    w, h = _frame(b)
    x, y = _point(b, True)
    c.move(x, y, w, h)
    return {}


def a_mouse_move_relative(c, b):
    c.move_relative(
        _num(b, "dx", lo=-10000, hi=10000, integer=True),
        _num(b, "dy", lo=-10000, hi=10000, integer=True),
    )
    return {}


def a_mouse_click(c, b):
    w, h = _frame(b)
    x, y = _point(b, False)
    c.click(
        _str(b, "button", False, "left"),
        _num(b, "count", False, 1, 1, 3, integer=True),
        x,
        y,
        w,
        h,
        _num(b, "interval_ms", False, 60, 0, 1000),
    )
    return {}


def a_mouse_down(c, b):
    w, h = _frame(b)
    x, y = _point(b, False)
    c.button_down(_str(b, "button", False, "left"), x, y, w, h)
    return {}


def a_mouse_up(c, b):
    c.button_up(_str(b, "button", False, "left"))
    return {}


def a_mouse_scroll(c, b):
    w, h = _frame(b)
    x, y = _point(b, False)
    dy = _num(b, "dy", False, 0, -1000, 1000, integer=True)
    dx = _num(b, "dx", False, 0, -1000, 1000, integer=True)
    if not dx and not dy:
        raise BadRequest("give 'dy' and/or 'dx' (wheel notches; dy > 0 is up)")
    c.scroll(dy, dx, x, y, w, h)
    return {}


def a_mouse_drag(c, b):
    w, h = _frame(b)
    if w is None:
        raise BadRequest("drag needs the 'width' and 'height' of the frame (screenshot)")
    c.drag(
        _num(b, "x1"),
        _num(b, "y1"),
        _num(b, "x2"),
        _num(b, "y2"),
        _str(b, "button", False, "left"),
        _num(b, "steps", False, 20, 1, 500, integer=True),
        _num(b, "duration_ms", False, 300, 0, 10000),
        w,
        h,
    )
    return {}


def a_keyboard_type(c, b):
    text = _str(b, "text")
    if len(text) > MAX_TEXT:
        raise BadRequest(f"text is longer than {MAX_TEXT} characters; split it")
    n = c.type_text(text, _num(b, "delay_ms", False, None, 0, 500))
    return {"typed": n}


def a_keyboard_press(c, b):
    c.press(
        _str(b, "keys"),
        _num(b, "repeat", False, 1, 1, 100, integer=True),
        _num(b, "hold_ms", False, None, 0, 5000),
    )
    return {}


def a_keyboard_down(c, b):
    c.key_down(_str(b, "keys"))
    return {}


def a_keyboard_up(c, b):
    c.key_up(_str(b, "keys"))
    return {}


def a_release_all(c, b):
    errors = c.release_all()
    return {"errors": errors} if errors else {}


ACTIONS = {
    "mouse/move": a_mouse_move,
    "mouse/move_relative": a_mouse_move_relative,
    "mouse/click": a_mouse_click,
    "mouse/down": a_mouse_down,
    "mouse/up": a_mouse_up,
    "mouse/scroll": a_mouse_scroll,
    "mouse/drag": a_mouse_drag,
    "keyboard/type": a_keyboard_type,
    "keyboard/press": a_keyboard_press,
    "keyboard/down": a_keyboard_down,
    "keyboard/up": a_keyboard_up,
    "release_all": a_release_all,
}


def a_sequence(c, b):
    steps = b.get("actions")
    if not isinstance(steps, list) or not steps:
        raise BadRequest("'actions' must be a non-empty list")
    if len(steps) > MAX_SEQUENCE:
        raise BadRequest(f"at most {MAX_SEQUENCE} actions per sequence")
    plan, total_sleep = [], 0
    for i, step in enumerate(steps):  # validate names before doing anything
        if not isinstance(step, dict) or not isinstance(step.get("action"), str):
            raise BadRequest(f"actions[{i}] needs an 'action' name")
        name = step["action"]
        if name == "sleep":
            ms = _num(step, "ms", lo=0, hi=10000)
            total_sleep += ms
        elif name not in ACTIONS:
            raise BadRequest(f"actions[{i}]: unknown action {name!r}")
        plan.append((name, step))
    if total_sleep > MAX_SEQUENCE_SLEEP_MS:
        raise BadRequest(f"total sleep exceeds {MAX_SEQUENCE_SLEEP_MS} ms")
    done = 0
    with c.lock:
        try:
            for name, step in plan:
                if name == "sleep":
                    time.sleep(step["ms"] / 1000)
                else:
                    ACTIONS[name](c, step)
                done += 1
        except (BadRequest, ValueError, HidUnavailable) as e:
            c.release_all()  # never leave keys or buttons stuck mid-sequence
            raise type(e)(f"actions[{done}] ({plan[done][0]}): {e}") from e
    return {"completed": done}


ACTIONS_WITH_SEQUENCE = dict(ACTIONS, sequence=a_sequence)


# ---------------- HTTP ----------------


def udc_state():
    states = {}
    for path in glob.glob("/sys/class/udc/*/state"):
        try:
            with open(path) as f:
                states[path.split("/")[4]] = f.read().strip()
        except OSError:
            pass
    return states


class Handler(BaseHTTPRequestHandler):
    server_version = "pihid/1.0"
    protocol_version = "HTTP/1.1"

    # set by make_server
    controller = None
    token = ""
    allow = None

    def log_message(self, fmt, *args):  # route http.server logs to our logger
        log.debug("%s %s", self.client_address[0], fmt % args)

    def _send(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self):
        if self.allow is not None:
            ip = ipaddress.ip_address(self.client_address[0])
            if not any(ip in net for net in self.allow):
                return False
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return False
        return hmac.compare_digest(header[7:].strip().encode(), self.token.encode())

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise BadRequest("invalid Content-Length")
        if length > MAX_BODY:
            raise BadRequest("request body too large")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError as e:
            raise BadRequest(f"invalid JSON: {e.msg}")
        if not isinstance(body, dict):
            raise BadRequest("body must be a JSON object")
        return body

    def _route(self, method):
        path = self.path.split("?", 1)[0].strip("/")
        if not self._authorized():
            # Drain the body so the connection stays usable.
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                if 0 < n <= MAX_BODY:
                    self.rfile.read(n)
            except ValueError:
                pass
            log.warning("rejected %s %s from %s", method, path, self.client_address[0])
            return self._send(401, {"ok": False, "error": "unauthorized"})
        c = self.controller
        try:
            if method == "GET" and path in ("health", "status"):
                return self._send(
                    200,
                    {"ok": True, "protocol": PROTOCOL_VERSION, "usb": udc_state(), **c.status()},
                )
            if method == "GET" and path == "keys":
                return self._send(200, {"ok": True, **keymap.all_key_names()})
            if method != "POST" or path not in ACTIONS_WITH_SEQUENCE:
                return self._send(404, {"ok": False, "error": f"no route {method} /{path}"})
            body = self._body()
            started = time.monotonic()
            result = ACTIONS_WITH_SEQUENCE[path](c, body)
            ms = round((time.monotonic() - started) * 1000)
            log.info("%s %s %s (%d ms)", self.client_address[0], path, _summary(path, body), ms)
            return self._send(200, {"ok": True, "ms": ms, **result})
        except HidUnavailable as e:
            log.warning("%s: %s", path, e)
            return self._send(503, {"ok": False, "error": str(e)})
        except ValueError as e:  # includes BadRequest and keymap errors
            return self._send(400, {"ok": False, "error": str(e)})
        except Exception as e:
            log.exception("unexpected error on %s", path)
            return self._send(500, {"ok": False, "error": f"internal error: {e}"})

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")


def _summary(path, body):
    """Audit-log line. Never logs typed text, only its length."""
    if path == "keyboard/type":
        return f"len={len(body.get('text', ''))}"
    if path == "sequence":
        return f"steps={len(body.get('actions', []))}"
    return " ".join(f"{k}={v}" for k, v in body.items() if k != "text")


def load_password(path):
    """Read the API password set at install time. Refuses to run without one."""
    try:
        with open(path) as f:
            password = f.read().strip()
    except FileNotFoundError:
        raise SystemExit(f"no password file at {path}: run install.sh, which asks for one")
    problem = password_problem(password)
    if problem:
        raise SystemExit(f"password in {path}: {problem}. Set a new one with install.sh")
    return password


def password_problem(password):
    """Why the API password can't be used, or None. It travels in an HTTP header
    (latin-1 in Python's http.client) and both ends strip surrounding spaces, so:
    printable ASCII only. The Mac side (aikvm.shell_env) applies the same rule."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"shorter than {MIN_PASSWORD_LENGTH} characters"
    if any(not " " <= c <= "~" for c in password):
        return "only printable ASCII characters are allowed"
    return None


def make_server(controller, token, host="0.0.0.0", port=8080, allow=None):
    problem = password_problem(token)
    if problem:
        raise RuntimeError(f"password: {problem}")
    handler = type(
        "BoundHandler", (Handler,), {"controller": controller, "token": token, "allow": allow}
    )
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    return srv


def main():
    logging.basicConfig(
        level=os.environ.get("PIHID_LOG", "INFO"),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )
    token = load_password(os.environ.get("PIHID_PASSWORD_FILE", "/etc/pihid/password"))
    devices = load_devices(os.environ.get("PIHID_DEVICES", "/run/pihid/devices.json"))
    allow = None
    if os.environ.get("PIHID_ALLOW", "").strip():
        allow = [
            ipaddress.ip_network(a.strip(), strict=False)
            for a in os.environ["PIHID_ALLOW"].split(",")
            if a.strip()
        ]
    controller = Controller(
        devices, key_delay=float(os.environ.get("PIHID_KEY_DELAY_MS", "8")) / 1000
    )
    host = os.environ.get("PIHID_HOST", "0.0.0.0")
    port = int(os.environ.get("PIHID_PORT", "8080"))
    srv = make_server(controller, token, host, port, allow)
    log.info("listening on %s:%d, devices %s", host, port, devices)
    try:
        srv.serve_forever()
    finally:
        controller.release_all()


if __name__ == "__main__":
    main()
