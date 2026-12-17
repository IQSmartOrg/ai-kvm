"""Shared test helpers. Importing this module first also makes the test run safe:

* HOME and CLAUDE_CONFIG_DIR point to a temporary folder, so no test can read
  or write the real ~/.zshrc, ~/.claude*, ~/.config/ai-kvm or caches;
* AIKVM_* / PIHID_* variables from the developer's shell are removed;
* the Pi payload folder (stdlib-only code that runs on the Pi) is put on
  sys.path, so `import hid`, `import keymap`, `import server` load the Pi code.
"""

import json
import logging
import os
import select
import socket
import struct
import sys
import tempfile
import threading
import zlib

SAFE_HOME = tempfile.mkdtemp(prefix="aikvm-test-home-")
os.environ["HOME"] = SAFE_HOME
os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(SAFE_HOME, ".claude")
for _k in list(os.environ):
    if _k.startswith(("AIKVM_", "PIHID_")) and not _k.startswith("AIKVM_TEST_"):
        del os.environ[_k]

if not os.environ.get("AIKVM_TEST_LOGS"):
    logging.disable(logging.CRITICAL)  # the servers' audit logs would drown the results

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)
PAYLOAD = os.path.join(SRC, "aikvm", "provisioning", "pi", "payload")
if PAYLOAD not in sys.path:
    sys.path.insert(0, PAYLOAD)

import hid  # noqa: E402  (the Pi's hid.py)

LENGTHS = {name: spec[2] for name, spec in hid.FUNCTIONS.items()}


class FakeDevices:
    """Regular files standing in for the four HID gadget devices."""

    def __init__(self):
        self.dir = tempfile.TemporaryDirectory()
        self.paths = {n: os.path.join(self.dir.name, f"{n}.bin") for n in hid.FUNCTIONS}
        for p in self.paths.values():
            open(p, "wb").close()
        self.offsets = {n: 0 for n in self.paths}

    def reports(self, name):
        """Reports written since the last clear()."""
        with open(self.paths[name], "rb") as f:
            f.seek(self.offsets[name])
            data = f.read()
        n = LENGTHS[name]
        assert len(data) % n == 0, f"{name}: {len(data)} bytes is not a multiple of {n}"
        return [data[i : i + n] for i in range(0, len(data), n)]

    def clear(self):
        # Don't truncate: the controller keeps the files open, like /dev/hidgN.
        for n, p in self.paths.items():
            self.offsets[n] = os.path.getsize(p) if os.path.exists(p) else 0

    def total(self):
        return sum(len(self.reports(n)) for n in self.paths)

    def write_map(self, path):
        with open(path, "w") as f:
            json.dump(self.paths, f)
        return path

    def cleanup(self):
        self.dir.cleanup()


def kb(report):
    """-> (modifiers, [keys])"""
    return report[0], [k for k in report[2:] if k]


def mabs(report):
    """-> (buttons, x, y, wheel, pan)"""
    return struct.unpack("<BHHbb", report)


def mrel(report):
    """-> (buttons, dx, dy, wheel, pan)"""
    return struct.unpack("<Bbbbb", report)


def consumer(report):
    return struct.unpack("<H", report)[0]


def input_report_bytes(desc):
    """Minimal HID descriptor parser: total size of Input items, in bytes.

    Checks the descriptor agrees with the report_length we tell the kernel.
    """
    i, size, count, bits = 0, 0, 0, 0
    while i < len(desc):
        prefix = desc[i]
        n = prefix & 0x03
        n = 4 if n == 3 else n
        tag = prefix & 0xFC
        val = int.from_bytes(desc[i + 1 : i + 1 + n], "little") if n else 0
        if tag == 0x74:  # Report Size
            size = val
        elif tag == 0x94:  # Report Count
            count = val
        elif tag == 0x80:  # Input
            bits += size * count
        i += 1 + n
    assert bits % 8 == 0, f"input report is {bits} bits, not whole bytes"
    return bits // 8


