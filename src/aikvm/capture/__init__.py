"""Capture backends and the registry that picks one from config.json.

    config.json  {"capture": {"type": "avfoundation", "device": "USB3.0 Capture"}}

Environment overrides (handy for tests and dry runs):
  AIKVM_CAPTURE_FAKE      path to a PNG: use FakeCapture
  AIKVM_CAPTURE_DEVICE    avfoundation device name or index
  AIKVM_MAX_WIDTH/HEIGHT  frame size sent to the AI (default 1280x800)
"""

import os

from aikvm.capture.base import CaptureError, CaptureSource, png_size  # noqa: F401
from aikvm.capture.fake import FakeCapture


def _avfoundation(settings):
    from aikvm.capture.avfoundation import FfmpegAvfoundationCapture

    return FfmpegAvfoundationCapture(
        os.environ.get("AIKVM_CAPTURE_DEVICE") or settings.get("device") or None,
        int(os.environ.get("AIKVM_MAX_WIDTH") or settings.get("max_width") or 1280),
        int(os.environ.get("AIKVM_MAX_HEIGHT") or settings.get("max_height") or 800),
    )


def _fake(settings):
    return FakeCapture(settings["path"])


# type name -> factory(settings dict) -> CaptureSource
BACKENDS = {"avfoundation": _avfoundation, "fake": _fake}
DEFAULT = "avfoundation"


def from_config(cfg=None):
    """The capture source selected by config.json (or the environment)."""
    if os.environ.get("AIKVM_CAPTURE_FAKE"):
        return FakeCapture(os.environ["AIKVM_CAPTURE_FAKE"])
    if cfg is None:
        from aikvm import config

        cfg = config.load()
    settings = dict(cfg.get("capture") or {})
    kind = settings.get("type", DEFAULT)
    if kind not in BACKENDS:
        raise CaptureError(
            f"unknown capture type {kind!r} in config.json; known: {', '.join(BACKENDS)}"
        )
    return BACKENDS[kind](settings)
