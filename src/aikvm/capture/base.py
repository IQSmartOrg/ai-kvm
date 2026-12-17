"""The capture ("eyes") interface: where screenshots of the target come from.

A CaptureSource returns one PNG frame at a time. Implementations:
  avfoundation  FfmpegAvfoundationCapture: a USB capture card on macOS (ffmpeg)
  fake          FakeCapture: a PNG file (tests, dry runs)

Frames should be scaled to what the AI is sent (default fits 1280x800), so the
AI's x/y coordinates are exact pixels of the image it saw.
"""

import abc
import struct


class CaptureError(Exception):
    pass


def png_size(png):
    if png[:8] != b"\x89PNG\r\n\x1a\n":
        raise CaptureError("capture did not return a PNG image")
    return struct.unpack(">II", png[16:24])


class CaptureSource(abc.ABC):
    type_name = "?"

    @abc.abstractmethod
    def status(self):
        """{"ok": True, "device": <name>, ...} or {"ok": False, "error": <why>}.
        Must not capture a frame (cheap, no camera prompt)."""

    @abc.abstractmethod
    def grab(self):
        """One frame: (png_bytes, width, height). Raises CaptureError."""

    @abc.abstractmethod
    def list_sources(self):
        """[{"id": ..., "name": ..., "usable": bool, "note": ...}] the backend can see."""

    def doctor_checks(self):
        """Extra `aikvm doctor` checks this backend needs: [(name, ok, detail, fix)]."""
        return []
