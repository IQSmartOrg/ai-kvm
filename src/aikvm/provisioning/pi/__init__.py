"""Raspberry Pi 4B provisioning: SD card with Raspberry Pi OS Lite + cloud-init,
and pi-hid-bridge (payload/, standard library only) installed on first boot.
The Pi then serves the hid-bridge protocol over HTTP (devices/http_bridge.py)."""

import os
import shutil
import subprocess

from aikvm import config
from aikvm.provisioning.base import Provisioning
from aikvm.provisioning.pi import setup_sd


class PiProvisioning(Provisioning):
    name = "pi"
    title = "Raspberry Pi 4B (SD card)"

    def add_arguments(self, parser):
        setup_sd.add_arguments(parser)

    def setup(self, args, after=None):
        return setup_sd.run_setup(args, before_next_steps=after)

    def fix_hint(self, problem):
        if problem == "unreachable":
            return (
                "is the Pi powered and on the same network? First boot takes ~3 minutes. "
                "Then: aikvm pi ssh, aikvm pi logs --install"
            )
        if problem == "target":
            return (
                "connect the Pi's USB-C data side (splitter) to the target and wake the "
                "target; see aikvm pi logs"
            )
        return super().fix_hint(problem)

    def uninstall_items(self, settings, keep_cache=False):
        cache = config.cache_dir()
        if keep_cache or not os.path.isdir(cache):
            return []
        return [(f"Raspberry Pi OS image cache {cache}", lambda: shutil.rmtree(cache))]


def ssh_target(settings):
    user = settings.get("user")
    host = settings.get("host") or config.DEFAULT_HOST
    return f"{user}@{host}" if user else host


def ssh(settings, command=None, run=None):
    """ssh into the Pi (or run one command there). Returns the exit code."""
    args = ["ssh", ssh_target(settings)]
    if command:
        args += ["-t", command] if isinstance(command, str) else command
    return (run or subprocess.call)(args)


def logs(settings, follow=False, install=False, run=None):
    if install:
        cmd = "sudo cat /var/log/ai-kvm-install.log"
    else:
        cmd = "journalctl -u pihid-server --no-pager " + ("-f" if follow else "-n 200")
    return ssh(settings, cmd, run=run)
