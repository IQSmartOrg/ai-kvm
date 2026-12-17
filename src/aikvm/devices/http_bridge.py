"""HttpBridgeDevice: the hid-bridge protocol over HTTP (standard library only).

Each command is one HTTP request with `Authorization: Bearer <password>`:
queries ("health", "keys") are GET /<op>, everything else is POST /<op> with a
JSON body. This is what pi-hid-bridge serves on the Raspberry Pi; an ESP32-S3
or Pico W on Wi-Fi serving the same API would use this backend unchanged.
"""

import json
import urllib.error
import urllib.request

from aikvm import shell_env
from aikvm.devices.base import NoCredentials
from aikvm.devices.bridge import QUERIES, BridgeDevice, BridgeError, Transport


class HttpTransport(Transport):
    def __init__(self, url, password, timeout=30):
        self.url = url.rstrip("/")
        self.address = self.url
        self.password = password or ""
        self.timeout = timeout

    def _request(self, op, body, password):
        if not password:
            raise NoCredentials(
                "no password: AIKVM_PI_PASSWORD is not set and ~/.zshrc has "
                "no ai-kvm block (run: aikvm setup password)"
            )
        problem = shell_env.password_problem(password)
        if problem:
            raise NoCredentials(
                f"the saved password can't be used ({problem}); run: aikvm setup password"
            )
        method = "GET" if op in QUERIES else "POST"
        data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
        req = urllib.request.Request(
            f"{self.url}/{op}",
            data=data,
            method=method,
            headers={"Authorization": f"Bearer {password}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read()).get("error", e.reason)
            except ValueError:
                msg = e.reason
            raise BridgeError(e.code, msg) from None

    def call(self, op, body=None):
        return self._request(op, body, self.password)

    def check_wrong_password_rejected(self):
        try:
            self._request("health", None, "x" * 32)
        except BridgeError as e:
            if e.status == 401:
                return
            raise
        raise AssertionError("the device accepted a wrong password")


class HttpBridgeDevice(BridgeDevice):
    type_name = "http-bridge"

    def __init__(self, url, password, timeout=30, capabilities=None, type_name=None):
        super().__init__(HttpTransport(url, password, timeout), capabilities, type_name)

    def profile_aliases(self):
        # Keyboard profiles used to be keyed by the bare URL.
        return (self.address,)
