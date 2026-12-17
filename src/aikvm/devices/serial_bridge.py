"""SerialBridgeDevice: the hid-bridge protocol over a USB serial port (JSON lines).

UNTESTED ON REAL HARDWARE. It is checked only against a fake firmware on a
pseudo-terminal (tests/test_device_contract.py). No board firmware exists yet.

For boards such as an ESP32-S3 or a Raspberry Pi Pico (RP2040) plugged into the
Mac with a USB cable: the Mac sees a serial port (USB-CDC, /dev/cu.usbmodem*),
and the board acts as a USB keyboard/mouse on its other USB port (or on the
same native USB port as a composite device). Framing (docs/device-protocol.md):

  Mac -> device   one JSON object per line ("\\n"-terminated, UTF-8)
                  {"id": 1, "op": "mouse/move", "body": {...}}
  device -> Mac   one JSON object per line
                  {"id": 1, "status": 200, "body": {"ok": true, ...}}

The first request is {"id": N, "op": "hello", "password": "...", "protocol": 1};
until it succeeds every other op gets status 401. Lines that aren't JSON, or carry
another id, are ignored (so a board's debug prints don't break anything).

Standard library only: os.open + termios, no pyserial.
"""

import json
import os
import select
import termios
import threading
import time
import tty

from aikvm import shell_env
from aikvm.devices.base import Capabilities, DeviceError, NoCredentials
from aikvm.devices.bridge import PROTOCOL_VERSION, BridgeDevice, BridgeError, Transport

MAX_LINE = 1 << 20


class SerialTransport(Transport):
    def __init__(self, port, password, timeout=10, baud=115200):
        self.port = port
        self.address = port
        self.password = password or ""
        self.timeout = timeout
        self.baud = baud
        self.info = {}  # the hello reply: protocol, device, capabilities
        self._fd = None
        self._buf = b""
        self._next_id = 1
        self._lock = threading.RLock()

    # ---------------- port

    def _open(self):
        if self._fd is not None:
            return
        fd = os.open(self.port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            tty.setraw(fd, termios.TCSANOW)  # TCSAFLUSH would wait for a stuck device
            attrs = termios.tcgetattr(fd)
            speed = getattr(termios, f"B{self.baud}", termios.B115200)
            attrs[4] = attrs[5] = speed  # USB-CDC ignores it; real UARTs don't
            attrs[2] |= termios.CLOCAL | termios.CREAD
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            termios.tcflush(fd, termios.TCIFLUSH)
        except (OSError, termios.error):
            os.close(fd)
            raise
        self._fd, self._buf = fd, b""

    def close(self):
        with self._lock:
            if self._fd is not None:
                try:
                    try:  # drop unsent output, or close() waits for a stuck device
                        termios.tcflush(self._fd, termios.TCIOFLUSH)
                    except (OSError, termios.error):
                        pass
                    os.close(self._fd)
                finally:
                    self._fd = None
                    self.info = {}

    def _write_line(self, obj):
        data = (json.dumps(obj, separators=(",", ":")) + "\n").encode()
        deadline = time.monotonic() + self.timeout
        while data:
            try:
                n = os.write(self._fd, data)
                data = data[n:]
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{self.port}: write timed out") from None
                select.select([], [self._fd], [], 0.05)

    def _read_reply(self, req_id):
        deadline = time.monotonic() + self.timeout
        while True:
            while b"\n" in self._buf:
                line, self._buf = self._buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue  # debug output from the board
                if isinstance(msg, dict) and msg.get("id") == req_id:
                    return msg
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"{self.port}: no reply within {self.timeout} s")
            r, _, _ = select.select([self._fd], [], [], min(left, 0.1))
            if r:
                try:
                    chunk = os.read(self._fd, 4096)
                except BlockingIOError:
                    continue
                if not chunk:
                    raise ConnectionError(f"{self.port}: the device closed the port")
                self._buf += chunk
                if len(self._buf) > MAX_LINE:
                    raise ConnectionError(f"{self.port}: reply line too long")

    def _exchange(self, msg):
        req_id = self._next_id
        self._next_id += 1
        self._write_line({"id": req_id, **msg})
        reply = self._read_reply(req_id)
        status = reply.get("status", 500)
        body = reply.get("body") or {}
        if status != 200:
            raise BridgeError(status, body.get("error", "error"))
        return body

    def _hello(self, password):
        return self._exchange({"op": "hello", "password": password, "protocol": PROTOCOL_VERSION})

    def _ensure_session(self):
        if not self.password:
            raise NoCredentials(
                "no password: AIKVM_PI_PASSWORD is not set and ~/.zshrc has "
                "no ai-kvm block (run: aikvm setup password)"
            )
        problem = shell_env.password_problem(self.password)
        if problem:
            raise NoCredentials(f"the saved password can't be used ({problem})")
        if self._fd is None:
            self._open()
            try:
                info = self._hello(self.password)
            except BaseException:
                self.close()
                raise
            if info.get("protocol") != PROTOCOL_VERSION:
                self.close()
                raise DeviceError(
                    f"{self.port} speaks protocol {info.get('protocol')!r}, "
                    f"this Mac speaks {PROTOCOL_VERSION}"
                )
            self.info = info

    # ---------------- Transport

    def call(self, op, body=None):
        with self._lock:
            self._ensure_session()
            try:
                msg = {"op": op} if body is None else {"op": op, "body": body}
                reply = self._exchange(msg)
            except BridgeError:
                raise
            except OSError:
                self.close()  # reopen and say hello again next time
                raise
            if op == "health" and "capabilities" not in reply and "capabilities" in self.info:
                reply = {**reply, "capabilities": self.info["capabilities"]}
            return reply

    def check_wrong_password_rejected(self):
        with self._lock:
            self._ensure_session()
            try:
                self._hello("x" * 32)
            except BridgeError as e:
                if e.status != 401:
                    raise
            else:
                raise AssertionError("the device accepted a wrong password")
            finally:
                self.close()  # the session is reset; log in again next call


class SerialBridgeDevice(BridgeDevice):
    type_name = "serial-bridge"
    # Conservative until the board says otherwise in its hello reply.
    default_capabilities = Capabilities(max_batch=100)

    def __init__(self, port, password, timeout=10, capabilities=None, type_name=None):
        super().__init__(SerialTransport(port, password, timeout), capabilities, type_name)
