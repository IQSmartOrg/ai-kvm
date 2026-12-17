# pi-hid-bridge (Raspberry Pi 4B input device)

The `pi-http` device type. A Raspberry Pi 4B appears to the target computer as a
USB keyboard, mouse and media-key device, and serves the
[hid-bridge protocol](device-protocol.md) over HTTP so the Mac can send input.
Python standard library only, so there is nothing to `pip install` on the Pi.

```
Mac (aikvm + MCP server) --HTTP/Wi-Fi--> Pi 4B --USB-C (HID gadget)--> target computer
```

The code that runs on the Pi lives in
[`src/aikvm/provisioning/pi/payload/`](../src/aikvm/provisioning/pi/payload/)
(plain files, run with the Pi's system `python3`). `aikvm setup sd` copies it
onto the SD card and the Pi installs it on first boot.

## Hardware

- Gadget mode works **only on the Pi 4B's USB-C port**, and that port is also
  its power input. Most computer USB ports can't supply the Pi 4B's 3 A, so use a
  **USB-C power/data splitter**: power from a Pi PSU, data to the target.
- Connect the splitter's data side to a USB port on the target computer.
- Use only on computers you're explicitly authorized to automate.

## Install

**Normally you don't install by hand:** `aikvm setup` (or `aikvm setup sd`)
flashes the SD card and puts the payload on it. See the [main README](../README.md).

To install or reinstall manually on a running Pi:

```bash
# from the repo on the Mac
scp -r src/aikvm/provisioning/pi/payload <user>@<pi-host>.local:~/pihid
# on the Pi: asks for the API password (required)
cd ~/pihid && sudo ./install.sh
sudo reboot        # only if it says so (first time gadget mode is enabled)
```

Settings live in `/etc/pihid/env`, e.g. `PIHID_ALLOW=192.168.1.20/32` to accept
only your Mac. Then `sudo systemctl restart pihid-server`.

Useful on the Pi (or from the Mac with `aikvm pi ssh` / `aikvm pi logs`):

```bash
sudo python3 /opt/pihid/gadget_setup.py status   # link state: configured = target sees it
journalctl -u pihid-server -f                    # audit log of every action
sudo cat /var/log/ai-kvm-install.log             # first-boot install output
```

## Test

On the Mac, no hardware needed (fake HID device files, exact report bytes):

```bash
uv run python -m unittest discover -s tests -p "test_pi_*.py"
```

Against the real Pi once it is plugged into the target:

```bash
aikvm smoke     # moves the pointer and presses shift only; no clicks, no typing
aikvm doctor    # reachable? password accepted? USB link "configured"?
```

## Devices

| Function    | Report                           | Used for                               |
| ----------- | -------------------------------- | -------------------------------------- |
| `keyboard`  | 8 B boot keyboard                | all keys, modifiers, F1–F24, keypad    |
| `mouse_abs` | buttons, X/Y 0–32767, wheel, pan | move/click/drag at exact coordinates   |
| `mouse_rel` | buttons, dx, dy, wheel, pan      | click in place, scroll, relative moves |
| `consumer`  | 16-bit usage                     | volume, mute, play/pause, brightness … |

Absolute positioning means a click at (x, y) lands there regardless of pointer
acceleration.

## API

See [device-protocol.md](device-protocol.md) for the commands, errors and
versioning. `GET /health` reports `"protocol": 1`.

## Authentication

One shared API password, **chosen by you at setup**. There is no default and
nothing is hard-coded: the server will not start without one.

- **Set:** `aikvm setup` or `install.sh` asks for it (min 12 characters,
  printable ASCII, no spaces at the ends; typed twice, hidden). It is stored on
  the Pi in `/etc/pihid/password`, readable only by root and the service. When
  it arrives through the SD card, the first-boot install deletes the copy from
  the boot partition.
- **Used:** every request sends `Authorization: Bearer <password>`. On the Mac,
  `aikvm` reads `AIKVM_PI_PASSWORD` from the environment, else from the ai-kvm
  block in `~/.zshrc` (`aikvm setup password` writes it).
- **Checked:** constant-time comparison. Missing or wrong → `401`, nothing
  reaches the target, and the attempt is logged.
- **Change it:** on the Pi, `sudo ./install.sh` again (it asks for a new one),
  or write the new password to `/etc/pihid/password` and
  `sudo systemctl restart pihid-server`; then `aikvm setup password` on the Mac.
- **Check a password file without installing:**
  `./install.sh --check-only --password-file FILE`.

## Security

- Shared password set at install (never in the code), compared in constant time.
- Optional client IP allowlist (`PIHID_ALLOW`).
- Server runs as an unprivileged `pihid` user. Only the gadget setup runs as root.
- Audit log in journald. Typed text is logged only as a length, never its content.
- Plain HTTP: keep the Pi on a trusted network, or put it behind a VPN.
