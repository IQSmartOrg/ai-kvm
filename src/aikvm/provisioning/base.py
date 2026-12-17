"""The provisioning interface. Each device type has one (see devices/__init__.py)."""


class Provisioning:
    """Setting up a device, plus the doctor hints and uninstall items that belong to it."""

    name = "manual"
    title = "set up by hand"

    def add_arguments(self, parser):
        """Options for `aikvm setup device` (and `aikvm setup`)."""

    def setup(self, args, after=None):
        """Provision the device. Calls after(info) on success. Returns an exit code."""
        raise NotImplementedError

    def fix_hint(self, problem):
        """A fix for doctor: problem is "unreachable" or "target"."""
        return {
            "unreachable": "is the device powered and reachable? check its address in "
            "~/.config/ai-kvm/config.json",
            "target": "connect the device's HID USB port to the target computer and "
            "wake the target",
        }.get(problem, "")

    def uninstall_items(self, settings, keep_cache=False):
        """[(description, action)] for what this provisioning created on the Mac."""
        return []


class ManualProvisioning(Provisioning):
    def __init__(self, what="this device"):
        self.what = what

    def setup(self, args, after=None):
        print(
            f"There is no automated setup for {self.what} yet: set it up by hand "
            "(see docs/device-protocol.md), then save its password with "
            "`aikvm setup password`."
        )
        if after:
            after(None)
        return 0
