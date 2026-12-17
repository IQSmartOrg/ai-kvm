"""FakeCapture: returns a PNG file as the screen. For tests and dry runs."""

from aikvm.capture.base import CaptureError, CaptureSource, png_size


class FakeCapture(CaptureSource):
    type_name = "fake"

    def __init__(self, path):
        self.path = path

    def status(self):
        try:
            with open(self.path, "rb") as f:
                png_size(f.read(32))
        except (OSError, CaptureError) as e:
            return {"ok": False, "error": f"fake capture {self.path}: {e}"}
        return {"ok": True, "device": f"fake: {self.path}"}

    def grab(self):
        try:
            with open(self.path, "rb") as f:
                png = f.read()
        except OSError as e:
            raise CaptureError(f"fake capture {self.path}: {e.strerror}") from None
        return (png, *png_size(png))

    def list_sources(self):
        return [{"id": self.path, "name": f"fake: {self.path}", "usable": True, "note": "file"}]
