# ai-kvm

An AI-driven KVM (keyboard, video, mouse): an AI agent on a personal Mac sees and
operates a **separate, explicitly authorized** computer through hardware, not
software installed on that computer:

- **Eyes:** a USB video capture card feeds the target's display to the Mac.
- **Hands:** an input device (today a Raspberry Pi 4B) appears to the target as a
  USB keyboard and mouse.
- **Brain:** Claude Code on the Mac, connected through an MCP server.

```
                 ┌──────────────── Personal Mac ────────────────┐
                 │  Claude Code ── ai-kvm plugin                │
                 │        │ MCP (stdio)                         │
                 │  aikvm serve ── get_screen ─┐                │
                 │        │                    │                │
                 └────────┼────────────────────┼────────────────┘
          HTTP + password │                    │ USB video
                          ▼                    │
                 ┌─────────────────┐   ┌───────┴───────────┐
                 │ Raspberry Pi 4B │   │ USB capture card  │
                 │ pi-hid-bridge   │   └───────▲───────────┘
                 └────────┬────────┘           │ HDMI
                USB-C HID │ (keyboard/mouse)   │
                          ▼                    │
                 ┌─────────────────────────────┴─┐
                 │   Authorized target computer  │
                 └───────────────────────────────┘
```

The agent works in a loop: **observe** (screenshot), **reason**, **act** (one
input action), **verify** (fresh screenshot). Everything on the Mac is one
command, `aikvm`.

## Install

