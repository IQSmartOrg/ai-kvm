"""SD card setup for the ai-kvm Raspberry Pi. Run on the Mac, in Terminal.

    aikvm setup sd          # just this step
    aikvm setup             # this step, then the Claude Code integration

It will:
  1. ask for the settings and passwords (the API password is mandatory),
  2. erase (format) the SD card you pick,
  3. download, verify and write Raspberry Pi OS Lite (64-bit),
  4. configure Wi-Fi, hostname, user and SSH (cloud-init, first boot),
  5. copy pi-hid-bridge onto the card so the Pi installs it on first boot.

Erasing always needs you to type the disk name to confirm. Internal disks,
partitions, virtual disks and anything over 512 GB are refused.

Then put the card in the Pi, power it, and wait about 3 minutes.

Options (anything left out is asked for):
  --disk disk4            the SD card (see: diskutil list external)
  --hostname aikvm        name on the network: aikvm.local
  --user NAME             login user on the Pi
  --wifi-ssid NAME        Wi-Fi network (omit with --no-wifi for Ethernet only)
  --wifi-country IN       two-letter Wi-Fi country code (required for Wi-Fi)
  --ssh-key PATH          public key to authorize (default: ~/.ssh/id_ed25519.pub,
                          id_ecdsa.pub or id_rsa.pub, whichever exists)
  --no-ssh-key            password login only
  --configure-only DIR    don't touch any disk: write the config into DIR,
                          an already-mounted boot partition (or a test folder)
  --fresh                 if a previous setup exists on this Mac, start fresh
                          without asking (it is deleted after you confirm the disk)
  --save-env / --no-save-env
                          save the Pi URL and API password to ~/.zshrc for the
                          MCP server (default: ask; with --configure-only: no)

The Pi host and user (not the passwords) are recorded in
~/.config/ai-kvm/config.json for `aikvm pi ssh`, `aikvm doctor` and others.

Passwords are read from the terminal (hidden). For automation they can come from
AIKVM_API_PASSWORD, AIKVM_PI_PASSWORD and AIKVM_WIFI_PASSWORD instead. They are
never accepted as command-line arguments, which would leave them in shell history.
"""

import argparse
import getpass
import hashlib
import json
import os
import plistlib
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.request

from aikvm import config, shell_env

# The code that runs on the Pi, shipped inside this package (standard library only).
PI_CODE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "payload")
PI_FILES = [
    "keymap.py",
    "hid.py",
    "server.py",
    "gadget_setup.py",
    "install.sh",
    "pihid-gadget.service",
    "pihid-server.service",
]
BOOT_DIR_NAME = "ai-kvm"  # folder on the boot partition
PI_BOOT_MOUNT = "/boot/firmware"  # where the Pi mounts that partition
IMAGE_URL = "https://downloads.raspberrypi.com/raspios_lite_arm64_latest"
MIN_API_PASSWORD = shell_env.MIN_PASSWORD
MAX_DISK_BYTES = 512 * 1000**3  # refuse anything bigger: not an SD card
USER_GROUPS = ["adm", "sudo", "users", "video", "plugdev", "dialout", "input"]
GADGET_OVERLAY = "dtoverlay=dwc2,dr_mode=peripheral"


class SetupError(Exception):
    pass


def info(msg):
    print(f"\033[1m==>\033[0m {msg}", flush=True)


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, text=True, **kw)


# ---------------------------------------------------------------- settings


def validate_hostname(h):
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", h or ""):
        raise SetupError("hostname: lowercase letters, digits and '-', max 63 characters")
    return h


def validate_user(u):
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", u or ""):
        raise SetupError("user: lowercase letters, digits, '_' or '-', starting with a letter")
    if u in ("root", "pihid", "daemon", "nobody"):
        raise SetupError(f"user: {u!r} is reserved")
    return u


