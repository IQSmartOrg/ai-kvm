"""The `aikvm` command: argument parsing, setup claude (mocked `claude` CLI, plus an
opt-in run against the real CLI in an isolated CLAUDE_CONFIG_DIR), uninstall,
doctor, serve's ~/.zshrc fallback, and the handy device commands.

Every test runs with HOME and CLAUDE_CONFIG_DIR in temporary folders (helpers.py).
"""

import asyncio
import contextlib
import hashlib
import io
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import helpers
from aikvm import claude_integration as ci
from aikvm import cli, config, doctor, profile, shell_env
from aikvm.checks import FAIL, OK, WARN, Check

PASSWORD = "cli-test-password-123"


def run_cli(*argv, stdin=None):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class TempHome(unittest.TestCase):
    """A fresh HOME (and CLAUDE_CONFIG_DIR) per test."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="aikvm-cli-home-")
        self.env = mock.patch.dict(
            os.environ, {"HOME": self.home, "CLAUDE_CONFIG_DIR": os.path.join(self.home, ".claude")}
        )
        self.env.start()
        for k in [
            k for k in os.environ if k.startswith("AIKVM_") and not k.startswith("AIKVM_TEST_")
        ]:
            del os.environ[k]
        self.addCleanup(self.env.stop)
        self.addCleanup(shutil.rmtree, self.home, True)

    def path(self, *parts):
        return os.path.join(self.home, *parts)

    def write(self, rel, text):
        p = self.path(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
        return p

    def tree(self):
        """{relative path: sha256} of everything under HOME."""
        out = {}
        for root, dirs, files in os.walk(self.home):
            for name in dirs + files:
                p = os.path.join(root, name)
                rel = os.path.relpath(p, self.home)
                if os.path.isfile(p):
                    with open(p, "rb") as f:
                        out[rel] = hashlib.sha256(f.read()).hexdigest()
                else:
                    out[rel] = "dir"
        return out


# ---------------------------------------------------------------- parsing


class ParserTests(unittest.TestCase):
    def parse(self, *argv):
        return cli.build_parser().parse_args(list(argv))

    def test_every_subcommand(self):
        cases = [
            (
                ["setup", "--hostname", "kvm", "--no-wifi", "--skip-claude"],
                cli.cmd_setup,
                {"setup_step": None, "hostname": "kvm", "no_wifi": True, "skip_claude": True},
            ),
            (
                ["setup", "device", "--device-type", "serial-bridge", "--port", "/dev/cu.x"],
                cli.cmd_setup,
                {"setup_step": "device", "device_type": "serial-bridge", "port": "/dev/cu.x"},
            ),
            (
                ["setup", "sd", "--disk", "disk4", "--fresh"],
                cli.cmd_setup,
                {"setup_step": "sd", "disk": "disk4", "fresh": True, "device_type": "pi-http"},
            ),
            (
                ["setup", "sd", "--configure-only", "/Volumes/bootfs", "--save-env"],
                cli.cmd_setup,
                {"configure_only": "/Volumes/bootfs", "save_env": True},
            ),
            (
                ["setup", "password", "--host", "kvm.local"],
                cli.cmd_setup,
                {"setup_step": "password", "host": "kvm.local"},
            ),
            (
                ["setup", "claude", "--method", "mcp", "--command", "/x/aikvm"],
                cli.cmd_setup,
                {"setup_step": "claude", "method": "mcp", "command": "/x/aikvm"},
            ),
            (
                ["uninstall", "--yes", "--dry-run", "--keep-cache"],
                cli.cmd_uninstall,
                {"yes": True, "dry_run": True, "keep_cache": True},
            ),
            (["doctor"], cli.cmd_doctor, {}),
            (["status"], cli.cmd_doctor, {}),
            (["serve"], cli.cmd_serve, {}),
            (["screenshot"], cli.cmd_screenshot, {"out": "frame.png"}),
            (["screenshot", "x.png"], cli.cmd_screenshot, {"out": "x.png"}),
            (["devices"], cli.cmd_devices, {}),
            (["smoke"], cli.cmd_smoke, {}),
            (
                ["click", "10", "20.5", "--frame", "1280x800", "--button", "right", "--count", "2"],
                cli.cmd_click,
                {"x": 10.0, "y": 20.5, "frame": (1280, 800), "button": "right", "count": 2},
            ),
            (["type", "héllo", "--layout", "us"], cli.cmd_type, {"text": "héllo", "layout": "us"}),
            (["press", "ctrl+a", "backspace"], cli.cmd_press, {"keys": ["ctrl+a", "backspace"]}),
            (["release"], cli.cmd_release, {}),
            (["profile", "show"], cli.cmd_profile, {"action": "show"}),
            (["profile", "reset"], cli.cmd_profile, {"action": "reset"}),
            (["pi", "ssh"], cli.cmd_pi, {"pi_cmd": "ssh"}),
            (
                ["pi", "logs", "-f", "--install"],
                cli.cmd_pi,
                {"pi_cmd": "logs", "follow": True, "install": True},
            ),
            (["version"], cli.cmd_version, {}),
        ]
        for argv, func, values in cases:
            with self.subTest(argv=argv):
                a = self.parse(*argv)
                self.assertIs(a.func, func)
                for k, v in values.items():
                    self.assertEqual(getattr(a, k), v, k)

    def test_bad_arguments(self):
        for argv in (
            ["click", "1", "2"],
            ["click", "1", "2", "--frame", "big"],
            ["profile", "delete"],
            ["pi"],
            ["setup", "--device-type", "usb-magic"],
            ["setup", "claude", "--method", "magic"],
        ):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    self.parse(*argv)

    def test_no_command_prints_help(self):
        code, out, _ = run_cli()
        self.assertEqual(code, 2)
        self.assertIn("aikvm setup", out)

    def test_version(self):
        code, out, _ = run_cli("version")
        self.assertEqual(code, 0)
        self.assertIn("aikvm 0.", out)


# ---------------------------------------------------------------- setup claude (mocked CLI)


class FakeClaude:
    """Stands in for subprocess.run of the claude CLI and records the calls."""

    def __init__(self, fail=()):
        self.calls = []
        self.fail = fail
        self.installed = set()

    def __call__(self, cmd, **kw):
        args = cmd[1:]
        self.calls.append(args)
        rc = 1 if any(args[: len(f)] == list(f) for f in self.fail) else 0
        out = ""
        if args[:2] == ["plugin", "install"] and rc == 0:
            self.installed.add(args[2])
        if args[:2] == ["plugin", "list"]:
            out = json.dumps([{"id": i} for i in self.installed])
        return subprocess.CompletedProcess(cmd, rc, out, "boom" if rc else "")


class SetupClaudeTests(TempHome):
    def setUp(self):
        super().setUp()
        self.claude = FakeClaude()
        for p in (
            mock.patch.object(ci, "claude_cli", return_value="/fake/bin/claude"),
            mock.patch.object(ci.subprocess, "run", side_effect=self.claude),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.exe = self.write("bin/aikvm", "#!/bin/sh\n")

    def test_plugin_install(self):
        code, out, err = run_cli("setup", "claude", "--command", self.exe)
        self.assertEqual(code, 0, err)
        mdir = self.path(".local", "share", "ai-kvm", "marketplace")
        pdir = os.path.join(mdir, "plugins", "ai-kvm")
        self.assertEqual(
            self.claude.calls,
            [
                ["plugin", "validate", pdir],
                ["plugin", "validate", mdir],
                ["plugin", "marketplace", "add", mdir],
                ["plugin", "install", "ai-kvm@ai-kvm-local", "--scope", "user"],
            ],
        )
        with open(os.path.join(pdir, ".mcp.json")) as f:
            mcp = json.load(f)
        self.assertEqual(mcp, {"mcpServers": {"ai-kvm": {"command": self.exe, "args": ["serve"]}}})
        self.assertTrue(os.path.isabs(mcp["mcpServers"]["ai-kvm"]["command"]))
        with open(os.path.join(pdir, "skills", "setup", "SKILL.md")) as f:
            skill = f.read()
        self.assertTrue(skill.startswith("---\nname: setup\n"))
        self.assertIn("MANDATORY", skill)
        with open(os.path.join(mdir, ".claude-plugin", "marketplace.json")) as f:
            market = json.load(f)
        self.assertEqual(market["plugins"][0]["source"], "./plugins/ai-kvm")
        rec = config.load()["claude"]
        self.assertEqual(
            (rec["method"], rec["plugin"], rec["command"]),
            ("plugin", "ai-kvm@ai-kvm-local", [self.exe, "serve"]),
        )
        self.assertIn("/ai-kvm:setup", out)
        self.assertEqual(ci.status()[0], True)

    def test_fallback_to_mcp_add_when_plugin_fails(self):
        self.claude.fail = [("plugin", "install")]
        code, out, err = run_cli("setup", "claude", "--command", self.exe)
        self.assertEqual(code, 0, err)
        self.assertIn(
            ["mcp", "add", "--scope", "user", "ai-kvm", "--", self.exe, "serve"], self.claude.calls
        )
        self.assertIn(["plugin", "marketplace", "remove", "ai-kvm-local"], self.claude.calls)
        skill = self.path(".claude", "skills", "ai-kvm-setup", "SKILL.md")
        with open(skill) as f:
            self.assertTrue(f.read().startswith("---\nname: ai-kvm-setup\n"))
        self.assertEqual(config.load()["claude"]["method"], "mcp")
        self.assertFalse(os.path.exists(self.path(".local", "share", "ai-kvm", "marketplace")))

    def test_plugin_only_reports_failure(self):
        self.claude.fail = [("plugin", "marketplace", "add")]
        code, _, err = run_cli("setup", "claude", "--method", "plugin", "--command", self.exe)
        self.assertEqual(code, 1)
        self.assertIn("failed", err)
        self.assertNotIn("claude", config.load())

    def test_rerun_removes_previous_install_first(self):
        run_cli("setup", "claude", "--command", self.exe)
        self.claude.calls.clear()
        run_cli("setup", "claude", "--method", "mcp", "--command", self.exe)
        self.assertEqual(
            self.claude.calls[:2],
            [
                ["plugin", "uninstall", "ai-kvm@ai-kvm-local", "--scope", "user"],
                ["plugin", "marketplace", "remove", "ai-kvm-local"],
            ],
        )
        self.assertEqual(config.load()["claude"]["method"], "mcp")

    def test_no_claude_cli(self):
        with mock.patch.object(ci, "claude_cli", return_value=None):
            code, _, err = run_cli("setup", "claude")
        self.assertEqual(code, 1)
        self.assertIn("not found", err)

    def test_command_resolution_is_absolute(self):
        cmd = ci.aikvm_command()
        self.assertTrue(os.path.isabs(cmd[0]))
        self.assertEqual(cmd[-1], "serve")


@unittest.skipUnless(
    os.environ.get("AIKVM_TEST_REAL_CLAUDE") == "1" and shutil.which("claude"),
    "set AIKVM_TEST_REAL_CLAUDE=1 to run against the real claude CLI "
    "(isolated in a temporary CLAUDE_CONFIG_DIR and HOME)",
)
class RealClaudeIsolatedTests(TempHome):
    def real_files(self):
        real_home = pwd.getpwuid(os.getuid()).pw_dir
        out = {}
        for rel in (
            ".claude.json",
            ".claude/plugins/known_marketplaces.json",
            ".claude/plugins/installed_plugins.json",
            ".claude/settings.json",
        ):
            p = os.path.join(real_home, rel)
            if os.path.exists(p):
                with open(p, "rb") as f:
                    out[rel] = hashlib.sha256(f.read()).hexdigest()
        return out

    def test_install_status_uninstall(self):
        before = self.real_files()
        self.assertEqual(
            ci.run_claude(["plugin", "marketplace", "list", "--json"]).stdout.strip(),
            "[]",
            "not isolated: refusing to continue",
        )
        rec = ci.install(command=[sys.executable, "-m", "aikvm", "serve"], say=lambda *_: None)
        self.assertEqual(rec["method"], "plugin")
        self.assertEqual(ci.status(rec)[0], True, ci.status(rec))
        out = ci.run_claude(["mcp", "list"]).stdout
        self.assertIn("plugin:ai-kvm:ai-kvm", out)
        code, _, err = run_cli("uninstall", "--yes")
        self.assertEqual(code, 0, err)
        self.assertNotIn("ai-kvm", ci.run_claude(["plugin", "list", "--json"]).stdout)
        self.assertEqual(
            ci.run_claude(["plugin", "marketplace", "list", "--json"]).stdout.strip(), "[]"
        )
        self.assertEqual(self.real_files(), before)


# ---------------------------------------------------------------- uninstall


class UninstallTests(TempHome):
    def setUp(self):
        super().setUp()
        self.claude = FakeClaude()
        for p in (
            mock.patch.object(ci, "claude_cli", return_value="/fake/bin/claude"),
            mock.patch.object(ci.subprocess, "run", side_effect=self.claude),
        ):
            p.start()
            self.addCleanup(p.stop)
        # Things that are NOT ours and must survive.
        self.write(".zshrc", "export KEEP=1\nalias ll='ls -l'\n")
        self.write(".claude/skills/other-skill/SKILL.md", "---\nname: other\n---\n")
        self.write("Library/Caches/other-app/x", "x")
        self.write(".config/other-app/config.json", "{}")
        self.write(".local/share/other-app/x", "x")
        self.keep = self.tree()
        # Things setup created.
        shell_env.save("http://aikvm.local:8080", PASSWORD)
        profile.save("pi-http:http://aikvm.local:8080", "windows", "us", True, "test")
        self.write("Library/Caches/ai-kvm/2025-raspios.img.xz", "image")

    def install_plugin(self):
        exe = self.write("bin/aikvm", "")
        with contextlib.redirect_stdout(io.StringIO()):
            ci.install(command=[exe, "serve"], say=lambda *_: None)
        self.claude.calls.clear()

    def test_dry_run_changes_nothing(self):
        self.install_plugin()
        before = self.tree()
        code, out, _ = run_cli("uninstall", "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.claude.calls, [])
        for item in (
            "ai-kvm@ai-kvm-local",
            ".zshrc",
            "Library/Caches/ai-kvm",
            ".config/ai-kvm",
            ".local/share/ai-kvm",
            "Dry run",
        ):
            self.assertIn(item, out)
        self.assertIn("uv tool uninstall ai-kvm", out)

    def test_no_without_yes(self):
        self.install_plugin()
        before = self.tree()
        with mock.patch("builtins.input", return_value="n"):
            code, out, _ = run_cli("uninstall")
        self.assertEqual(code, 1)
        self.assertEqual(self.tree(), before)

    def test_yes_removes_exactly_what_setup_created(self):
        self.install_plugin()
        code, out, err = run_cli("uninstall", "--yes")
        self.assertEqual(code, 0, err)
        self.assertEqual(
            self.claude.calls,
            [
                ["plugin", "uninstall", "ai-kvm@ai-kvm-local", "--scope", "user"],
                ["plugin", "marketplace", "remove", "ai-kvm-local"],
            ],
        )
        after = self.tree()
        after.pop("bin/aikvm", None)
        after.pop("bin", None)
        self.assertEqual(after, self.keep)  # only our things are gone, ours all gone
        with open(self.path(".zshrc")) as f:
            self.assertEqual(f.read(), "export KEEP=1\nalias ll='ls -l'\n")

    def test_mcp_method_and_keep_cache(self):
        exe = self.write("bin/aikvm", "")
        self.claude.fail = [("plugin", "install")]
        with contextlib.redirect_stdout(io.StringIO()):
            ci.install(command=[exe, "serve"], say=lambda *_: None)
        self.claude.calls.clear()
        self.assertTrue(os.path.exists(self.path(".claude/skills/ai-kvm-setup/SKILL.md")))
        code, _, err = run_cli("uninstall", "--yes", "--keep-cache")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.claude.calls, [["mcp", "remove", "ai-kvm", "--scope", "user"]])
        self.assertFalse(os.path.exists(self.path(".claude/skills/ai-kvm-setup")))
        self.assertTrue(os.path.exists(self.path(".claude/skills/other-skill/SKILL.md")))
        self.assertTrue(os.path.exists(self.path("Library/Caches/ai-kvm/2025-raspios.img.xz")))
        self.assertFalse(os.path.exists(self.path(".config/ai-kvm")))

    def test_nothing_installed(self):
        shell_env.remove()
        shutil.rmtree(self.path(".config", "ai-kvm"))
        shutil.rmtree(self.path("Library", "Caches", "ai-kvm"))
        code, out, _ = run_cli("uninstall", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Nothing from ai-kvm found", out)
        self.assertEqual(self.tree(), self.keep)


# ---------------------------------------------------------------- doctor


class DoctorTests(TempHome):
    def test_format_and_exit_codes(self):
        lines = []
        code = doctor.main(
            lines.append,
            [Check("Python", OK, "3.13"), Check("uv", WARN, "not found", "brew install uv")],
        )
        self.assertEqual(code, 0)
        self.assertEqual(lines[0], "[ok] Python: 3.13")
        self.assertEqual(lines[1], "[!] uv: not found\n      fix: brew install uv")
        self.assertIn("1 warning", lines[-1])
        lines = []
        code = doctor.main(
            lines.append,
            [
                Check("ffmpeg", FAIL, "not found", "brew install ffmpeg"),
                Check("Python", OK, "3.13", "never shown"),
            ],
        )
        self.assertEqual(code, 1)
        self.assertNotIn("never shown", "\n".join(lines))
        self.assertIn("1 problem(s) to fix", lines[-1])
        self.assertEqual(doctor.main(lines.append, [Check("a", OK)]), 0)

    def test_all_ok_with_fake_backends(self):
        png = self.write("f.png", "")
        with open(png, "wb") as f:
            f.write(helpers.make_png(64, 32))
        config.update(
            device={"type": "fake"},
            capture={"type": "fake", "path": png},
            claude={"method": "mcp", "command": [png, "serve"]},
        )
        profile.save("fake:fake", "windows", "us", True, "test")
        with (
            mock.patch.object(doctor, "check_claude", return_value=Check("Claude Code CLI", OK)),
            mock.patch.object(ci, "status", return_value=(True, "registered")),
            mock.patch.object(doctor.shutil, "which", return_value="/x/uv"),
        ):
            code, out, _ = run_cli("doctor")
        self.assertEqual(code, 0, out)
        self.assertIn("[ok] Input device type: fake", out)
        self.assertIn("[ok] Device reachable, password accepted: fake:fake", out)
        self.assertIn("[ok] Capture device: fake:", out)
        self.assertIn("[ok] Keyboard profile: windows, us", out)
        self.assertNotIn("Device password", out)  # the fake device needs none

    def test_missing_pieces_fail_with_fixes(self):
        config.update(capture={"type": "fake", "path": "/nonexistent.png"})
        with mock.patch.object(ci, "claude_cli", return_value=None):
            code, out, _ = run_cli("status")
        self.assertEqual(code, 1)
        self.assertIn(
            "[x] Claude Code integration: not installed\n      fix: aikvm setup claude", out
        )
        self.assertIn("[x] Device password", out)
        self.assertIn("fix: aikvm setup password", out)
        self.assertIn("[x] Capture device", out)

    def test_untested_backend_is_flagged(self):
        config.update(device={"type": "serial-bridge", "port": "/dev/nonexistent"})
        check, _, _ = doctor.check_device_type()
        self.assertEqual(check.status, WARN)
        self.assertIn("UNTESTED", check.detail)

    def test_device_with_local_pi(self):
        pi = helpers.LocalPi(PASSWORD)
        self.addCleanup(pi.close)
        shell_env.save(pi.url, PASSWORD)
        from aikvm import devices

        dtype, settings = devices.selected()
        checks = doctor.check_device(dtype, settings)
        self.assertEqual(checks[0].status, OK, checks[0].line())
        self.assertEqual(checks[1].status, FAIL)  # no real USB controller here
        self.assertIn("aikvm pi logs", checks[1].fix)
        shell_env.save(pi.url, "wrong-password-0000")
        checks = doctor.check_device(dtype, settings)
        self.assertIn("differs", checks[0].fix)


# ---------------------------------------------------------------- serve falls back to ~/.zshrc


class ServeFallbackTests(TempHome):
    def test_serve_reads_the_zshrc_block(self):
        from mcp import StdioServerParameters
        from mcp.client.session import ClientSession
        from mcp.client.stdio import stdio_client

        pi = helpers.LocalPi(PASSWORD)
        self.addCleanup(pi.close)
        shell_env.save(pi.url, PASSWORD)  # only in ~/.zshrc, not in the environment
        png = self.path("f.png")
        with open(png, "wb") as f:
            f.write(helpers.make_png(80, 60))
        env = {"HOME": self.home, "AIKVM_CAPTURE_FAKE": png, "PATH": os.environ["PATH"]}
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "aikvm", "serve"], env=env, cwd=self.home
        )

        async def go():
            with open(os.devnull, "w") as errlog:
                async with stdio_client(params, errlog=errlog) as (r, w):
                    async with ClientSession(r, w) as s:
                        await s.initialize()
                        st = await s.call_tool("get_device_status", {})
                        return json.loads(st.content[0].text)

        st = asyncio.run(go())
        self.assertTrue(st["device"]["ok"], st)
        self.assertEqual(st["device"]["address"], pi.url)
        self.assertEqual(st["device"]["type"], "pi-http")


# ---------------------------------------------------------------- device commands


class DeviceCommandTests(TempHome):
    def setUp(self):
        super().setUp()
        config.update(device={"type": "fake"})

    def test_click_type_press_release_smoke(self):
        self.assertEqual(run_cli("click", "10", "10", "--frame", "100x50")[0], 0)
        self.assertEqual(run_cli("click", "100", "10", "--frame", "100x50")[0], 1)  # outside
        code, _, err = run_cli("type", "hello")
        self.assertEqual(code, 1)
        self.assertIn("/ai-kvm:setup", err)  # no profile yet
        self.assertEqual(run_cli("type", "hello", "--layout", "us")[0], 0)
        self.assertEqual(run_cli("press", "ctrl+a", "backspace")[0], 0)
        self.assertEqual(run_cli("press", "ctrl+banana")[0], 1)
        self.assertEqual(run_cli("release")[0], 0)
        code, out, _ = run_cli("smoke")
        self.assertEqual(code, 0, out)
        self.assertIn("PASS", out)

    def test_profile_show_and_reset(self):
        self.assertEqual(run_cli("profile", "show")[0], 1)
        profile.save("fake:fake", "mac", "us", True, "test")
        code, out, _ = run_cli("profile", "show")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["os"], "mac")
        self.assertEqual(run_cli("profile", "reset")[0], 0)
        self.assertIsNone(profile.load("fake:fake"))

    def test_setup_with_manual_device_type(self):
        code, out, _ = run_cli("setup", "--device-type", "serial-bridge", "--skip-claude")
        self.assertEqual(code, 0)
        self.assertIn("UNTESTED", out)
        self.assertEqual(config.load()["device"]["type"], "serial-bridge")

    def test_setup_password_non_interactive(self):
        config.update(device={"type": "pi-http", "host": "kvm.local", "user": "me"})
        os.environ["AIKVM_API_PASSWORD"] = PASSWORD
        with mock.patch.object(sys.stdin, "isatty", return_value=False):
            code, out, err = run_cli("setup", "password")
        self.assertEqual(code, 0, err)
        self.assertEqual(
            shell_env.read_block(),
            {"AIKVM_PI_URL": "http://kvm.local:8080", "AIKVM_PI_PASSWORD": PASSWORD},
        )
        self.assertNotIn(PASSWORD, out + err)
        os.environ["AIKVM_API_PASSWORD"] = "pässwörd€-long-enough"
        with mock.patch.object(sys.stdin, "isatty", return_value=False):
            self.assertEqual(run_cli("setup", "password")[0], 1)

    def test_pi_ssh_and_logs(self):
        config.update(device={"type": "pi-http", "host": "kvm.local", "user": "me"})
        calls = []
        from aikvm.provisioning import pi

        with mock.patch.object(
            pi.subprocess, "call", side_effect=lambda a: calls.append(a) or 0
        ) as call:
            self.assertEqual(run_cli("pi", "ssh")[0], 0)
            self.assertEqual(run_cli("pi", "logs")[0], 0)
            self.assertEqual(run_cli("pi", "logs", "-f")[0], 0)
            self.assertEqual(run_cli("pi", "logs", "--install")[0], 0)
        self.assertEqual(call.call_count, 4)
        self.assertEqual(calls[0], ["ssh", "me@kvm.local"])
        self.assertEqual(
            calls[1], ["ssh", "me@kvm.local", "-t", "journalctl -u pihid-server --no-pager -n 200"]
        )
        self.assertIn("-f", calls[2][-1])
        self.assertIn("ai-kvm-install.log", calls[3][-1])

    def test_pi_commands_refuse_other_devices(self):
        code, _, err = run_cli("pi", "ssh")
        self.assertEqual(code, 1)
        self.assertIn("not a Raspberry Pi", err)

    def test_screenshot_and_devices_with_fake_capture(self):
        png = self.path("in.png")
        with open(png, "wb") as f:
            f.write(helpers.make_png(40, 30))
        config.update(capture={"type": "fake", "path": png})
        out_png = self.path("out.png")
        code, out, _ = run_cli("screenshot", out_png)
        self.assertEqual(code, 0)
        self.assertIn("40x30", out)
        code, out, _ = run_cli("devices")
        self.assertEqual(code, 0)
        self.assertIn("Will use: fake:", out)


if __name__ == "__main__":
    unittest.main()