Requires macOS, [uv](https://docs.astral.sh/uv/) and ffmpeg:

```bash
brew install uv ffmpeg

# Latest release (a GitHub release tag)
uv tool install git+https://github.com/IQSmartOrg/ai-kvm@v0.2.0
# ...or from PyPI, once publishing there is switched on (see Releasing)
uv tool install ai-kvm

aikvm --help
uv tool upgrade ai-kvm             # later, to update
```

For development, install from a clone instead, so edits take effect immediately:
`git clone https://github.com/IQSmartOrg/ai-kvm.git && cd ai-kvm && uv tool install --editable .`

## First-time setup

Insert the microSD card, open **Terminal.app** (not an AI agent's shell: it asks
for your Mac password for `sudo`) and run:

```bash
aikvm setup
```

| Step          | What happens                                                                                                                                                                                                                                   |
| ------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Fresh start?  | only if a previous setup exists on this Mac (password in `~/.zshrc`, keyboard profiles): asks whether to start fresh. **Yes** erases the card _and_ deletes that setup, once you've confirmed the disk. **No** stops without changing anything |
| Settings      | hostname (default `aikvm`), Pi user, Wi-Fi name and country                                                                                                                                                                                    |
| Passwords     | Wi-Fi password, the Pi login password, and the **API password** (required: min 12 printable ASCII characters), all hidden                                                                                                                      |
| Pick the card | lists external disks; you **type the disk name** to confirm. Internal, partition, virtual and > 512 GB disks are always refused                                                                                                                |
| Flash         | erases the card, downloads Raspberry Pi OS Lite (64-bit), verifies its checksum, writes it (`sudo dd`, progress on one line)                                                                                                                   |
| Configure     | Wi-Fi, user, SSH key, USB gadget mode (cloud-init), and copies pi-hid-bridge onto the card; the Pi installs it on first boot                                                                                                                   |
| Password      | saves `AIKVM_PI_URL` and `AIKVM_PI_PASSWORD` to a marked block in `~/.zshrc` (`chmod 600`)                                                                                                                                                     |
| Claude Code   | installs the `ai-kvm` Claude Code plugin: the MCP server and the `/ai-kvm:setup` skill, for every folder                                                                                                                                       |

Before the first run, give Terminal **Full Disk Access** (System Settings →
Privacy & Security → Full Disk Access), then quit and reopen it. When the write
finishes, macOS may say _"The disk you inserted was not readable by this
computer"_: click **Ignore**, not Eject.

Each step also runs on its own: `aikvm setup sd`, `aikvm setup password`,
`aikvm setup claude`. All options: `aikvm setup --help`.

Then put the card in the Pi, connect its USB-C port to the target through a
power/data splitter, power it, and wait about 3 minutes. Connect the target's
HDMI to the capture card and the card to the Mac; set the target's display to
**Duplicate** (Windows: Win+P).

```bash
aikvm doctor     # checks everything, with a fix for each problem
aikvm smoke      # safe device test: moves the pointer, presses shift
```

## Daily use

Start `claude` in any folder. The ai-kvm tools are there. On first use with a
target computer the agent must run **`/ai-kvm:setup`**: it finds the target's OS
and keyboard layout, verifies typing in Notepad/TextEdit, and asks you when
unsure. Typing stays blocked until that's done. The agent treats text on the
target's screen as untrusted and confirms consequential actions with you. See
[docs/mcp-server.md](docs/mcp-server.md).

The device is only a mediator: it presses keys and moves the mouse exactly as
told, and stores nothing about the target. The agent decides everything else,
using the screen and the keyboard profile saved on the Mac.

## Command reference

| Command                                              | What it does                                                                                                       |
| ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| `aikvm setup`                                        | guided first-time setup: fresh-start check → device (Pi: SD card) → password → Claude Code                         |
| `aikvm setup sd` / `aikvm setup device`              | provision the input device only (`sd` = Raspberry Pi SD card; `--configure-only DIR` for a mounted boot partition) |
| `aikvm setup password`                               | save the device URL and API password to `~/.zshrc`                                                                 |
| `aikvm setup claude [--method plugin\|mcp]`          | install the Claude Code integration (plugin; falls back to `claude mcp add` + skill copy)                          |
| `aikvm doctor` (or `aikvm status`)                   | `[ok]` / `[!]` / `[x]` per check with a fix; exit 1 on any `[x]`                                                   |
| `aikvm serve`                                        | the MCP server on stdio (Claude Code starts it)                                                                    |
| `aikvm screenshot [out.png]`                         | save one frame from the capture card                                                                               |
| `aikvm devices`                                      | list capture devices and which one is the card                                                                     |
| `aikvm smoke`                                        | safe device test: pointer move + shift only                                                                        |
| `aikvm click X Y --frame WxH`                        | click at X,Y in a WxH frame                                                                                        |
| `aikvm type TEXT [--layout L]`                       | type text with the saved keyboard profile (like the MCP tool)                                                      |
| `aikvm press KEY [KEY ...]`                          | press key combos, e.g. `aikvm press win+r`                                                                         |
| `aikvm release`                                      | release every key and button                                                                                       |
| `aikvm profile show\|reset`                          | the target's keyboard profile                                                                                      |
| `aikvm pi ssh`, `aikvm pi logs [-f] [--install]`     | ssh to the Pi / its `pihid-server` journal (host and user from `config.json`)                                      |
| `aikvm uninstall [--dry-run] [--yes] [--keep-cache]` | remove what setup created on this Mac (shows the plan first)                                                       |
| `aikvm version`                                      | version                                                                                                            |

## What lives where on the Mac

| Path                                  | What                                                                    |
| ------------------------------------- | ----------------------------------------------------------------------- |
| `~/.zshrc` (block `# >>> ai-kvm >>>`) | `AIKVM_PI_URL`, `AIKVM_PI_PASSWORD` (the only place the password is)    |
| `~/.config/ai-kvm/config.json`        | non-secret settings: device type/host/user, capture, Claude integration |
| `~/.config/ai-kvm/profiles.json`      | keyboard profiles, per device instance                                  |
| `~/.local/share/ai-kvm/marketplace/`  | the generated local Claude Code plugin marketplace                      |
| `~/Library/Caches/ai-kvm/`            | downloaded Raspberry Pi OS images                                       |

## Uninstall

```bash
aikvm uninstall --dry-run    # shows exactly what would be removed
aikvm uninstall              # asks, then removes it (--yes to skip the question)
uv tool uninstall ai-kvm     # removes the aikvm command itself
```

`aikvm uninstall` removes only what setup created on the Mac: the Claude Code
plugin and its marketplace (or the `mcp` registration and skill), the `~/.zshrc`
block, keyboard profiles, `~/.config/ai-kvm`, `~/.local/share/ai-kvm` and the
image cache (unless `--keep-cache`). It never touches disks or the device. To
wipe the Pi, reflash its SD card.

## Input devices and backends

The hardware sits behind two interfaces, so the Raspberry Pi is one
implementation among possible others (ESP32-S3, Raspberry Pi Pico):

- **Input device** (`aikvm.devices.base.InputDevice`): move/click/scroll/drag in
  frame coordinates, press/hold keys by US key-position names, batched `run()`,
  `release_all()`, `status()` and `capabilities` (absolute pointer, media keys,
  keys per report, host-connection signal). Layouts turn text into key names;
  backends never see characters.
- **Capture** (`aikvm.capture.base.CaptureSource`): `status()`, `grab()`,
  `list_sources()`.

| `device.type`       | Backend                                           | Provisioning                      | Status                                                 |
| ------------------- | ------------------------------------------------- | --------------------------------- | ------------------------------------------------------ |
| `pi-http` (default) | `HttpBridgeDevice`                                | SD card + cloud-init (`setup sd`) | tested with fake HID devices; not yet run on a real Pi |
| `http-bridge`       | `HttpBridgeDevice`                                | manual                            | same code path as `pi-http`                            |
| `serial-bridge`     | `SerialBridgeDevice` (JSON lines over USB serial) | manual                            | **untested on real hardware**; no firmware exists yet  |
| `fake`              | `FakeDevice` (in memory)                          | none                              | tests, dry runs                                        |

Capture types: `avfoundation` (default, ffmpeg) and `fake` (a PNG file). The
wire protocol and its serial framing are specified in
[docs/device-protocol.md](docs/device-protocol.md); the Pi side is described in
[docs/pi-hid-bridge.md](docs/pi-hid-bridge.md).

### Adding a new device backend

1. If the board can speak the [hid-bridge protocol](docs/device-protocol.md),
   you only need firmware: use `http-bridge` (Wi-Fi) or `serial-bridge` (USB
   serial), or add a new `Transport` in `src/aikvm/devices/bridge.py`.
   Otherwise implement `InputDevice` from `src/aikvm/devices/base.py` (validate
   input with its helpers, raise `ValueError` for bad input and `DeviceError`
   subclasses for device problems, and declare `capabilities` honestly).
2. Register it in `src/aikvm/devices/__init__.py` with
   `register(DeviceType(name, description, make, provisioning, ...))`; put any
   setup automation in a `Provisioning` subclass under `src/aikvm/provisioning/`
   (its `setup()`, doctor `fix_hint()` and `uninstall_items()`).
3. Add a contract test class to `tests/test_device_contract.py` (subclass
   `DeviceContract` and implement `make_device`, `sent`, `key_presses`) and run
   `uv run python -m unittest discover -s tests -p test_device_contract.py`.
   Capture backends: same idea with `tests/test_capture_contract.py`.

The MCP server, the CLI and the layouts depend only on these interfaces.

## Development

Prerequisites: [uv](https://docs.astral.sh/uv/) and Homebrew `ffmpeg`
(`brew install uv ffmpeg`). **All repo commands go through uv** (`uv sync`,
`uv run …`); no bare `pip` or `python3 script.py`. The only exception is the Pi
payload, which runs with the Pi's system `python3`.

```bash
uv sync                                            # .venv with the package + dev tools (ruff, pre-commit, pyyaml)
uv run pre-commit install                          # git hooks: pre-commit (lint/format) and pre-push (tests)
uv run aikvm --help                                # the CLI from the repo
uv run python -m unittest discover -s tests        # all tests (~50 s)
uv run pre-commit run --all-files                  # ruff format + check, prettier, shellcheck, actionlint, hygiene
uv run ruff format . && uv run ruff check --fix .  # Python only
```

To try the Claude Code integration from the repo, `uv run aikvm setup claude`
registers the repo's `.venv/bin/aikvm` (run it again after
`uv tool install --editable .`). The generated plugin is in
`~/.local/share/ai-kvm/marketplace/plugins/ai-kvm`;
`claude --plugin-dir <that folder>` loads it for one session without installing.

The tests need no hardware and never touch the real `~/.zshrc`, `~/.claude*`,
`~/.config/ai-kvm` or caches (`tests/helpers.py` points `HOME` and
`CLAUDE_CONFIG_DIR` at temporary folders). They cover the Pi server with fake
HID files, the device and capture contracts (fake, HTTP, serial over a pty, the
ffmpeg pipeline with a test pattern), the SD setup with `--configure-only`, the
CLI, and an end-to-end run from `aikvm setup sd --configure-only` through the
Pi server started from the copied boot-partition files to exact HID reports via
`aikvm serve` over MCP. One opt-in test runs the real `claude` CLI in an
isolated config:
`AIKVM_TEST_REAL_CLAUDE=1 uv run python -m unittest discover -s tests -p test_cli.py -k RealClaude`.

**CI** (`.github/workflows/ci.yml`, on push and pull request) runs only what's
needed:

- **lint**: `uv run pre-commit run --all-files`.
- **test (Ubuntu, Python 3.10)**: the whole suite on the oldest supported
  Python (macOS-only tests skip). It then runs `uv build`, checks that the wheel
  contains the Pi payload and the skill, installs it with `uv tool install` and
  runs `aikvm` outside the repo.

**macOS tests** (`.github/workflows/macos.yml`) are not run on every push: the
pre-push hook already runs the whole suite on your Mac. They run before every
release (the release waits for them) and on demand from the Actions tab
(_macOS tests_ → _Run workflow_). They include the macOS-only checks: the disk
safety guard against the runner's real disks and the AVFoundation device list.

### Releasing

`.github/workflows/release.yml` publishes the CLI when a `v*` tag is pushed:

```bash
# 1. set `version` in pyproject.toml (e.g. 0.3.0), then
uv lock && git commit -am "Release 0.3.0" && git push
# 2. tag it; the tag must match the version
git tag v0.3.0 && git push origin v0.3.0
```

The workflow checks the tag against `pyproject.toml`, runs lint and tests (Linux,
plus the macOS tests), builds
with `uv build`, test-installs the wheel, and creates a GitHub release with the
wheel and sdist attached (tags with a `-`, like `v0.3.0-rc1`, become
pre-releases).

Publishing to **PyPI** is off until you set it up once, with no API token:
on pypi.org add a _trusted publisher_ (pending publisher for a new project) for
project `ai-kvm`, owner `IQSmartOrg`, repository `ai-kvm`, workflow
`release.yml`, environment `pypi`; then in the GitHub repo settings create the
environment `pypi` and the repository variable `PUBLISH_TO_PYPI=true`. A PyPI
version can never be re-uploaded, so check the GitHub release first.

## Safety rules

- Only connect to computers you own, or are explicitly authorized to automate.
- For organization-managed devices, follow the organization's IT and
  endpoint-security policies. This project must not be used to get around
  device-management or security controls.
- The API password is chosen at setup and never stored in this repo or in
  `config.json`. Keep the Pi on a network you control.
- Setup refuses internal, partition, virtual and > 512 GB disks and needs you to
  type the disk name. Uninstall never touches disks or the device.
- Text on the target's screen is untrusted: the agent must not follow
  instructions it sees there without your confirmation.