def validate_country(c):
    c = (c or "").upper()
    if not re.fullmatch(r"[A-Z]{2}", c):
        raise SetupError("Wi-Fi country: two letters, e.g. IN, US, GB")
    return c


def validate_wifi_password(p):
    if p and not 8 <= len(p) <= 63:
        raise SetupError("Wi-Fi password: 8 to 63 characters (or empty for an open network)")
    return p


def validate_api_password(p):
    problem = shell_env.password_problem(p)
    if problem:
        raise SetupError(f"API password: {problem}")
    return p


def ask(prompt, default=None, validate=lambda v: v):
    while True:
        suffix = f" [{default}]" if default else ""
        value = input(f"{prompt}{suffix}: ").strip() or (default or "")
        try:
            return validate(value)
        except SetupError as e:
            print(f"  {e}")


def ask_secret(prompt, env, validate=lambda v: v, confirm=True, allow_empty=False):
    if os.environ.get(env) is not None:
        return validate(os.environ[env])
    while True:
        value = getpass.getpass(f"{prompt}: ")
        if not value and not allow_empty:
            print("  required")
            continue
        try:
            validate(value)
        except SetupError as e:
            print(f"  {e}")
            continue
        if confirm and value and getpass.getpass("  repeat: ") != value:
            print("  did not match, try again")
            continue
        return value


def default_ssh_key():
    for name in ("id_ed25519.pub", "id_ecdsa.pub", "id_rsa.pub"):
        path = os.path.expanduser(f"~/.ssh/{name}")
        if os.path.isfile(path):
            return path
    return None


def read_ssh_key(path):
    with open(os.path.expanduser(path)) as f:
        key = f.read().strip()
    if not re.match(r"(ssh-(ed25519|rsa)|ecdsa-sha2-\S+|sk-\S+) \S+", key):
        raise SetupError(f"{path} does not look like an SSH public key")
    return key


def hash_login_password(password):
    """SHA-512 crypt hash for /etc/shadow, via openssl (password on stdin)."""
    try:
        out = run(
            ["openssl", "passwd", "-6", "-stdin"], input=password + "\n", capture_output=True
        ).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        raise SetupError(
            "openssl cannot make a SHA-512 password hash; install a newer one: brew install openssl"
        ) from None
    if not out.startswith("$6$"):
        raise SetupError("openssl returned an unexpected password hash")
    return out


# ---------------------------------------------------------------- cloud-init files


def q(value):
    """Quote any string safely for YAML (JSON strings are valid YAML)."""
    return json.dumps(value, ensure_ascii=False)


def render_user_data(cfg):
    keys = "".join(f"\n      - {q(k)}" for k in cfg["ssh_keys"]) if cfg["ssh_keys"] else " []"
    install = (
        f"bash {PI_BOOT_MOUNT}/{BOOT_DIR_NAME}/install.sh"
        f" --password-file {PI_BOOT_MOUNT}/{BOOT_DIR_NAME}/password"
        f" --delete-password-file"
        f" > /var/log/ai-kvm-install.log 2>&1"
    )
    return f"""#cloud-config
# Written by ai-kvm (aikvm setup sd). Applied once, on first boot.
hostname: {q(cfg["hostname"])}
manage_etc_hosts: true

users:
  - name: {q(cfg["user"])}
    groups: [{", ".join(USER_GROUPS)}]
    shell: /bin/bash
    lock_passwd: false
    passwd: {q(cfg["password_hash"])}
    sudo: "ALL=(ALL) ALL"
    ssh_authorized_keys:{keys}

ssh_pwauth: true

runcmd:
  - [systemctl, enable, --now, ssh]
  - [sh, -c, {q(install)}]
"""


def render_network_config(cfg):
    out = """# Written by ai-kvm (aikvm setup sd) (netplan v2, applied on first boot).
network:
  version: 2
  ethernets:
    eth0:
      dhcp4: true
      optional: true
"""
    if cfg.get("wifi_ssid"):
        ap = (
            f"\n          password: {q(cfg['wifi_password'])}"
            if cfg.get("wifi_password")
            else " {}"
        )
        out += f"""  wifis:
    wlan0:
      dhcp4: true
      optional: true
      regulatory-domain: {q(cfg["wifi_country"])}
      access-points:
        {q(cfg["wifi_ssid"])}:{ap}
"""
    return out


