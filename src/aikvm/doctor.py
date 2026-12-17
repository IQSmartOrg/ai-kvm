"""`aikvm doctor`: check every part of the setup, brew/flutter-doctor style.

Each check prints one line, [ok], [!] (works, but worth fixing) or [x] (broken),
with a fix hint. The exit status is 1 if any check is [x].
Nothing here changes anything: it only reads and asks. Device- and
capture-specific checks come from the selected backends.
"""

import os
import shutil
import subprocess
import sys

from aikvm import capture, claude_integration, config, devices, profile, shell_env
from aikvm.checks import FAIL, OK, WARN, Check


def check_python():
    v = sys.version_info
    ok = v >= (3, 10)
    return Check(
        "Python",
        OK if ok else FAIL,
        f"{v.major}.{v.minor}.{v.micro} ({sys.executable})",
        "use Python 3.10 or newer",
    )


def check_uv():
    path = shutil.which("uv")
    return Check(
        "uv",
        OK if path else WARN,
        path or "not found",
        "brew install uv (used to install and update aikvm)",
    )


def check_claude():
    path = claude_integration.claude_cli()
    if not path:
        return Check(
            "Claude Code CLI",
            WARN,
            "`claude` not found",
            "install Claude Code (https://code.claude.com), then: aikvm setup claude",
        )
    try:
        version = subprocess.run(
            [path, "--version"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        version = ""
    return Check("Claude Code CLI", OK, f"{version or 'installed'} ({path})")


def check_integration():
    record = config.load().get("claude")
    if not record:
        return Check("Claude Code integration", FAIL, "not installed", "aikvm setup claude")
    try:
        ok, detail = claude_integration.status(record)
    except claude_integration.IntegrationError as e:
        ok, detail = False, str(e)
    return Check(
        "Claude Code integration",
        OK if ok else FAIL,
        detail,
        "aikvm setup claude (installs it again)",
    )


def check_device_type():
    try:
        dtype, settings = devices.selected()
    except devices.DeviceError as e:
        return (
            Check(
                "Input device type", FAIL, str(e), 'fix "device" in ~/.config/ai-kvm/config.json'
            ),
            None,
            None,
        )
    detail = f"{dtype.name}: {dtype.description}"
    if dtype.untested:
        return (
            Check(
                "Input device type",
                WARN,
                detail + " (UNTESTED on real hardware)",
                "expect rough edges; report what you find",
            ),
            dtype,
            settings,
        )
    return Check("Input device type", OK, detail), dtype, settings


def check_credentials():
    pw = shell_env.get("AIKVM_PI_PASSWORD")
    name = "Device password"
    if not pw:
        return Check(
            name,
            FAIL,
            "AIKVM_PI_PASSWORD is not set and ~/.zshrc has no ai-kvm block",
            "aikvm setup password",
        )
    problem = shell_env.password_problem(pw)
    if problem:
        return Check(
            name,
            FAIL,
            f"the saved password: {problem}",
            "set a valid one on the device and here: aikvm setup password",
        )
    src = (
        "environment"
        if os.environ.get("AIKVM_PI_PASSWORD")
        else f"{shell_env.default_rc()} (ai-kvm block)"
    )
    return Check(name, OK, f"from {src}")


def check_device(dtype, settings, timeout=5):
    """[reachable/password, target connected] for the selected device."""
    prov = dtype.provisioning()
    name, link = "Device reachable, password accepted", "Target computer connected"
    try:
        dev = dtype.make(settings, timeout)
    except devices.DeviceError as e:
        return [
            Check(name, FAIL, str(e), 'fix "device" in ~/.config/ai-kvm/config.json'),
            Check(link, WARN, "skipped"),
        ]
    st = dev.status()
    where = dev.instance_id
    if not st.reachable:
        fix = (
            "aikvm setup password"
            if isinstance(st.error, str) and "password" in st.error
            else prov.fix_hint("unreachable")
        )
        return [Check(name, FAIL, f"{where}: {st.error}", fix), Check(link, WARN, "skipped")]
    if not st.auth_ok:
        return [
            Check(
                name,
                FAIL,
                f"{where}: {st.error}",
                "the password differs from the device's: aikvm setup password",
            ),
            Check(link, WARN, "skipped"),
        ]
    checks = [Check(name, OK, where)]
    if st.target_connected is None:
        checks.append(
            Check(
                link,
                WARN,
                "unknown: this device can't tell",
                "check a screenshot after pressing a harmless key (aikvm smoke)",
            )
        )
    elif st.target_connected:
        checks.append(Check(link, OK, "configured"))
    else:
        detail = (
            ", ".join(f"{k}={v}" for k, v in (st.details.get("usb") or {}).items())
            or "not enumerated by the target"
        )
        checks.append(Check(link, FAIL, detail, prov.fix_hint("target")))
    bad = [n for n, ok in (st.details.get("devices") or {}).items() if not ok]
    if bad:
        checks.append(
            Check(
                "Device HID functions",
                FAIL,
                "not writable: " + ", ".join(bad),
                prov.fix_hint("target"),
            )
        )
    return checks


def check_capture():
    try:
        src = capture.from_config()
    except capture.CaptureError as e:
        return [Check("Capture", FAIL, str(e), 'fix "capture" in ~/.config/ai-kvm/config.json')]
    checks = [
        Check(n, OK if ok else FAIL, detail, fix) for n, ok, detail, fix in src.doctor_checks()
    ]
    st = src.status()
    if st.get("ok"):
        checks.append(Check("Capture device", OK, st.get("device", "")))
    else:
        checks.append(
            Check(
                "Capture device",
                FAIL,
                st.get("error", "not found"),
                "plug the capture card into the Mac and the target's HDMI into "
                "it; aikvm devices lists what macOS sees",
            )
        )
    return checks


def check_profile(dtype, settings):
    try:
        dev = dtype.make(settings, 5)
        p = profile.load(dev.instance_id, dev.profile_aliases())
    except devices.DeviceError:
        return Check("Keyboard profile", WARN, "skipped: no usable device")
    if p:
        return Check(
            "Keyboard profile",
            OK,
            f"{p['os']}, {p['layout']}{'' if p.get('verified') else ' (not verified)'}",
        )
    return Check(
        "Keyboard profile",
        WARN,
        f"not set up for {dev.instance_id}",
        "in Claude Code, run /ai-kvm:setup (the agent asks for it on first use)",
    )


def run_checks():
    checks = [check_python(), check_uv(), check_claude(), check_integration()]
    type_check, dtype, settings = check_device_type()
    checks.append(type_check)
    if dtype is not None:
        if dtype.uses_password:
            checks.append(check_credentials())
        checks += check_device(dtype, settings)
    checks += check_capture()
    if dtype is not None:
        checks.append(check_profile(dtype, settings))
    return checks


def main(out=print, checks=None):
    checks = run_checks() if checks is None else checks
    for c in checks:
        out(c.line())
    failed = sum(c.status == FAIL for c in checks)
    warned = sum(c.status == WARN for c in checks)
    out("")
    if failed:
        out(f"{failed} problem(s) to fix" + (f", {warned} warning(s)" if warned else "") + ".")
    elif warned:
        out(f"Works, with {warned} warning(s).")
    else:
        out("Everything looks good.")
    return 1 if failed else 0
