"""FfmpegAvfoundationCapture: single frames from a USB capture card (macOS, ffmpeg).

The capture card shows up as a video device like a webcam. We never fall back
to the Mac's own camera or screen: those would show the AI the wrong computer.

From the command line: `aikvm devices` and `aikvm screenshot`.

Settings (config.json "capture", or the environment, see aikvm/capture/__init__.py):
  device                 device name (substring) or index; default: auto-detect
  max_width/max_height   frame size sent to the AI (default 1280x800)

Frames are scaled down to fit AIKVM_MAX_WIDTH x AIKVM_MAX_HEIGHT. Clients like
Claude downscale large images anyway, and then the AI's coordinates would not
match the frame. Sending the final size ourselves keeps the coordinates exact.
"""

import re
import shutil
import subprocess

from aikvm.capture.base import CaptureError, CaptureSource, png_size

# Video devices that are never the capture card.
NOT_A_CAPTURE_CARD = re.compile(
    r"facetime|capture screen|iphone|ipad|continuity|desk view|obs virtual|"
    r"virtual camera|zoom|teams|built-in",
    re.I,
)


def _ffmpeg():
    path = shutil.which("ffmpeg")
    if not path:
        raise CaptureError("ffmpeg is not installed: brew install ffmpeg")
    return path


def parse_device_list(stderr):
    """Video devices from `ffmpeg -f avfoundation -list_devices true -i ""`."""
    devices, in_video = [], False
    for line in stderr.splitlines():
        if "AVFoundation video devices" in line:
            in_video = True
            continue
        if "AVFoundation audio devices" in line:
            break
        m = re.search(r"\]\s*\[(\d+)\]\s*(.+)$", line)
        if in_video and m:
            devices.append((int(m.group(1)), m.group(2).strip()))
    return devices


def list_devices():
    out = subprocess.run(
        [_ffmpeg(), "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
        capture_output=True,
        text=True,
        timeout=20,
    )
    return parse_device_list(out.stderr)


def choose_device(devices, spec=None):
    """Pick the capture card: by name/index if given, else the only plausible one."""
    names = ", ".join(f"[{i}] {n}" for i, n in devices) or "none"
    if spec:
        for i, n in devices:
            if (int(spec) == i) if spec.isdigit() else (spec.lower() in n.lower()):
                if NOT_A_CAPTURE_CARD.search(n):
                    raise CaptureError(
                        f"{n!r} is the Mac's own camera or screen, not the capture card"
                    )
                return i, n
        raise CaptureError(f"no video device matches {spec!r}. Devices: {names}")
    candidates = [(i, n) for i, n in devices if not NOT_A_CAPTURE_CARD.search(n)]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise CaptureError(
            "no capture card found. Plug it into the Mac (and the target's "
            f"HDMI into it). Video devices seen: {names}"
        )
    raise CaptureError(
        f"more than one possible capture card; set AIKVM_CAPTURE_DEVICE to one of: {names}"
    )


class FfmpegAvfoundationCapture(CaptureSource):
    type_name = "avfoundation"

    def __init__(self, spec=None, max_width=1280, max_height=800):
        self.spec = spec
        self.max_width, self.max_height = max_width, max_height
        self.device = None  # (index, name), resolved on first use

    def list_sources(self):
        return [
            {
                "id": i,
                "name": n,
                "usable": not NOT_A_CAPTURE_CARD.search(n),
                "note": (
                    "Mac's own camera/screen (never used)"
                    if NOT_A_CAPTURE_CARD.search(n)
                    else "possible capture card"
                ),
            }
            for i, n in list_devices()
        ]

    def doctor_checks(self):
        path = shutil.which("ffmpeg")
        return [
            (
                "ffmpeg",
                bool(path),
                path or "not found",
                "brew install ffmpeg (needed for screenshots)",
            )
        ]

    def status(self):
        try:
            self.device = choose_device(list_devices(), self.spec)
            return {"ok": True, "device": self.device[1], "index": self.device[0]}
        except CaptureError as e:
            return {"ok": False, "error": str(e)}

    def input_args(self, index, rate):
        """ffmpeg input for video device `index` (tests swap in a test pattern)."""
        return ["-f", "avfoundation", "-framerate", rate, "-i", f"{index}:none"]

    def ffmpeg_command(self, input_args):
        """ffmpeg arguments that read `input_args` and write one scaled PNG to stdout."""
        scale = (
            f"scale='min({self.max_width},iw)':'min({self.max_height},ih)'"
            ":force_original_aspect_ratio=decrease"
        )
        return [
            _ffmpeg(),
            "-hide_banner",
            "-loglevel",
            "error",
            *input_args,
            # skip the first frames: cards often start with a black/stale frame
            "-vf",
            f"select='gte(n\\,5)',{scale}",
            "-fps_mode",
            "passthrough",
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "png",
            "-",
        ]

    def grab(self):
        """One frame as PNG bytes, plus its width and height."""
        devices = list_devices()
        if self.device is None or self.device not in devices:
            self.device = choose_device(devices, self.spec)
        index, name = self.device
        last_err = ""
        # Capture cards differ in supported frame rates; try the common ones.
        for rate in ("30", "60", "25", "29.97", "59.94"):
            cmd = self.ffmpeg_command(self.input_args(index, rate))
            try:
                out = subprocess.run(cmd, capture_output=True, timeout=20)
            except subprocess.TimeoutExpired:
                last_err = "timed out waiting for a frame (is the target's display on?)"
                continue
            if out.returncode == 0 and out.stdout:
                return (out.stdout, *png_size(out.stdout))
            last_err = out.stderr.decode(errors="replace").strip()
            if "framerate" not in last_err.lower():
                break
        self.device = None  # re-detect next time (card may have been unplugged)
        hint = ""
        if "not authorized" in last_err.lower() or "permission" in last_err.lower():
            hint = (
                " macOS needs Camera permission for the app running the MCP server "
                "(System Settings > Privacy & Security > Camera)."
            )
        raise CaptureError(f"could not read a frame from {name!r}: {last_err}{hint}")
