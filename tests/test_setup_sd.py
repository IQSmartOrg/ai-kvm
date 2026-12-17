"""Tests for the Raspberry Pi SD card setup (aikvm setup sd). No disk is touched:
only --configure-only, pure functions and mocks."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import helpers  # noqa: F401  (isolates HOME)
from aikvm import config
from aikvm.provisioning.pi import setup_sd as s

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

CFG = {
    "hostname": "aikvm",
    "user": "parag",
    "wifi_ssid": 'Home "5G": café',
    "wifi_country": "IN",
    "wifi_password": "p@ss: 'w\"ord' #1",
    "ssh_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItest user@mac"],
    "ssh_key_path": "~/.ssh/id_ed25519.pub",
    "password_hash": "$6$salt$abcdef",
    "api_password": "correct-horse-battery",
}

# The tail of the real Raspberry Pi OS (trixie) config.txt and cmdline.txt.
REAL_CONFIG_TAIL = "[cm5]\ndtoverlay=dwc2,dr_mode=host\n\n[pi5]\ndtoverlay=nospi10\n\n[all]\n"
REAL_CMDLINE = (
    "console=serial0,115200 console=tty1 root=PARTUUID=a5f8db07-02 "
    "rootfstype=ext4 fsck.repair=yes rootwait resize\n"
)


def fake_bootfs():
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "config.txt"), "w") as f:
        f.write(REAL_CONFIG_TAIL)
    with open(os.path.join(d, "cmdline.txt"), "w") as f:
        f.write(REAL_CMDLINE)
    return d


def read(*parts):
    with open(os.path.join(*parts)) as f:
        return f.read()


@unittest.skipIf(yaml is None, "PyYAML not installed")
class CloudInitTests(unittest.TestCase):
    def test_user_data(self):
        text = s.render_user_data(CFG)
        self.assertTrue(text.startswith("#cloud-config\n"))
        data = yaml.safe_load(text)
        self.assertEqual(data["hostname"], "aikvm")
        user = data["users"][0]
        self.assertEqual(user["name"], "parag")
        self.assertEqual(user["passwd"], "$6$salt$abcdef")
        self.assertFalse(user["lock_passwd"])
        self.assertIn("sudo", user["groups"])
        self.assertEqual(user["ssh_authorized_keys"], CFG["ssh_keys"])
        cmds = data["runcmd"]
        self.assertEqual(cmds[0], ["systemctl", "enable", "--now", "ssh"])
        install = cmds[1][2]
        self.assertIn("/boot/firmware/ai-kvm/install.sh", install)
        self.assertIn("--password-file /boot/firmware/ai-kvm/password", install)
        self.assertIn("--delete-password-file", install)
        self.assertNotIn("--screen", install)

    def test_api_password_never_in_user_data(self):
        self.assertNotIn(CFG["api_password"], s.render_user_data(CFG))

    def test_no_ssh_keys(self):
        data = yaml.safe_load(s.render_user_data(dict(CFG, ssh_keys=[])))
        self.assertIn(data["users"][0]["ssh_authorized_keys"], ([], None))

    def test_wifi_with_awkward_characters_round_trips(self):
        data = yaml.safe_load(s.render_network_config(CFG))
        wlan = data["network"]["wifis"]["wlan0"]
        self.assertEqual(wlan["regulatory-domain"], "IN")
        self.assertEqual(
            wlan["access-points"], {CFG["wifi_ssid"]: {"password": CFG["wifi_password"]}}
        )
        self.assertTrue(data["network"]["ethernets"]["eth0"]["dhcp4"])

    def test_open_wifi(self):
        data = yaml.safe_load(s.render_network_config(dict(CFG, wifi_password="")))
        self.assertEqual(data["network"]["wifis"]["wlan0"]["access-points"], {CFG["wifi_ssid"]: {}})

    def test_ethernet_only(self):
        data = yaml.safe_load(s.render_network_config(dict(CFG, wifi_ssid=None)))
        self.assertNotIn("wifis", data["network"])

    def test_meta_data_unique(self):
        a, b = yaml.safe_load(s.render_meta_data()), yaml.safe_load(s.render_meta_data())
        self.assertEqual(a["dsmode"], "local")
        self.assertNotEqual(a["instance_id"], b["instance_id"])


class BootfsTests(unittest.TestCase):
    def test_configure(self):
        boot = fake_bootfs()
        s.configure_bootfs(boot, CFG)
        for name in ("user-data", "network-config", "meta-data", "ssh"):
            self.assertTrue(os.path.isfile(os.path.join(boot, name)), name)
        for name in s.PI_FILES:
            self.assertEqual(read(boot, "ai-kvm", name), read(s.PI_CODE, name), name)
        self.assertEqual(read(boot, "ai-kvm", "password"), "correct-horse-battery\n")
        config = read(boot, "config.txt")
        self.assertTrue(config.startswith(REAL_CONFIG_TAIL))  # original kept
        self.assertTrue(config.rstrip().endswith("[all]\ndtoverlay=dwc2,dr_mode=peripheral"))
        self.assertEqual(read(boot, "cmdline.txt"), REAL_CMDLINE)  # untouched

    def test_configure_twice_adds_overlay_once(self):
        boot = fake_bootfs()
        s.configure_bootfs(boot, CFG)
        s.configure_bootfs(boot, CFG)
        self.assertEqual(read(boot, "config.txt").count("dr_mode=peripheral"), 1)

    def test_host_mode_line_for_cm5_does_not_count(self):
        # The stock file already has "dtoverlay=dwc2,dr_mode=host" under [cm5].
        boot = fake_bootfs()
        s.configure_bootfs(boot, CFG)
        self.assertIn("dr_mode=peripheral", read(boot, "config.txt"))

    def test_refuses_non_boot_folder(self):
        with self.assertRaisesRegex(s.SetupError, "not a Raspberry Pi boot partition"):
            s.configure_bootfs(tempfile.mkdtemp(), CFG)


class ValidationTests(unittest.TestCase):
    def test_hostname(self):
        self.assertEqual(s.validate_hostname("aikvm-2"), "aikvm-2")
        for bad in ["", "AI", "-x", "x-", "a_b", "a" * 64, "a.b"]:
            with self.subTest(bad=bad), self.assertRaises(s.SetupError):
                s.validate_hostname(bad)

    def test_user(self):
        self.assertEqual(s.validate_user("parag"), "parag")
        for bad in ["", "Parag", "1abc", "root", "pihid", "a b"]:
            with self.subTest(bad=bad), self.assertRaises(s.SetupError):
                s.validate_user(bad)

    def test_country(self):
        self.assertEqual(s.validate_country("in"), "IN")
        for bad in ["", "IND", "1N"]:
            with self.subTest(bad=bad), self.assertRaises(s.SetupError):
                s.validate_country(bad)

    def test_api_password(self):
        self.assertEqual(s.validate_api_password("x" * 12), "x" * 12)
        self.assertEqual(s.validate_api_password("with spaces inside!"), "with spaces inside!")
        for bad in [
            "short",
            "x" * 11,
            "twelve-chars\nplus",
            "pässwörd€-long-enough",
            " leading-space-pw",
            "trailing-space-pw ",
            "tab\tinside-password",
        ]:
            with self.subTest(bad=bad), self.assertRaises(s.SetupError):
                s.validate_api_password(bad)

    def test_wifi_password(self):
        self.assertEqual(s.validate_wifi_password(""), "")
        self.assertEqual(s.validate_wifi_password("12345678"), "12345678")
        for bad in ["1234567", "x" * 64]:
            with self.subTest(bad=bad), self.assertRaises(s.SetupError):
                s.validate_wifi_password(bad)

    def test_ssh_key(self):
        with tempfile.NamedTemporaryFile("w", suffix=".pub", delete=False) as f:
            f.write("not a key\n")
        with self.assertRaises(s.SetupError):
            s.read_ssh_key(f.name)
        os.remove(f.name)


class DiskSafetyTests(unittest.TestCase):
    SD = {
        "id": "disk4",
        "size": 15_819_866_112,
        "internal": False,
        "whole": True,
        "removable": True,
        "protocol": "USB",
        "name": "Mass-Storage",
        "virtual": False,
    }

    def test_sd_card_allowed(self):
        s.check_safe_target(self.SD)

    def test_refusals(self):
        for change, reason in [
            ({"internal": True}, "internal"),
            ({"whole": False}, "partition"),
            ({"virtual": True}, "virtual"),
            ({"size": 2_000_000_000_000}, "size"),
            ({"size": 0}, "size"),
        ]:
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(s.SetupError, reason):
                    s.check_safe_target(dict(self.SD, **change))

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_real_internal_disk_refused(self):
        with self.assertRaisesRegex(s.SetupError, "internal"):
            s.check_safe_target(s.describe_disk("disk0"))


class PasswordHashTests(unittest.TestCase):
    def test_sha512_crypt_matches_openssl(self):
        h = s.hash_login_password("pi-login-pass")
        self.assertTrue(h.startswith("$6$"))
        salt = h.split("$")[2]
        again = subprocess.run(
            ["openssl", "passwd", "-6", "-salt", salt, "pi-login-pass"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        self.assertEqual(h, again)


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.env = {
            "AIKVM_API_PASSWORD": "api-password-1234",
            "AIKVM_PI_PASSWORD": "pi-login-password",
            "AIKVM_WIFI_PASSWORD": "wifi-password",
        }
        os.environ.update(self.env)

    def tearDown(self):
        for k in self.env:
            os.environ.pop(k, None)

    def run_main(self, *extra):
        boot = fake_bootfs()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = s.main(
                [
                    "--configure-only",
                    boot,
                    "--hostname",
                    "aikvm",
                    "--user",
                    "parag",
                    "--no-ssh-key",
                    *extra,
                ]
            )
        return code, boot, out.getvalue()

    def test_configure_only(self):
        code, boot, out = self.run_main("--wifi-ssid", "Home", "--wifi-country", "IN")
        self.assertEqual(code, 0, out)
        self.assertEqual(read(boot, "ai-kvm", "password"), "api-password-1234\n")
        self.assertIn("wifi-password", read(boot, "network-config"))
        self.assertNotIn("pi-login-password", read(boot, "user-data"))  # only the hash
        for secret in self.env.values():
            self.assertNotIn(secret, out)  # nothing secret is printed

    def test_short_api_password_rejected(self):
        os.environ["AIKVM_API_PASSWORD"] = "short"
        code, boot, out = self.run_main("--no-wifi")
        self.assertEqual(code, 1)
        self.assertIn("at least 12", out)
        self.assertFalse(os.path.exists(os.path.join(boot, "ai-kvm")))


class FlashHelperTests(unittest.TestCase):
    def test_dd_progress_streams_raw_bytes(self):
        # dd rewrites its progress line with \r: it must reach the terminal as-is,
        # not as one new line per update.
        data = (
            b"1048576 bytes (1 MB) transferred\r2097152 bytes (2 MB) transferred\r"
            b"dd: /dev/rdisk9: Operation not permitted\n"
        )
        out = io.BytesIO()
        tail = s.stream_progress(io.BufferedReader(io.BytesIO(data)), out)
        self.assertEqual(out.getvalue(), data)
        self.assertIn("Operation not permitted", tail)
        self.assertEqual(out.getvalue().count(b"\n"), 1)

    def test_tail_is_bounded(self):
        out = io.BytesIO()
        tail = s.stream_progress(io.BytesIO(b"x" * 100000 + b"END"), out, keep=10)
        self.assertEqual(tail, "x" * 7 + "END")
        self.assertEqual(len(out.getvalue()), 100003)

    def test_flash_prints_ignore_hint_before_writing(self):
        out = io.StringIO()
        with (
            mock.patch.object(s, "run", side_effect=RuntimeError("stop before sudo")),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            with self.assertRaises(RuntimeError):
                s.flash("/nonexistent.img.xz", "disk99")
        # run() is mocked: diskutil eraseDisk never ran; it failed on the first call.
        self.assertNotIn("Ignore", out.getvalue())
        calls = []
        with (
            mock.patch.object(
                s,
                "run",
                side_effect=lambda cmd, **kw: (
                    calls.append(cmd) if cmd[0] != "sudo" else (_ for _ in ()).throw(RuntimeError())
                ),
            ),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            with self.assertRaises(RuntimeError):
                s.flash("/nonexistent.img.xz", "disk99")
        self.assertEqual(
            [c[:2] for c in calls], [["diskutil", "eraseDisk"], ["diskutil", "unmountDisk"]]
        )
        self.assertIn('Click "Ignore"', out.getvalue())

    def _busy(self, fail_times, force_ok=True):
        """A fake `run` whose plain unmount fails `fail_times` times (Spotlight busy)."""
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            if cmd[0] == "diskutil" and "force" in cmd:
                if force_ok:
                    return None
            elif cmd[0] == "diskutil" and len(calls) <= fail_times:
                pass
            else:
                return None
            raise subprocess.CalledProcessError(
                1, cmd, stderr="Unmount was dissented by PID 60703 (mdsync)"
            )

        return calls, fake

    def test_unmount_retries_while_spotlight_holds_the_volume(self):
        calls, fake = self._busy(fail_times=2)
        with (
            mock.patch.object(s, "run", side_effect=fake),
            mock.patch.object(s, "diskutil_plist", return_value={}),
            mock.patch.object(s.time, "sleep") as sleep,
        ):
            s.unmount_disk("disk99")
        self.assertEqual(calls, [["diskutil", "unmountDisk", "/dev/disk99"]] * 3)
        self.assertEqual(sleep.call_count, 2)

    def test_unmount_forces_after_retries(self):
        calls, fake = self._busy(fail_times=99)
        with (
            mock.patch.object(s, "run", side_effect=fake),
            mock.patch.object(s, "diskutil_plist", return_value={}),
            mock.patch.object(s.time, "sleep"),
        ):
            s.unmount_disk("disk99")
        self.assertEqual(calls[-1], ["diskutil", "unmountDisk", "force", "/dev/disk99"])
        self.assertEqual(len(calls), 7)

    def test_unmount_failure_is_a_clear_error(self):
        _, fake = self._busy(fail_times=99, force_ok=False)
        with (
            mock.patch.object(s, "run", side_effect=fake),
            mock.patch.object(s, "diskutil_plist", return_value={}),
            mock.patch.object(s.time, "sleep"),
            self.assertRaises(s.SetupError) as cm,
        ):
            s.unmount_disk("disk99")
        self.assertIn("mdsync", str(cm.exception))
        self.assertIn("aikvm setup sd", str(cm.exception))

    def test_stop_indexing_marks_the_volume(self):
        with tempfile.TemporaryDirectory() as vol:
            with mock.patch.object(s, "diskutil_plist", return_value={"MountPoint": vol}):
                s.stop_indexing("disk99s1")
            self.assertTrue(os.path.exists(os.path.join(vol, ".metadata_never_index")))
        with mock.patch.object(  # no mount point / diskutil failing: silently nothing
            s, "diskutil_plist", side_effect=subprocess.CalledProcessError(1, ["diskutil"])
        ):
            s.stop_indexing("disk99s1")

    def test_mount_timeout_mentions_ignore(self):
        with (
            mock.patch.object(s, "diskutil_plist", return_value={}),
            mock.patch.object(s.subprocess, "run"),
            mock.patch.object(s.time, "sleep"),
        ):
            with self.assertRaisesRegex(s.SetupError, "clicked Eject"):
                s.wait_for_mount("disk99s1", timeout=0)


class RecordSettingsTests(unittest.TestCase):
    def test_configure_only_records_device_settings(self):
        os.environ.update(
            {"AIKVM_API_PASSWORD": "api-password-1234", "AIKVM_PI_PASSWORD": "pi-login-password"}
        )
        self.addCleanup(
            lambda: [os.environ.pop(k, None) for k in ("AIKVM_API_PASSWORD", "AIKVM_PI_PASSWORD")]
        )
        with contextlib.redirect_stdout(io.StringIO()):
            code = s.main(
                [
                    "--configure-only",
                    fake_bootfs(),
                    "--hostname",
                    "kvm2",
                    "--user",
                    "parag",
                    "--no-wifi",
                    "--no-ssh-key",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(
            config.load()["device"],
            {
                "type": "pi-http",
                "host": "kvm2.local",
                "user": "parag",
                "url": "http://kvm2.local:8080",
            },
        )
        with open(config.config_file()) as f:
            self.assertNotIn("api-password-1234", f.read())


if __name__ == "__main__":
    unittest.main()
