# hid-bridge device protocol (version 1)

The protocol between the Mac (`aikvm`) and an input device that acts as a USB
keyboard and mouse for the target computer. It is what
[pi-hid-bridge](pi-hid-bridge.md) serves on the Raspberry Pi today. Another board,
such as an ESP32-S3 or a Raspberry Pi Pico (RP2040), can implement the same
commands and reuse the Mac side unchanged:

| Device                               | Transport                    | `config.json` `device.type` | Mac backend                         |
| ------------------------------------ | ---------------------------- | --------------------------- | ----------------------------------- |
| Raspberry Pi 4B (pi-hid-bridge)      | HTTP over Wi-Fi / Ethernet   | `pi-http` (default)         | `HttpBridgeDevice`                  |
| Any board serving this API over HTTP | HTTP (e.g. ESP32-S3, Pico W) | `http-bridge`               | `HttpBridgeDevice`                  |
| Any board on a USB serial port       | JSON lines over USB-CDC      | `serial-bridge`             | `SerialBridgeDevice` (**untested**) |

Three things are kept apart:

- **Protocol** (this document): which commands exist and what they mean.
- **Transport**: how a command travels (HTTP, or JSON lines over serial).
- **Provisioning**: how the device is set up (Pi: SD card + cloud-init, see
  `aikvm setup sd`; boards: flashing firmware, not implemented yet).

## Model

- **The device stores nothing about the target.** No screen size, no keyboard
  layout, no OS.
- **Keys are physical key positions with US names**, joined with `+`:
  `a`, `shift+2`, `ralt+4`, `nonus_hash`, `ctrl+alt+delete`, `f5`, `volumeup`.
  Which character a key produces is decided by the target's layout; the Mac
  works that out (`layouts.py`) and only sends positions. The full vocabulary is
  `GET keys` / `aikvm.keys` (defined once, in `keymap.py`).
- **Coordinates** `x, y` are pixels in a frame (normally the screenshot the AI
  saw) and always come with that frame's `width, height`. The device maps them
  to its absolute pointer range (pi-hid-bridge: 0..32767 on both axes).

## Commands

Each command has a name (`op`) and a JSON object body. Replies are JSON objects
with `"ok": true` on success.

| op                    | body                                                                        | reply extras    |
| --------------------- | --------------------------------------------------------------------------- | --------------- |
| `health`              | (none)                                                                      | see below       |
| `keys`                | (none)                                                                      | key name lists  |
| `mouse/move`          | `x, y, width, height`                                                       |                 |
| `mouse/move_relative` | `dx, dy` (-10000..10000)                                                    |                 |
| `mouse/click`         | `[x, y, width, height] [, button=left] [, count=1..3] [, interval_ms]`      |                 |
| `mouse/down`          | `[button] [, x, y, width, height]`                                          |                 |
| `mouse/up`            | `[button]`                                                                  |                 |
| `mouse/scroll`        | `dy` (+ is up) and/or `dx` (+ is right), notches `[, x, y, width, height]`  |                 |
| `mouse/drag`          | `x1, y1, x2, y2, width, height [, button, steps, duration_ms]`              |                 |
| `keyboard/press`      | `keys` (a combo) `[, repeat=1..100] [, hold_ms]`                            |                 |
| `keyboard/down`       | `keys` (hold)                                                               |                 |
| `keyboard/up`         | `keys` (release)                                                            |                 |
| `keyboard/type`       | `text [, delay_ms]` (US layout only; the Mac types via `sequence` instead)  | `typed`         |
| `release_all`         | `{}`                                                                        | `errors` if any |
| `sequence`            | `actions: [{"action": "<op>", ...body}, {"action": "sleep", "ms": 100}, …]` | `completed`     |

Buttons: `left right middle back forward`.

`sequence` is validated in full before anything runs (at most 500 actions,
60 s of sleeps in total). If a step fails, the device releases every key and
button so nothing stays stuck.

`health` reply:

