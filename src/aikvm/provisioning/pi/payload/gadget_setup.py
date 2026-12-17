#!/usr/bin/env python3
"""Create or remove the USB HID gadget (keyboard + 2 mice + media keys).

Run as root on the Pi:  gadget_setup.py up | down | status
Requires dtoverlay=dwc2,dr_mode=peripheral and the libcomposite module.
Writes /run/pihid/devices.json mapping each function to its /dev/hidgN.
"""

import glob
import json
import os
import subprocess
import sys

from hid import FUNCTIONS

GADGET = "/sys/kernel/config/usb_gadget/pihid"
DEVICE_MAP = os.environ.get("PIHID_DEVICES", "/run/pihid/devices.json")


def _write(path, value):
    mode = "wb" if isinstance(value, bytes) else "w"
    with open(path, mode) as f:
        f.write(value)


def _read(path):
    with open(path) as f:
        return f.read().strip()


def down():
    if not os.path.isdir(GADGET):
        return
    udc = os.path.join(GADGET, "UDC")
    if _read(udc):
        _write(udc, "\n")
    for link in glob.glob(os.path.join(GADGET, "configs/c.1/hid.*")):
        os.remove(link)
    for d in ["configs/c.1/strings/0x409", "configs/c.1"]:
        p = os.path.join(GADGET, d)
        if os.path.isdir(p):
            os.rmdir(p)
    for f in glob.glob(os.path.join(GADGET, "functions/hid.*")):
        os.rmdir(f)
    s = os.path.join(GADGET, "strings/0x409")
    if os.path.isdir(s):
        os.rmdir(s)
    os.rmdir(GADGET)
    if os.path.exists(DEVICE_MAP):
        os.remove(DEVICE_MAP)


def up():
    subprocess.run(["modprobe", "libcomposite"], check=True)
    down()  # start clean so re-running is safe

    os.makedirs(GADGET)
    g = lambda *p: os.path.join(GADGET, *p)
    _write(g("idVendor"), "0x1d6b")  # Linux Foundation
    _write(g("idProduct"), "0x0104")  # Multifunction Composite Gadget
    _write(g("bcdDevice"), "0x0100")
    _write(g("bcdUSB"), "0x0200")

    os.makedirs(g("strings/0x409"))
    serial = "pihid0001"
    try:
        serial = _read("/sys/firmware/devicetree/base/serial-number").strip("\x00")[-16:]
    except OSError:
        pass
    _write(g("strings/0x409/serialnumber"), serial)
    _write(g("strings/0x409/manufacturer"), "pi-hid-bridge")
    _write(g("strings/0x409/product"), "Pi HID Bridge")

    os.makedirs(g("configs/c.1/strings/0x409"))
    _write(g("configs/c.1/strings/0x409/configuration"), "Keyboard + Mouse")
    _write(g("configs/c.1/MaxPower"), "250")

    for name, (subclass, protocol, length, desc) in FUNCTIONS.items():
        f = g("functions", f"hid.{name}")
        os.makedirs(f)
        _write(os.path.join(f, "subclass"), str(subclass))
        _write(os.path.join(f, "protocol"), str(protocol))
        _write(os.path.join(f, "report_length"), str(length))
        _write(os.path.join(f, "report_desc"), desc)
        os.symlink(f, g("configs/c.1", f"hid.{name}"))

    udcs = os.listdir("/sys/class/udc")
    if not udcs:
        sys.exit(
            "no USB device controller found: is dtoverlay=dwc2,dr_mode=peripheral "
            "in /boot/firmware/config.txt, and did you reboot?"
        )
    _write(g("UDC"), udcs[0])

    # Map each function to its /dev/hidgN via the char device major:minor.
    by_devnum = {}
    for sysdev in glob.glob("/sys/class/hidg/hidg*"):
        by_devnum[_read(os.path.join(sysdev, "dev"))] = "/dev/" + os.path.basename(sysdev)
    devices = {}
    for name in FUNCTIONS:
        devnum = _read(g("functions", f"hid.{name}", "dev"))
        if devnum not in by_devnum:
            sys.exit(f"could not find the /dev node for hid.{name} ({devnum})")
        devices[name] = by_devnum[devnum]

    os.makedirs(os.path.dirname(DEVICE_MAP), exist_ok=True)
    _write(DEVICE_MAP, json.dumps(devices, indent=2) + "\n")
    os.chmod(DEVICE_MAP, 0o644)
    print(json.dumps({"udc": udcs[0], "devices": devices}))


def status():
    if not os.path.isdir(GADGET):
        print("gadget: not configured")
        return
    udc = _read(os.path.join(GADGET, "UDC")) or "(not bound)"
    state = "unknown"
    if udc != "(not bound)":
        try:
            state = _read(f"/sys/class/udc/{udc}/state")
        except OSError:
            pass
    print(f"gadget: configured, udc: {udc}, link state: {state}")
    if os.path.exists(DEVICE_MAP):
        print(_read(DEVICE_MAP))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    {"up": up, "down": down, "status": status}.get(
        cmd, lambda: sys.exit("usage: gadget_setup.py up|down|status")
    )()
