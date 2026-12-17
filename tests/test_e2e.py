"""End to end, all local, no hardware (see the e2e review):

1. `aikvm setup sd --configure-only <fake boot partition> --save-env` with HOME in a
   temporary folder: writes the boot files, the Pi code, the password file and
   the ~/.zshrc block.
2. The Pi server is started FROM THE FILES COPIED ONTO THE FAKE BOOT PARTITION,
   with fake HID device files and the password file from that partition.
3. The password is read back by sourcing the temporary ~/.zshrc in zsh.
4. `python -m aikvm serve` is driven over the real MCP stdio protocol with a fake
   capture PNG. The password is NOT passed in its environment: it must come from
   the ~/.zshrc block. Only the URL is overridden to point at the local server.
5. The HID reports the target would receive are checked exactly.
"""

import asyncio
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from unittest import mock

import helpers
from helpers import FakeDevices, kb, mabs
from aikvm import cli, layouts
from aikvm.keys import parse_combo

API_PASSWORD = "e2e-api-pass'word $x 123"
REAL_CONFIG_TAIL = "[cm5]\ndtoverlay=dwc2,dr_mode=host\n\n[all]\n"


@unittest.skipUnless(shutil.which("openssl"), "openssl needed for the login password hash")
class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="aikvm-e2e-home-")
        self.addCleanup(shutil.rmtree, self.home, True)
        env = mock.patch.dict(
            os.environ,
            {
                "HOME": self.home,
                "CLAUDE_CONFIG_DIR": os.path.join(self.home, ".claude"),
                "AIKVM_API_PASSWORD": API_PASSWORD,
                "AIKVM_PI_PASSWORD": "pi-login-password",
                "AIKVM_WIFI_PASSWORD": "wifi-password",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.boot = os.path.join(self.home, "bootfs")
        os.makedirs(self.boot)
        for name, text in (("config.txt", REAL_CONFIG_TAIL), ("cmdline.txt", "root=x rootwait\n")):
            with open(os.path.join(self.boot, name), "w") as f:
                f.write(text)
        self.hid = FakeDevices()
        self.addCleanup(self.hid.cleanup)

    # ---------------- steps

    def setup_sd(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(
                [
                    "setup",
                    "sd",
                    "--configure-only",
                    self.boot,
                    "--hostname",
                    "mykvm",
                    "--user",
                    "parag",
                    "--no-wifi",
                    "--no-ssh-key",
                    "--save-env",
                ]
            )
        self.assertEqual(code, 0, out.getvalue())
        self.assertNotIn(API_PASSWORD, out.getvalue())

    def start_pi_from_boot_partition(self):
        code_dir = os.path.join(self.boot, "ai-kvm")
        self.assertTrue(os.path.isfile(os.path.join(code_dir, "server.py")))
        port = helpers.free_port()
        env = {
            "PATH": os.environ["PATH"],
            "PIHID_HOST": "127.0.0.1",
            "PIHID_PORT": str(port),
            "PIHID_PASSWORD_FILE": os.path.join(code_dir, "password"),
            "PIHID_DEVICES": self.hid.write_map(os.path.join(self.home, "devices.json")),
            "PIHID_KEY_DELAY_MS": "0",
            # INFO: the "listening on ..." line shows up in the failure message.
            "PIHID_LOG": "INFO",
        }
        log_path = os.path.join(self.home, "pi-server.log")
        log = open(log_path, "wb")  # noqa: SIM115  (closed by addCleanup)
        self.addCleanup(log.close)

        def server_output():
            with open(log_path, "rb") as f:
                return f.read().decode(errors="replace")[-4000:]

        # Runs the copied server.py, which imports the copied hid.py and keymap.py.
        proc = subprocess.Popen(
            [sys.executable, os.path.join(code_dir, "server.py")],
            cwd=code_dir,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=log,  # a file, not a pipe: a full pipe would stall the server
        )
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.terminate)
        url = f"http://127.0.0.1:{port}"
        started = time.monotonic()
        # Generous: a cold CI runner can take a while to start a new Python.
        deadline = started + 60
        while True:
            req = urllib.request.Request(
                f"{url}/health", headers={"Authorization": f"Bearer {API_PASSWORD}"}
            )
            try:
                with urllib.request.urlopen(req, timeout=2) as r:
                    self.assertTrue(json.loads(r.read())["ok"])
                return url
            except OSError as e:
                if proc.poll() is not None:
                    self.fail("Pi server exited:\n" + server_output())
                if time.monotonic() > deadline:
                    err = server_output() or "(nothing)"
                    self.fail(
                        f"Pi server did not answer on {url} within "
                        f"{time.monotonic() - started:.0f} s (last error: {e!r}).\n"
                        f"Server output:\n{err}"
                    )
                time.sleep(0.2)

    def password_from_zshrc(self):
        out = subprocess.run(
            [
                "zsh",
                "-f",
                "-c",
                'source "$HOME/.zshrc"; printf "%s\\n%s" "$AIKVM_PI_URL" "$AIKVM_PI_PASSWORD"',
            ],
            env={"HOME": self.home, "PATH": os.environ["PATH"]},
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.split("\n", 1)

    async def drive_mcp(self, url, png):
        from mcp import StdioServerParameters
        from mcp.client.session import ClientSession
        from mcp.client.stdio import stdio_client

        env = {
            "HOME": self.home,
            "PATH": os.environ["PATH"],
            "AIKVM_PI_URL": url,
            "AIKVM_CAPTURE_FAKE": png,
        }
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "aikvm", "serve"], env=env, cwd=self.home
        )
        results = {}
        with open(os.devnull, "w") as errlog:
            async with stdio_client(params, errlog=errlog) as (r, w), ClientSession(r, w) as s:
                await s.initialize()

                async def call(name, args=None):
                    res = await s.call_tool(name, args or {})
                    self.assertFalse(res.isError, f"{name}: {res.content}")
                    return res

                st = await call("get_device_status")
                results["status"] = json.loads(st.content[0].text)
                shot = await call("get_screen")
                results["screen"] = [c.type for c in shot.content]
                self.hid.clear()
                await call("run_layout_probe")
                results["probe_reports"] = self.pressed()
                expected_line = " ".join(layouts.probe_expected(layouts.EN_IN_WINDOWS))
                chk = await call("check_layout_probe", {"observed": expected_line})
                results["verdict"] = json.loads(chk.content[0].text)["verdict"]
                await call(
                    "set_keyboard_profile",
                    {
                        "os": "windows",
                        "layout": "en-IN",
                        "verified": True,
                        "method": "notepad-test",
                        "language_indicator": "ENG IN",
                    },
                )
                self.hid.clear()
                await call("type_text", {"text": "₹1"})
                results["typed"] = self.pressed()
                self.hid.clear()
                await call("click", {"x": 10, "y": 10})
                results["click"] = [mabs(r)[:3] for r in self.hid.reports("mouse_abs")]
        return results

    def pressed(self):
        return [r for r in (kb(x) for x in self.hid.reports("keyboard")) if r[1]]

    # ---------------- the test

    @unittest.skipUnless(shutil.which("zsh"), "zsh not installed")
    def test_setup_to_hid_reports(self):
        self.setup_sd()
        with open(os.path.join(self.boot, "ai-kvm", "password")) as f:
            self.assertEqual(f.read(), API_PASSWORD + "\n")

        url = self.start_pi_from_boot_partition()

        self.assertEqual(self.password_from_zshrc(), ["http://mykvm.local:8080", API_PASSWORD])

        png = os.path.join(self.home, "frame.png")
        with open(png, "wb") as f:
            f.write(helpers.make_png(200, 100))
        r = asyncio.run(self.drive_mcp(url, png))

        st = r["status"]
        self.assertTrue(st["device"]["ok"], st)
        self.assertEqual((st["device"]["type"], st["device"]["address"]), ("pi-http", url))
        self.assertTrue(all(st["device"]["details"]["devices"].values()))
        self.assertTrue(st["capture"]["ok"])
        self.assertEqual(st["keyboard_profile"]["status"], "not_configured")
        self.assertEqual(r["screen"], ["image", "text"])

        probe = layouts.probe_key_sequence() + ["enter"]
        expected = [(c.modifiers, list(c.keys)) for c in map(parse_combo, probe)]
        self.assertEqual(r["probe_reports"], expected)
        self.assertEqual(r["verdict"], "matches en-IN (English (India)) exactly")

        self.assertEqual(r["typed"], [(0x40, [0x21]), (0x00, [0x1E])])  # AltGr+4 = ₹, then 1
        x, y = round(10 * 32767 / 199), round(10 * 32767 / 99)
        self.assertEqual(r["click"], [(0, x, y), (1, x, y), (0, x, y)])

        with open(os.path.join(self.home, ".config", "ai-kvm", "profiles.json")) as f:
            profiles = json.load(f)
        self.assertEqual(list(profiles), [f"pi-http:{url}"])
        self.assertEqual(profiles[f"pi-http:{url}"]["layout"], "en-IN")


if __name__ == "__main__":
    unittest.main()