def collections_balanced(desc):
    i, depth = 0, 0
    while i < len(desc):
        prefix = desc[i]
        n = prefix & 0x03
        n = 4 if n == 3 else n
        if prefix & 0xFC == 0xA0:
            depth += 1
        elif prefix & 0xFC == 0xC0:
            depth -= 1
            if depth < 0:
                return False
        i += 1 + n
    return depth == 0


def make_png(width, height):
    raw = b"".join(b"\x00" + b"\x80\x80\x80" * width for _ in range(height))

    def chunk(kind, data):
        c = kind + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class LocalPi:
    """The real pi-hid-bridge HTTP server on localhost, with fake HID files."""

    def __init__(self, password):
        import server as pi_server  # the Pi's server.py

        self.dev = FakeDevices()
        self.controller = hid.Controller(self.dev.paths, key_delay=0)
        self.srv = pi_server.make_server(self.controller, password, "127.0.0.1", 0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.dev.cleanup()


class FakeFirmware:
    """A board speaking the serial framing (docs/device-protocol.md) on a pty.

    It runs the Pi's own command handlers against fake HID files, so the serial
    backend can be checked against exactly the same reports as the HTTP one.
    """

    def __init__(self, password, capabilities=None, noise=True):
        import server as pi_server

        self.pi = pi_server
        self.password = password
        self.capabilities = capabilities
        self.noise = noise
        self.dev = FakeDevices()
        self.controller = hid.Controller(self.dev.paths, key_delay=0)
        self.master, slave = os.openpty()
        self.port = os.ttyname(slave)
        self._slave = slave  # keep open so the pty stays alive
        self.authed = False
        self.requests = []
        self._stop = False
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _reply(self, req_id, status, body):
        line = json.dumps({"id": req_id, "status": status, "body": body}) + "\n"
        os.write(self.master, line.encode())

    def _handle(self, msg):
        rid, op, body = msg.get("id"), msg.get("op"), msg.get("body") or {}
        self.requests.append(op)
        if op == "hello":
            self.authed = msg.get("password") == self.password
            if not self.authed:
                return self._reply(rid, 401, {"ok": False, "error": "unauthorized"})
            info = {"ok": True, "protocol": 1, "device": "fake-firmware"}
            if self.capabilities is not None:
                info["capabilities"] = self.capabilities
            return self._reply(rid, 200, info)
        if not self.authed:
            return self._reply(rid, 401, {"ok": False, "error": "unauthorized"})
        try:
            if op == "health":
                return self._reply(
                    rid,
                    200,
                    {
                        "ok": True,
                        "protocol": 1,
                        "usb": {"fake-udc": "configured"},
                        **self.controller.status(),
                    },
                )
            if op == "keys":
                return self._reply(rid, 200, {"ok": True, **self.pi.keymap.all_key_names()})
            if op not in self.pi.ACTIONS_WITH_SEQUENCE:
                return self._reply(rid, 404, {"ok": False, "error": f"no op {op}"})
            result = self.pi.ACTIONS_WITH_SEQUENCE[op](self.controller, body)
            return self._reply(rid, 200, {"ok": True, **result})
        except hid.HidUnavailable as e:
            return self._reply(rid, 503, {"ok": False, "error": str(e)})
        except ValueError as e:
            return self._reply(rid, 400, {"ok": False, "error": str(e)})

    def _loop(self):
        buf = b""
        if self.noise:
            os.write(self.master, b"boot: fake firmware v0 (debug line, not JSON)\n")
        while not self._stop:
            r, _, _ = select.select([self.master], [], [], 0.05)
            if not r:
                continue
            try:
                chunk = os.read(self.master, 4096)
            except OSError:
                return
            if not chunk:
                return
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    self._handle(json.loads(line))
                except ValueError:
                    pass

    def close(self):
        self._stop = True
        self.thread.join(timeout=5)
        for fd in (self.master, self._slave):
            try:
                os.close(fd)
            except OSError:
                pass
        self.dev.cleanup()
