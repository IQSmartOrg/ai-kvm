"""The target computer's keyboard profile, stored on the Mac (never on the device).

One profile per input device instance (one device drives one target computer),
keyed by the device's instance_id ("<type>:<address>", e.g.
"pi-http:http://aikvm.local:8080"), in ~/.config/ai-kvm/profiles.json
(override with AIKVM_PROFILE_FILE).
"""

import datetime
import json
import os

from aikvm import config
from aikvm.layouts import LAYOUTS

OSES = ("windows", "mac", "linux")


def _path():
    return config.profile_file()


def _load_all():
    try:
        with open(_path()) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def load(target, aliases=()):
    """The profile for this device instance; older keys in `aliases` also count."""
    data = _load_all()
    for key in (target, *aliases):
        if key in data:
            return data[key]
    return None


def save(target, os_name, layout, verified, method, language_indicator="", notes=""):
    if os_name not in OSES:
        raise ValueError(f"os must be one of {', '.join(OSES)}")
    if layout not in LAYOUTS:
        raise ValueError(
            f"layout must be one of {', '.join(LAYOUTS)} "
            "(other layouts are not supported yet: tell the user)"
        )
    if os_name not in LAYOUTS[layout]["os"]:
        raise ValueError(
            f"layout {layout!r} is defined for {', '.join(LAYOUTS[layout]['os'])}, not {os_name}"
        )
    profile = {
        "os": os_name,
        "layout": layout,
        "verified": bool(verified),
        "method": method,
        "language_indicator": language_indicator,
        "notes": notes,
        "updated": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    }
    data = _load_all()
    data[target] = profile
    path = _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)
    return profile


def clear(target, aliases=()):
    """Forget this device instance's profile. True if there was one."""
    data = _load_all()
    found = [k for k in (target, *aliases) if k in data]
    if not found:
        return False
    for k in found:
        del data[k]
    with open(_path(), "w") as f:
        json.dump(data, f, indent=2)
    return True


def load_all():
    return _load_all()
