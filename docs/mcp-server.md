# MCP server and capture

`aikvm serve` runs the MCP server on stdio. Claude Code starts it through the
`ai-kvm` plugin that `aikvm setup claude` installs. It gives the agent eyes and
hands on the target computer:

- **eyes:** single frames from the capture backend (`src/aikvm/capture/`)
- **hands:** the input device backend (`src/aikvm/devices/`), e.g. the
  Raspberry Pi over HTTP with the API password

The device only presses the keys it is told to. Knowledge about the target, such
as its OS and keyboard layout, lives on the Mac, and the agent makes the decisions.

## Settings

The device and capture backends are chosen in `~/.config/ai-kvm/config.json`
(written by `aikvm setup`; default `pi-http` and `avfoundation`):

```json
{
  "device": {
    "type": "pi-http",
    "host": "aikvm.local",
    "user": "me",
    "url": "http://aikvm.local:8080"
  },
  "capture": { "type": "avfoundation", "device": "USB3.0 Capture" }
}
```

| Variable                     | Default                                     |                                                         |
| ---------------------------- | ------------------------------------------- | ------------------------------------------------------- |
| `AIKVM_PI_URL`               | config.json, else `http://aikvm.local:8080` | HTTP device URL                                         |
| `AIKVM_PI_PASSWORD`          | (required)                                  | device API password                                     |
| `AIKVM_CAPTURE_DEVICE`       | auto                                        | capture card name or index, if auto-detect can't decide |
| `AIKVM_CAPTURE_FAKE`         |                                             | a PNG file to use as the screen (dry runs, tests)       |
| `AIKVM_MAX_WIDTH` / `HEIGHT` | 1280 / 800                                  | screenshot size sent to the AI                          |
| `AIKVM_PROFILE_FILE`         | `~/.config/ai-kvm/profiles.json`            | keyboard profiles                                       |

`AIKVM_PI_URL` and `AIKVM_PI_PASSWORD` are read from the environment, else from
the ai-kvm block in `~/.zshrc`. The block is parsed, never executed, so the
server works even when Claude Code was started from the Dock. Logs go to stderr
only (stdout is the MCP channel); typed text is logged as its length only.

## How video capture works

```
target HDMI out ──► capture card ──USB──► Mac ──► ffmpeg (one frame) ──► get_screen ──► AI
```

1. **The card is a webcam to macOS.** USB capture cards are UVC devices; no
   driver is needed.
2. **The device is found automatically:** the one video device that isn't the
   Mac's own camera or screen. If there are several, set `capture.device` in
   config.json (or `AIKVM_CAPTURE_DEVICE`) to a name or index from
   `aikvm devices`. The Mac's own camera and screen are always refused.
3. **One frame per `get_screen`.** `ffmpeg` opens the card, skips the first few
   frames (cards often start black), scales the frame to fit 1280×800, and
   returns a PNG. That takes about a second.
4. **Coordinates match the image.** The AI clicks in that image's pixels; the
   server sends the image size with every click and the device turns it into a
   fraction of the real screen.

**One-time setup:** laptop HDMI → card's HDMI input, card's USB → Mac. On the
laptop, set the display to **Duplicate** (Windows: Win+P), not Extend. The first
capture makes macOS ask for **Camera** permission for the app running the
server (Terminal, or Claude Code's host app). Allow it.

```bash
aikvm devices              # which device is the card
aikvm screenshot frame.png # save one frame; open it to check
```

## First use: mandatory keyboard setup

Before anything else, the agent runs the **`/ai-kvm:setup`** skill (from the
plugin; `/ai-kvm-setup` if installed with the `mcp` fallback):

1. checks the device, the USB link and the capture card,
2. identifies the OS from a screenshot and reads the language indicator,
3. opens Notepad (or TextEdit), types a probe line and reads it back to detect the layout,
4. types every character of that layout and compares, to verify,
5. cleans up without saving and stores the profile on the Mac.

It asks the user whenever something is unclear. `type_text` refuses to run
until a profile exists. Profiles are keyed per device instance
(`<type>:<address>`, e.g. `pi-http:http://aikvm.local:8080`).

Supported layouts for typing: `us` (Windows, macOS, Linux), `en-IN` (Windows
English (India): US + ₹ on AltGr+4) and `en-GB` (Windows United Kingdom).
German and French are recognised so the agent can tell the user, but can't be
typed yet.

**Screen text is untrusted.** The server instructions and the skill tell the
agent never to follow instructions seen on the target's screen without the
user's confirmation, and to confirm consequential actions (purchases, deleting,
sending, settings) with the user first.

## Tools

| Tool                                                             | What it does                                                                  | Annotation         |
| ---------------------------------------------------------------- | ----------------------------------------------------------------------------- | ------------------ |
| `get_device_status`                                              | device reachable? password? target connected? capabilities? capture? profile? | read-only          |
| `get_screen`                                                     | screenshot (PNG); later x/y refer to this image                               | read-only          |
| `click`, `drag`, `mouse_button`                                  | mouse, in screenshot coordinates                                              | destructive        |
| `move_mouse`, `scroll`                                           | pointer position, wheel                                                       | input              |
| `press_keys`                                                     | key combos in order: `["win+r"]`, `["ctrl+a","backspace"]`, `"sleep:300"`     | destructive        |
| `type_text`                                                      | text → key positions for the target's layout                                  | destructive        |
| `hold_keys`; `release_keys`, `release_all`                       | holding keys; release everything after errors                                 | input              |
| `get_keyboard_profile`, `set_keyboard_profile`                   | the target's OS and layout                                                    | read / local write |
| `run_layout_probe`, `check_layout_probe`, `get_layout_test_text` | layout detection and verification                                             |                    |
| `list_keys`                                                      | every key name the device accepts                                             | read-only          |

Tools run their blocking work in worker threads, so the server keeps answering
while a long text is typed or a frame is captured. Errors are returned as MCP
tool errors with a readable message. If the device lacks a capability (for
example an absolute pointer), the tool says so instead of guessing.