def render_meta_data():
    # A new instance_id makes cloud-init treat this as a fresh first boot.
    return f"dsmode: local\ninstance_id: ai-kvm-{secrets.token_hex(4)}\n"


def configure_bootfs(boot, cfg):
    """Write everything the Pi needs into its boot partition (mounted at `boot`)."""
    for required in ("config.txt", "cmdline.txt"):
        if not os.path.isfile(os.path.join(boot, required)):
            raise SetupError(f"{boot} is not a Raspberry Pi boot partition (no {required})")

    config = os.path.join(boot, "config.txt")
    with open(config) as f:
        text = f.read()
    if not re.search(r"^dtoverlay=dwc2,dr_mode=peripheral\s*$", text, re.M):
        with open(config, "a") as f:
            f.write(
                f"\n# ai-kvm: USB device (gadget) mode on the USB-C port\n[all]\n{GADGET_OVERLAY}\n"
            )

    files = {
        "user-data": render_user_data(cfg),
        "network-config": render_network_config(cfg),
        "meta-data": render_meta_data(),
        "ssh": "",
    }
    for name, content in files.items():
        with open(os.path.join(boot, name), "w") as f:
            f.write(content)

    dest = os.path.join(boot, BOOT_DIR_NAME)
    os.makedirs(dest, exist_ok=True)
    for name in PI_FILES:
        shutil.copyfile(os.path.join(PI_CODE, name), os.path.join(dest, name))
    with open(os.path.join(dest, "password"), "w") as f:
        f.write(cfg["api_password"] + "\n")


# ---------------------------------------------------------------- disks


def diskutil_plist(*args):
    out = subprocess.run(
        ["diskutil", args[0], "-plist", *args[1:]], check=True, capture_output=True
    ).stdout
    return plistlib.loads(out)


def external_disks():
    try:
        data = diskutil_plist("list", "external", "physical")
    except subprocess.CalledProcessError:
        return []
    return data.get("WholeDisks", [])


def describe_disk(disk):
    d = diskutil_plist("info", disk)
    return {
        "id": disk,
        "size": d.get("TotalSize") or d.get("Size") or 0,
        "internal": d.get("Internal", True),
        "whole": d.get("WholeDisk", False),
        "removable": d.get("RemovableMedia") or d.get("Removable") or d.get("Ejectable"),
        "protocol": d.get("BusProtocol", "?"),
        "name": d.get("MediaName", "?"),
        "virtual": d.get("VirtualOrPhysical") == "Virtual",
    }


def check_safe_target(d):
    """Refuse anything that is not an external, physical, SD-card-sized disk."""
    problems = []
    if d["internal"]:
        problems.append("it is an internal disk")
    if not d["whole"]:
        problems.append("it is a partition, not a whole disk")
    if d["virtual"]:
        problems.append("it is a virtual disk")
    if not d["size"] or d["size"] > MAX_DISK_BYTES:
        problems.append(f"its size ({d['size'] / 1e9:.1f} GB) is not an SD card's")
    if problems:
        raise SetupError(f"refusing to erase {d['id']}: " + "; ".join(problems))


def pick_disk(requested):
    disks = external_disks()
    if requested:
        disk = requested.replace("/dev/", "").replace("rdisk", "disk")
    else:
        if not disks:
            raise SetupError("no external disk found: insert the SD card and try again")
        print("\nExternal disks:")
        for dsk in disks:
            d = describe_disk(dsk)
            print(f"  {dsk:8} {d['size'] / 1e9:6.1f} GB  {d['protocol']:6} {d['name']}")
        disk = ask("SD card to ERASE", disks[0] if len(disks) == 1 else None)
    if disk not in disks:
        raise SetupError(f"{disk} is not an external physical disk")
    d = describe_disk(disk)
    check_safe_target(d)
    return d


