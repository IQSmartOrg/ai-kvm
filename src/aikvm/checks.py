"""One `aikvm doctor` line. Backends contribute their own checks as Check objects."""

OK, WARN, FAIL = "ok", "!", "x"


class Check:
    def __init__(self, name, status, detail="", fix=""):
        assert status in (OK, WARN, FAIL)
        self.name, self.status, self.detail, self.fix = name, status, detail, fix

    def line(self):
        out = f"[{self.status}] {self.name}"
        if self.detail:
            out += f": {self.detail}"
        if self.fix and self.status != OK:
            out += f"\n      fix: {self.fix}"
        return out

    def __repr__(self):
        return f"Check({self.name!r}, {self.status!r}, {self.detail!r})"
