"""aikvm: set up, check, run and remove ai-kvm. Run `aikvm --help`."""

import argparse
import json
import os
import shutil
import sys

import aikvm
from aikvm import config, shell_env

EPILOG = """\
first time:   aikvm setup          (SD card / device, password, Claude Code)
check:        aikvm doctor
daily use:    start `claude`, the ai-kvm tools are there; /ai-kvm:setup once per target
remove:       aikvm uninstall --dry-run, then aikvm uninstall
"""


# ---------------------------------------------------------------- helpers


def _err(msg):
    print(f"Error: {msg}", file=sys.stderr)
    return 1


def _frame(text):
    try:
        w, h = (int(v) for v in text.lower().split("x"))
    except ValueError:
        raise argparse.ArgumentTypeError("use WIDTHxHEIGHT, e.g. 1280x800") from None
    return w, h


def _device(timeout=30):
    from aikvm import devices

    return devices.from_config(timeout=timeout)


def _kvm():
    from aikvm.server import Kvm

    return Kvm()


def _ask_yes(prompt):
    try:
        return input(f"{prompt} [y/N]: ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


# ---------------------------------------------------------------- setup


def claude_step(method="auto", command=None):
    """Install the Claude Code integration. Returns an exit code."""
    from aikvm import claude_integration as ci

    print("\n==> Connecting Claude Code")
    try:
        rec = ci.install(method=method, command=command)
    except ci.IntegrationError as e:
        print(f"Claude Code integration not installed: {e}", file=sys.stderr)
        print("Fix the problem, then run: aikvm setup claude", file=sys.stderr)
        return 1
    if rec["method"] == "plugin":
        print(
            f"Installed the Claude Code plugin {rec['plugin']} (user scope): the ai-kvm "
            "MCP server and the /ai-kvm:setup skill, in every folder."
        )
    else:
        print(f"Registered the ai-kvm MCP server (user scope) and the /{ci.FALLBACK_SKILL} skill.")
    print(f"The server runs: {' '.join(rec['command'])}")
    if ".venv" in rec["command"][0].split(os.sep):
        print(
            "Note: that is the repo's development environment. After `uv tool install "
            "--editable <repo>`, run `aikvm setup claude` again."
        )
    print("Restart Claude Code to load it.")
    return 0


def cmd_setup(a):
    from aikvm import devices

    step = getattr(a, "setup_step", None)
    if step == "claude":
        return claude_step(a.method, [a.command, "serve"] if a.command else None)
    if step == "password":
        return cmd_setup_password(a)
    try:
        if step == "sd":
            dtype = devices.TYPES["pi-http"]
        else:
            name = a.device_type or devices.selected()[0].name
            dtype = devices.TYPES[name]
    except devices.DeviceError as e:
        return _err(e)
    if step != "sd" and dtype.name != "pi-http":
        settings = dict(config.load().get("device") or {})
        if settings.get("type") != dtype.name:
            settings = {}
        settings["type"] = dtype.name
        for key in ("port", "url"):
            if getattr(a, key, None):
                settings[key] = getattr(a, key)
        config.update(device=settings)
        print(f"Input device type: {dtype.name} ({dtype.description})")
        if dtype.untested:
            print("Warning: this device type is UNTESTED on real hardware.")
    prov = dtype.provisioning()
    with_claude = step is None and not a.skip_claude
    result = {}

    def after(_info):
        if with_claude:
            result["claude"] = claude_step()

    code = prov.setup(a, after=after)
    return code or result.get("claude", 0)


def cmd_setup_password(a):
    import getpass

    from aikvm import devices

    try:
        dtype, settings = devices.selected()
    except devices.DeviceError as e:
        return _err(e)
    url = None
    if a.url or a.host:
        url = config.url_for_host(a.url or a.host)
    elif dtype.name in ("pi-http", "http-bridge"):
        default = settings.get("url") or config.url_for_host(
            settings.get("host") or config.DEFAULT_HOST
        )
        if sys.stdin.isatty():
            url = config.url_for_host(input(f"Device URL or host [{default}]: ").strip() or default)
        else:
            url = default
    pw = os.environ.get("AIKVM_API_PASSWORD")
    if pw is None:
        if not sys.stdin.isatty():
            return _err("run this in a terminal (or set AIKVM_API_PASSWORD)")
        while True:
            pw = getpass.getpass(
                f"Device API password (min {shell_env.MIN_PASSWORD} characters, printable ASCII): "
            )
            problem = shell_env.password_problem(pw)
            if problem:
                print(f"  {problem}")
            elif getpass.getpass("  repeat: ") != pw:
                print("  did not match")
            else:
                break
    try:
        rc = shell_env.save(url, pw)
    except ValueError as e:
        return _err(e)
    if url and dtype.name in ("pi-http", "http-bridge"):
        config.update(device={**settings, "type": dtype.name, "url": url})
    print(
        f"Saved {'AIKVM_PI_URL and ' if url else ''}AIKVM_PI_PASSWORD to {rc} "
        "(readable only by you). Restart Claude Code to use it."
    )
    return 0


# ---------------------------------------------------------------- uninstall


def uninstall_plan(keep_cache=False):
    """[(description, action)]: only what ai-kvm created on this Mac."""
    from aikvm import claude_integration as ci
    from aikvm import devices

    plan = list(ci.removal_steps(config.load().get("claude")))
    if shell_env.has_block():
        plan.append(
            (
                f"ai-kvm block (AIKVM_PI_URL, AIKVM_PI_PASSWORD) in {shell_env.default_rc()}",
                shell_env.remove,
            )
        )
    pf = config.profile_file()
    if os.path.exists(pf) and not pf.startswith(config.config_dir() + os.sep):
        plan.append((f"keyboard profiles {pf}", lambda: os.remove(pf)))
    seen = set()
    for dtype in devices.TYPES.values():
        for desc, action in dtype.provisioning().uninstall_items({}, keep_cache):
            if desc not in seen:
                seen.add(desc)
                plan.append((desc, action))
    if os.path.isdir(config.config_dir()):
        plan.append(
            (
                f"settings and keyboard profiles {config.config_dir()}",
                lambda: shutil.rmtree(config.config_dir()),
            )
        )
    if os.path.isdir(config.data_dir()):
        plan.append(
            (
                f"app data {config.data_dir()}",
                lambda: shutil.rmtree(config.data_dir(), ignore_errors=True),
            )
        )
    return plan


def cmd_uninstall(a):
    plan = uninstall_plan(a.keep_cache)
    if not plan:
        print("Nothing from ai-kvm found on this Mac.")
    else:
        print("This removes, from this Mac only:")
        for desc, _ in plan:
            print(f"  - {desc}")
        if a.dry_run:
            print("\nDry run: nothing was changed.")
        elif not (a.yes or _ask_yes("\nRemove these?")):
            print("Nothing was changed.")
            return 1
        else:
            for desc, action in plan:
                try:
                    action()
                    print(f"removed: {desc}")
                except OSError as e:
                    print(f"could not remove {desc}: {e}", file=sys.stderr)
    print("""
Not touched: disks, SD cards and the input device itself.
  - Remove the aikvm command:  uv tool uninstall ai-kvm
  - Wipe the Raspberry Pi:     reflash its SD card (aikvm setup sd, or Raspberry Pi Imager)
  - Other boards:              reflash their firmware""")
    return 0


# ---------------------------------------------------------------- daily commands


def cmd_doctor(a):
    from aikvm import doctor

    return doctor.main()


def cmd_serve(a):
    from aikvm import server

    server.serve()
    return 0


def cmd_screenshot(a):
    from aikvm import capture

    try:
        src = capture.from_config()
        png, w, h = src.grab()
    except capture.CaptureError as e:
        return _err(e)
    with open(a.out, "wb") as f:
        f.write(png)
    print(f"Saved {a.out}: {w}x{h} ({src.status().get('device', src.type_name)})")
    return 0


def cmd_devices(a):
    from aikvm import capture

    try:
        src = capture.from_config()
        sources = src.list_sources()
    except capture.CaptureError as e:
        return _err(e)
    print(f"Capture sources ({src.type_name}):")
    for s in sources:
        print(f"  [{s['id']}] {s['name']:30}  {s['note']}")
    st = src.status()
    if st.get("ok"):
        print(f"\nWill use: {st.get('device')}")
        return 0
    print(f"\n{st.get('error')}")
    return 1


def _device_call(fn):
    from aikvm import devices

    try:
        out = fn()
    except (devices.DeviceError, ValueError, RuntimeError) as e:
        return _err(e)
    if out:
        print(out if isinstance(out, str) else json.dumps(out, indent=2))
    return 0


def cmd_smoke(a):
    from aikvm import devices
    from aikvm.devices.base import smoke

    try:
        dev = _device()
    except devices.DeviceError as e:
        return _err(e)
    print(
        f"Smoke test of {dev.instance_id} (moves the pointer, presses shift; no clicks, no typing)"
    )
    return 0 if smoke(dev) else 1


def cmd_click(a):
    w, h = a.frame
    return _device_call(
        lambda: (
            _device().click(a.button, a.count, a.x, a.y, w, h)
            or f"{a.button} click x{a.count} at ({a.x}, {a.y}) in {w}x{h}"
        )
    )


def cmd_type(a):
    return _device_call(lambda: _kvm().type_text(a.text, a.layout))


def cmd_press(a):
    return _device_call(lambda: _kvm().press_keys(a.keys))


def cmd_release(a):
    return _device_call(lambda: _kvm().release_all())


def cmd_profile(a):
    from aikvm import devices, profile

    try:
        dev = _device()
    except devices.DeviceError as e:
        return _err(e)
    if a.action == "show":
        p = profile.load(dev.instance_id, dev.profile_aliases())
        if not p:
            print(f"No keyboard profile for {dev.instance_id}. In Claude Code, run /ai-kvm:setup.")
            return 1
        print(json.dumps({"device": dev.instance_id, **p}, indent=2, ensure_ascii=False))
        return 0
    if profile.clear(dev.instance_id, dev.profile_aliases()):
        print(
            f"Deleted the keyboard profile for {dev.instance_id}. The agent will run "
            "the setup again."
        )
    else:
        print(f"No keyboard profile for {dev.instance_id}.")
    return 0


def cmd_pi(a):
    from aikvm.provisioning import pi

    settings = config.load().get("device") or {}
    if settings.get("type", "pi-http") != "pi-http":
        return _err(f"the configured device is {settings.get('type')!r}, not a Raspberry Pi")
    if not settings.get("user"):
        print(
            "No Pi user recorded in ~/.config/ai-kvm/config.json; trying without one.",
            file=sys.stderr,
        )
    if a.pi_cmd == "ssh":
        return pi.ssh(settings)
    return pi.logs(settings, follow=a.follow, install=a.install)


def cmd_version(a):
    print(f"aikvm {aikvm.__version__} (Python {sys.version.split()[0]}, {sys.executable})")
    return 0


# ---------------------------------------------------------------- parser


def build_parser():
    from aikvm import devices
    from aikvm.provisioning.pi import setup_sd

    p = argparse.ArgumentParser(
        prog="aikvm",
        description=(
            "ai-kvm: an AI agent sees (capture card) and operates (USB keyboard/mouse "
            "device) a separate, authorized computer."
        ),
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=f"aikvm {aikvm.__version__}")
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")

    s = sub.add_parser(
        "setup",
        help="guided first-time setup (device, password, Claude Code)",
        description="Without a step: provision the input device (Raspberry "
        "Pi: SD card), save the password, install the Claude Code integration.",
    )
    s.add_argument(
        "--device-type",
        choices=sorted(devices.TYPES),
        help="input device type (default: config.json, else pi-http)",
    )
    s.add_argument(
        "--skip-claude", action="store_true", help="don't install the Claude Code integration"
    )
    setup_sd.add_arguments(s)
    s.set_defaults(func=cmd_setup, setup_step=None)
    ss = s.add_subparsers(dest="setup_step", metavar="STEP")
    d = ss.add_parser("device", help="provision the input device only")
    d.add_argument("--device-type", choices=sorted(devices.TYPES))
    d.add_argument("--port", help="serial-bridge: serial port, e.g. /dev/cu.usbmodem1101")
    d.add_argument("--url", help="http-bridge: device URL")
    setup_sd.add_arguments(d)
    d.set_defaults(func=cmd_setup, skip_claude=True)
    d = ss.add_parser(
        "sd",
        help="Raspberry Pi: flash and configure the SD card (same as `setup device` for pi-http)",
    )
    setup_sd.add_arguments(d)
    d.set_defaults(func=cmd_setup, skip_claude=True, device_type="pi-http")
    d = ss.add_parser("password", help="save the device URL and API password to ~/.zshrc")
    d.add_argument("--host", help="device host, e.g. aikvm.local")
    d.add_argument("--url", help="device URL, e.g. http://aikvm.local:8080")
    d.set_defaults(func=cmd_setup)
    d = ss.add_parser("claude", help="install the Claude Code plugin (MCP server + skill)")
    d.add_argument(
        "--method",
        choices=["auto", "plugin", "mcp"],
        default="auto",
        help="plugin (default), or mcp: `claude mcp add` + skill copy",
    )
    d.add_argument(
        "--command", help="absolute path of the aikvm executable to register (default: this one)"
    )
    d.set_defaults(func=cmd_setup)

    s = sub.add_parser("uninstall", help="remove what setup created on this Mac")
    s.add_argument("--yes", "-y", action="store_true", help="don't ask")
    s.add_argument("--dry-run", action="store_true", help="only show what would be removed")
    s.add_argument("--keep-cache", action="store_true", help="keep downloaded OS images")
    s.set_defaults(func=cmd_uninstall)

    for name in ("doctor", "status"):
        s = sub.add_parser(name, help="check everything, with a fix for each problem")
        s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("serve", help="run the MCP server on stdio (Claude Code starts this)")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("screenshot", help="save one frame from the capture device")
    s.add_argument("out", nargs="?", default="frame.png")
    s.set_defaults(func=cmd_screenshot)

    s = sub.add_parser("devices", help="list capture devices and which one is used")
    s.set_defaults(func=cmd_devices)

    s = sub.add_parser("smoke", help="safe input device test: moves the pointer, presses shift")
    s.set_defaults(func=cmd_smoke)

    s = sub.add_parser("click", help="click at X Y in a WIDTHxHEIGHT frame")
    s.add_argument("x", type=float)
    s.add_argument("y", type=float)
    s.add_argument(
        "--frame",
        type=_frame,
        required=True,
        metavar="WxH",
        help="size of the frame X/Y refer to, e.g. 1280x800",
    )
    s.add_argument("--button", default="left")
    s.add_argument("--count", type=int, default=1)
    s.set_defaults(func=cmd_click)

    s = sub.add_parser("type", help="type text using the saved keyboard profile")
    s.add_argument("text")
    s.add_argument("--layout", help="layout to use instead of the profile, e.g. us")
    s.set_defaults(func=cmd_type)

    s = sub.add_parser("press", help='press key combos in order, e.g. "ctrl+a" backspace')
    s.add_argument("keys", nargs="+")
    s.set_defaults(func=cmd_press)

    s = sub.add_parser("release", help="release every key and mouse button")
    s.set_defaults(func=cmd_release)

    s = sub.add_parser("profile", help="show or reset the target's keyboard profile")
    s.add_argument("action", choices=["show", "reset"])
    s.set_defaults(func=cmd_profile)

    s = sub.add_parser("pi", help="Raspberry Pi helpers: ssh, logs")
    ps = s.add_subparsers(dest="pi_cmd", metavar="ACTION", required=True)
    ps.add_parser("ssh", help="ssh into the Pi (user and host from config.json)")
    lg = ps.add_parser("logs", help="pihid-server logs (journalctl) over ssh")
    lg.add_argument("-f", "--follow", action="store_true")
    lg.add_argument("--install", action="store_true", help="the first-boot install log")
    s.set_defaults(func=cmd_pi)

    s = sub.add_parser("version", help="show the version")
    s.set_defaults(func=cmd_version)
    return p


def main(argv=None):
    parser = build_parser()
    a = parser.parse_args(argv)
    if not getattr(a, "func", None):
        parser.print_help()
        return 2
    try:
        return a.func(a) or 0
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