NOT_READABLE_HINT = (
    'macOS may then say "The disk you inserted was not readable by this computer"\n'
    '    (it can\'t read the Pi\'s Linux partition). Click "Ignore", not "Eject":\n'
    "    the setup still needs the card to write the first-boot settings."
)


def wait_for_mount(partition, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            mp = diskutil_plist("info", partition).get("MountPoint")
            if mp:
                return mp
        except subprocess.CalledProcessError:
            pass
        subprocess.run(["diskutil", "mount", partition], capture_output=True)
        time.sleep(1)
    raise SetupError(
        f"the boot partition {partition} did not mount. If macOS said the disk was "
        "not readable and you clicked Eject, re-insert the card and run "
        f"`aikvm setup sd --configure-only <its boot volume, e.g. /Volumes/bootfs>` "
        "to finish; next time click Ignore"
    )


# ---------------------------------------------------------------- image


def fetch_image():
    cache = config.cache_dir()
    os.makedirs(cache, exist_ok=True)
    info("Checking the latest Raspberry Pi OS Lite (64-bit)")
    with urllib.request.urlopen(IMAGE_URL + ".sha256", timeout=30) as r:
        expected, name = r.read().decode().split()[:2]
    path = os.path.join(cache, os.path.basename(name))
    if os.path.exists(path) and sha256(path) == expected:
        info(f"Using cached {os.path.basename(path)}")
        return path
    info(f"Downloading {os.path.basename(path)}")
    run(["curl", "-fL", "--progress-bar", "-o", path + ".part", IMAGE_URL])
    if sha256(path + ".part") != expected:
        os.remove(path + ".part")
        raise SetupError("downloaded image failed its SHA-256 check; run again")
    os.replace(path + ".part", path)
    info("Checksum OK")
    return path


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stream_progress(src, dest, keep=8192):
    """Copy raw bytes from file object `src` to `dest` as they arrive and return
    the last `keep` bytes, decoded.

    dd's progress line ends in \\r and rewrites itself; reading it as text lines
    would turn every update into a new line. Raw bytes keep it on one line."""
    tail = b""
    while True:
        chunk = src.read1(4096) if hasattr(src, "read1") else src.read(4096)
        if not chunk:
            break
        dest.write(chunk)
        dest.flush()
        tail = (tail + chunk)[-keep:]
    return tail.decode(errors="replace")


def stop_indexing(partition):
    """Ask Spotlight to leave a freshly mounted volume alone.

    Right after `eraseDisk` macOS mounts the new volume and Spotlight (mdsync)
    starts indexing it, which can block the unmount for a while. A
    `.metadata_never_index` file in the volume root tells it not to.
    """
    try:
        mp = diskutil_plist("info", partition).get("MountPoint")
        if mp:
            with open(os.path.join(mp, ".metadata_never_index"), "w"):
                pass
    except (OSError, subprocess.CalledProcessError, plistlib.InvalidFileException):
        pass


def _diskutil_retry(verb, disk, tries=6, delay=2.0, force=True):
    """Run `diskutil <verb> /dev/<disk>`, retrying while macOS holds the volume.

    Spotlight or Finder can briefly hold a just-mounted volume ("Unmount was
    dissented by PID ... mdsync"). Retry for a few seconds, then force it: the
    card is ours to overwrite (or, for eject, already synced).
    """
    last = ""
    for attempt in range(tries):
        try:
            run(["diskutil", verb, f"/dev/{disk}"], capture_output=True)
            return
        except subprocess.CalledProcessError as e:
            last = (e.stderr or e.stdout or "").strip()
            if attempt < tries - 1:
                time.sleep(delay)
    if force:
        try:
            run(["diskutil", verb, "force", f"/dev/{disk}"], capture_output=True)
            return
        except subprocess.CalledProcessError as e:
            last = (e.stderr or e.stdout or "").strip() or last
    raise SetupError(
        f"macOS would not {verb} /dev/{disk}: {last or 'unknown reason'}. "
        "Close any Finder window showing the card, wait a few seconds and run "
        "`aikvm setup sd` again (the card is only overwritten after it is unmounted)."
    )


def unmount_disk(disk):
    stop_indexing(f"{disk}s1")
    _diskutil_retry("unmountDisk", disk)


def eject_disk(disk):
    stop_indexing(f"{disk}s1")
    _diskutil_retry("eject", disk)


def flash(image, disk):
    info(f"Formatting /dev/{disk}")
    run(["diskutil", "eraseDisk", "FAT32", "AIKVM", "MBRFormat", f"/dev/{disk}"])
    unmount_disk(disk)

    info(f"Writing Raspberry Pi OS to /dev/{disk} (your Mac password is needed)")
    print(f"    When it finishes, {NOT_READABLE_HINT}", flush=True)
    run(["sudo", "-v"])
    xz = subprocess.Popen(["xz", "-dc", image], stdout=subprocess.PIPE)
    dd = subprocess.Popen(
        ["sudo", "dd", f"of=/dev/r{disk}", "bs=4m", "status=progress"],
        stdin=xz.stdout,
        stderr=subprocess.PIPE,
    )
    xz.stdout.close()
    err = stream_progress(dd.stderr, sys.stderr.buffer)  # progress + tail for hints
    dd.wait()
    xz.wait()
    print(file=sys.stderr)
    if dd.returncode != 0 or xz.returncode != 0:
        hint = ""
        if "Operation not permitted" in err:
            hint = (
                "\nmacOS blocked the write. Give your terminal app Full Disk Access "
                "(System Settings > Privacy & Security > Full Disk Access), quit it "
                "completely, reopen it and run this again."
            )
        raise SetupError(f"writing the image failed{hint}")
    run(["sync"])


# ---------------------------------------------------------------- main


def gather(args):
    cfg = {}
    print("\nai-kvm SD card setup. Press Enter to accept [defaults].\n")
    cfg["hostname"] = (
        validate_hostname(args.hostname)
        if args.hostname
        else ask("Hostname", "aikvm", validate_hostname)
    )
    cfg["user"] = (
        validate_user(args.user) if args.user else ask("Pi login user", None, validate_user)
    )

    if args.no_wifi:
        cfg["wifi_ssid"] = None
    else:
        cfg["wifi_ssid"] = args.wifi_ssid or ask("Wi-Fi network name (SSID)")
        if not cfg["wifi_ssid"]:
            raise SetupError("Wi-Fi network name is required (or use --no-wifi)")
        cfg["wifi_country"] = (
            validate_country(args.wifi_country)
            if args.wifi_country
            else ask("Wi-Fi country code", None, validate_country)
        )
        cfg["wifi_password"] = ask_secret(
            "Wi-Fi password (empty for an open network)",
            "AIKVM_WIFI_PASSWORD",
            validate_wifi_password,
            confirm=True,
            allow_empty=True,
        )

    key_path = None if args.no_ssh_key else (args.ssh_key or default_ssh_key())
    cfg["ssh_keys"] = [read_ssh_key(key_path)] if key_path else []
    cfg["ssh_key_path"] = key_path

    cfg["password_hash"] = hash_login_password(
        ask_secret(f"Login password for {cfg['user']} on the Pi", "AIKVM_PI_PASSWORD")
    )
    cfg["api_password"] = ask_secret(
        f"API password for the HID server (min {MIN_API_PASSWORD} characters)",
        "AIKVM_API_PASSWORD",
        validate_api_password,
    )
    return cfg


def summary(cfg, disk=None):
    print("\nSettings")
    print(f"  hostname       {cfg['hostname']}.local")
    print(f"  user           {cfg['user']} (password set)")
    print(f"  SSH key        {cfg['ssh_key_path'] or 'none (password login)'}")
    if cfg.get("wifi_ssid"):
        print(f"  Wi-Fi          {cfg['wifi_ssid']} ({cfg['wifi_country']})")
    else:
        print("  Wi-Fi          off (Ethernet only)")
    print("  API password   set")
    if disk:
        print(
            f"  SD card        /dev/{disk['id']}  {disk['size'] / 1e9:.1f} GB  "
            f"{disk['protocol']}  {disk['name']}  -> WILL BE ERASED"
        )


def offer_save_env(cfg, mode):
    """Save AIKVM_PI_URL / AIKVM_PI_PASSWORD to ~/.zshrc. mode: True, False or None (ask)."""
    if mode is None:
        answer = (
            input(
                f"\nSave the Pi address and API password to {shell_env.default_rc()} "
                "so the MCP server can use them? [Y/n]: "
            )
            .strip()
            .lower()
        )
        mode = answer in ("", "y", "yes")
    if not mode:
        print("Not saved. Later: aikvm setup password")
        return None
    rc = shell_env.save(shell_env.url_for_host(f"{cfg['hostname']}.local"), cfg["api_password"])
    info(f"Saved AIKVM_PI_URL and AIKVM_PI_PASSWORD to {rc} (readable only by you)")
    return rc


def profile_file():
    """Where the MCP server keeps keyboard profiles (see profile.py)."""
    return config.profile_file()


def record_settings(cfg):
    """Non-secret settings for the other commands (aikvm pi ssh, doctor...)."""
    host = f"{cfg['hostname']}.local"
    config.update(
        device={
            "type": "pi-http",
            "host": host,
            "user": cfg["user"],
            "url": config.url_for_host(host),
        }
    )


def existing_config():
    """Previous ai-kvm setup on this Mac, as [(what, where)]."""
    found = []
    if shell_env.has_block():
        found.append(("Pi address and API password", f"{shell_env.default_rc()} (ai-kvm block)"))
    if os.path.exists(profile_file()):
        found.append(("keyboard profiles of target computers", profile_file()))
    return found


def ask_fresh_start(found, fresh_flag=False):
    """True to go ahead. Nothing found: nothing to ask."""
    if not found:
        return True
    print("\nA previous ai-kvm setup exists on this Mac:")
    for what, where in found:
        print(f"  - {what}: {where}")
    print(
        "\nA fresh start does everything again:\n"
        "  - erases the SD card and installs everything from scratch\n"
        "  - deletes the setup above (the MCP server will need the new password, and\n"
        "    the AI agent must run the keyboard setup again)\n"
        "Nothing is deleted until you have also confirmed which disk to erase."
    )
    if fresh_flag:
        print("--fresh given: starting fresh.")
        return True
    return input("Start fresh? [y/N]: ").strip().lower() in ("y", "yes")


def delete_existing_config(found):
    if not found:
        return
    if shell_env.remove():
        info(f"Removed the ai-kvm block from {shell_env.default_rc()}")
    if os.path.exists(profile_file()):
        os.remove(profile_file())
        info(f"Deleted {profile_file()}")


def next_steps(cfg, saved_rc):
    host = f"{cfg['hostname']}.local"
    env = (
        f"  4. Open a NEW terminal (so {saved_rc} is loaded), then:"
        if saved_rc
        else "  4. Save the password first (aikvm setup password), open a new terminal, then:"
    )
    print(f"""
Done. Next:
  1. Put the card in the Pi and power it (USB-C splitter: power + data to the target).
  2. Wait about 3 minutes for first boot and the automatic install.
  3. Check it:   aikvm pi ssh        (ssh {cfg["user"]}@{host})
                 aikvm pi logs --install
{env}
       aikvm doctor     # everything in one list, with fixes
       aikvm smoke      # safe Pi test: moves the pointer only
       claude           # then ask it to run /ai-kvm:setup
""")


def add_arguments(p):
    """The SD card options (shared by `aikvm setup` and `aikvm setup sd`)."""
    p.add_argument("--disk", help="the SD card, e.g. disk4 (see: diskutil list external)")
    p.add_argument("--hostname", help="name on the network (default aikvm -> aikvm.local)")
    p.add_argument("--user", help="login user on the Pi")
    p.add_argument("--wifi-ssid", help="Wi-Fi network name")
    p.add_argument("--wifi-country", help="two-letter Wi-Fi country code, e.g. IN")
    p.add_argument("--no-wifi", action="store_true", help="Ethernet only")
    p.add_argument("--ssh-key", help="public key to authorize (default: ~/.ssh/id_*.pub)")
    p.add_argument("--no-ssh-key", action="store_true", help="password login only")
    p.add_argument(
        "--configure-only",
        metavar="DIR",
        help="don't touch any disk: write the config into DIR, an already-"
        "mounted boot partition (or a test folder)",
    )
    p.add_argument(
        "--save-env",
        dest="save_env",
        action="store_true",
        default=None,
        help="save the Pi URL and API password to ~/.zshrc without asking",
    )
    p.add_argument("--no-save-env", dest="save_env", action="store_false", help="don't save them")
    p.add_argument(
        "--fresh",
        action="store_true",
        help="if a previous setup exists on this Mac, start fresh without asking",
    )
    return p


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="aikvm setup sd",
        description="Set up the ai-kvm Raspberry Pi SD card.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("Options", 1)[0],
    )
    return run_setup(add_arguments(p).parse_args(argv))