```json
{
  "ok": true,
  "protocol": 1,
  "usb": { "fe980000.usb": "configured" },
  "devices": { "keyboard": { "path": "/dev/hidg0", "writable": true } },
  "held": { "modifiers": 0, "keys": [] },
  "capabilities": { "absolute_pointer": true }
}
```

- `protocol`: this document's version. Added in version 1; a reply without it is
  treated as version 1.
- `usb`: USB device controller state. `"configured"` means the target computer
  has enumerated the device. Boards without such a signal leave it out and send
  `"capabilities": {"host_connection_signal": false}`.
- `capabilities` (optional): overrides the Mac's defaults. Fields:
  `absolute_pointer`, `relative_pointer`, `media_keys` (booleans),
  `max_keys_per_report` (default 6), `host_connection_signal` (boolean),
  `max_batch` (actions per `sequence` the Mac sends; default 450, serial 100).
  The Mac refuses calls that need a missing capability with a clear error
  (for example, no click at x/y without an absolute pointer).

## Errors

| status | meaning                                                            | Mac exception       |
| ------ | ------------------------------------------------------------------ | ------------------- |
| 400    | bad input: unknown key, point outside the frame, bad field         | `ValueError`        |
| 401    | missing or wrong password (also: client IP not in `PIHID_ALLOW`)   | `DeviceAuthError`   |
| 404    | unknown command                                                    | `DeviceError`       |
| 503    | the target isn't reading input (unplugged, asleep, not enumerated) | `DeviceUnavailable` |
| 500    | internal error                                                     | `DeviceError`       |

Error bodies are `{"ok": false, "error": "<readable message>"}`.

## Authentication

One shared password, chosen by the user at setup: at least 12 characters,
**printable ASCII only** (0x20–0x7E, it travels in an HTTP header), no spaces at
the start or end. It is compared in constant time. Nothing reaches the target
without it.

## Transport 1: HTTP

- `health` and `keys` are `GET /<op>`; every other command is `POST /<op>` with
  the JSON body.
- Every request carries `Authorization: Bearer <password>`.
- The error status is the HTTP status.

## Transport 2: serial (JSON lines)

For a board plugged into the Mac by USB that shows up as a serial port
(USB-CDC, `/dev/cu.usbmodem*`), with its HID side on its other USB port or as
part of the same composite device. Baud rate 115200 (USB-CDC ignores it).

Framing: one JSON object per line, `\n`-terminated, UTF-8, at most 1 MiB.

```
Mac -> device   {"id": 1, "op": "hello", "password": "...", "protocol": 1}
device -> Mac   {"id": 1, "status": 200, "body": {"ok": true, "protocol": 1,
                 "device": "esp32s3-hid 0.1", "capabilities": {...}}}
Mac -> device   {"id": 2, "op": "mouse/move", "body": {"x": 10, "y": 20, "width": 1280, "height": 800}}
device -> Mac   {"id": 2, "status": 200, "body": {"ok": true}}
```

- `id` is chosen by the Mac and echoed in the reply. The Mac sends one request
  at a time and waits for its reply (default timeout 10 s).
- The first request must be `hello` with the password. Until a `hello`
  succeeds, every other request gets `status: 401`. A failed `hello` ends the
  session (the device must require a new `hello`).
- `status` uses the same codes as HTTP. `body` is the same object the HTTP
  transport returns.
- Lines that aren't JSON, or carry another `id`, are ignored by the Mac, so a
  board's debug prints don't break the session.
- `capabilities` in the `hello` reply apply to the whole session.
- If the reply `protocol` differs from the Mac's, the Mac closes the port.

Status: the Mac side (`aikvm/devices/serial_bridge.py`) is implemented with the
standard library only and tested against a fake firmware on a pseudo-terminal
(`tests/helpers.py: FakeFirmware`, which runs pi-hid-bridge's own command
handlers). **It has not been run against real hardware, and no board firmware
exists yet.** `aikvm doctor` flags `serial-bridge` as untested.

## Versioning

`protocol` is an integer, incremented on incompatible changes. Adding optional
fields or commands doesn't change it. The Mac refuses a serial device with a
different version; over HTTP it reports the version in `get_device_status`.
