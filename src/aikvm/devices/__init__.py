"""Input device backends and the registry that picks one from config.json.

    config.json  {"device": {"type": "pi-http", "host": "aikvm.local", "user": "me",
                             "url": "http://aikvm.local:8080"}}

A device TYPE combines a backend (how to talk to it) with a provisioning (how
it gets set up):

  type           backend                         provisioning
  pi-http        HttpBridgeDevice (HTTP)         pi: SD card + cloud-init (default)
  http-bridge    HttpBridgeDevice (HTTP)         manual (e.g. an ESP32-S3 / Pico W on Wi-Fi)
  serial-bridge  SerialBridgeDevice (USB serial) manual; UNTESTED on real hardware
  fake           FakeDevice (in memory)          none

Settings and secrets: the bridge password always comes from AIKVM_PI_PASSWORD
(environment, else the ai-kvm block in ~/.zshrc); the HTTP URL from AIKVM_PI_URL,
else config.json "url"/"host". The serial port comes from config.json "port"
(or AIKVM_DEVICE_PORT).

To add a type: implement aikvm.devices.base.InputDevice (or a bridge Transport),
then register(DeviceType(...)) here, and run tests/test_device_contract.py on it.
"""

import dataclasses
import os
from collections.abc import Callable

from aikvm import config, shell_env
from aikvm.devices.base import (  # noqa: F401
    Capabilities,
    DeviceAuthError,
    DeviceError,
    DeviceStatus,
    DeviceUnavailable,
    InputDevice,
    NoCredentials,
    NotSupported,
)
from aikvm.provisioning.base import ManualProvisioning

DEFAULT_TYPE = "pi-http"


@dataclasses.dataclass
class DeviceType:
    name: str
    description: str
    make: Callable  # (settings: dict, timeout: float) -> InputDevice
    provisioning: Callable  # () -> Provisioning
    uses_password: bool = True
    untested: bool = False  # never run against real hardware


def bridge_password():
    return shell_env.get("AIKVM_PI_PASSWORD")


def http_url(settings):
    return (
        shell_env.get("AIKVM_PI_URL")
        or settings.get("url")
        or config.url_for_host(settings.get("host") or config.DEFAULT_HOST)
    ).rstrip("/")


def _make_http(type_name):
    def make(settings, timeout):
        from aikvm.devices.http_bridge import HttpBridgeDevice

        return HttpBridgeDevice(http_url(settings), bridge_password(), timeout, type_name=type_name)

    return make


def _make_serial(settings, timeout):
    from aikvm.devices.serial_bridge import SerialBridgeDevice

    port = os.environ.get("AIKVM_DEVICE_PORT") or settings.get("port")
    if not port:
        raise DeviceError(
            'serial-bridge needs a "port" in config.json, e.g. '
            "/dev/cu.usbmodem1101 (ls /dev/cu.usbmodem*)"
        )
    return SerialBridgeDevice(port, bridge_password(), min(timeout, 30))


def _make_fake(settings, timeout):
    from aikvm.devices.fake import FakeDevice

    return FakeDevice(settings.get("name", "fake"))


def _pi():
    from aikvm.provisioning.pi import PiProvisioning

    return PiProvisioning()


TYPES = {}


def register(device_type):
    TYPES[device_type.name] = device_type
    return device_type


register(
    DeviceType(
        "pi-http", "Raspberry Pi 4B running pi-hid-bridge, over HTTP", _make_http("pi-http"), _pi
    )
)
register(
    DeviceType(
        "http-bridge",
        "any board serving the hid-bridge protocol over HTTP",
        _make_http("http-bridge"),
        lambda: ManualProvisioning("an HTTP hid-bridge board"),
    )
)
register(
    DeviceType(
        "serial-bridge",
        "a board speaking the hid-bridge protocol over USB serial (JSON lines)",
        _make_serial,
        lambda: ManualProvisioning("a serial hid-bridge board"),
        untested=True,
    )
)
register(
    DeviceType(
        "fake",
        "in-memory fake (tests, dry runs)",
        _make_fake,
        lambda: ManualProvisioning("the fake device"),
        uses_password=False,
    )
)


def selected(cfg=None):
    """(DeviceType, settings) chosen by config.json (default pi-http)."""
    cfg = config.load() if cfg is None else cfg
    settings = dict(cfg.get("device") or {})
    name = settings.get("type") or DEFAULT_TYPE
    if name not in TYPES:
        raise DeviceError(f"unknown device type {name!r} in config.json; known: {', '.join(TYPES)}")
    return TYPES[name], settings


def from_config(cfg=None, timeout=60):
    """The input device selected by config.json."""
    dtype, settings = selected(cfg)
    return dtype.make(settings, timeout)