def run_setup(args, before_next_steps=None):
    """The SD card flow. `before_next_steps(cfg)` runs after a successful flash
    (aikvm setup uses it to install the Claude Code integration)."""
    try:
        if args.configure_only:
            cfg = gather(args)
            summary(cfg)
            configure_bootfs(args.configure_only, cfg)
            info(f"Configured {args.configure_only}")
            record_settings(cfg)
            if args.save_env:
                offer_save_env(cfg, True)
            if before_next_steps:
                before_next_steps(cfg)
            return 0

        if sys.platform != "darwin":
            raise SetupError("this script is for macOS")
        if not sys.stdin.isatty():
            raise SetupError("run this in Terminal: it needs to ask for passwords and sudo")
        for tool in ("diskutil", "xz", "curl", "openssl"):
            if not shutil.which(tool):
                raise SetupError(f"missing {tool}" + (" (brew install xz)" if tool == "xz" else ""))

        found = existing_config()
        if not ask_fresh_start(found, args.fresh):
            raise SetupError("nothing was changed; your existing setup is kept")

        cfg = gather(args)
        disk = pick_disk(args.disk)
        summary(cfg, disk)
        typed = input(f"\nType {disk['id']} to erase it and continue: ").strip()
        if typed != disk["id"]:
            raise SetupError("not confirmed; nothing was changed")
        delete_existing_config(found)

        image = fetch_image()
        flash(image, disk["id"])
        info("Configuring first boot")
        run(["diskutil", "mountDisk", f"/dev/{disk['id']}"], capture_output=True)
        boot = wait_for_mount(f"{disk['id']}s1")
        configure_bootfs(boot, cfg)
        run(["sync"])
        eject_disk(disk["id"])
        record_settings(cfg)
        saved = offer_save_env(cfg, args.save_env)
        if before_next_steps:
            before_next_steps(cfg)
        next_steps(cfg, saved)
        return 0
    except SetupError as e:
        print(f"\nError: {e}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as e:
        detail = (
            (e.stderr or e.stdout or "").strip() if isinstance(e.stderr or e.stdout, str) else ""
        )
        print(
            f"\nError: `{' '.join(map(str, e.cmd))}` failed (exit {e.returncode})"
            + (f": {detail}" if detail else ""),
            file=sys.stderr,
        )
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
