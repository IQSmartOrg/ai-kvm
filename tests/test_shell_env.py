"""Tests for saving AIKVM_PI_URL / AIKVM_PI_PASSWORD to the shell rc file, and
reading them back without running the shell."""

import contextlib
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

import helpers  # noqa: F401  (isolates HOME)
from aikvm import shell_env
from aikvm.provisioning.pi import setup_sd

TRICKY = "p'a\"s$HOME`x`\\ !#;&|*?~ end"


def source(rc, shell="zsh"):
    """Source the rc file in a clean shell and print the two variables."""
    out = subprocess.run(
        [shell, "-f", "-c", f'source {rc}; printf "%s\\n%s" "$AIKVM_PI_URL" "$AIKVM_PI_PASSWORD"'],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.split("\n", 1)


class ShellEnvTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.rc = os.path.join(self.dir, ".zshrc")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def read(self):
        with open(self.rc) as f:
            return f.read()

    @unittest.skipUnless(shutil.which("zsh"), "zsh not installed")
    def test_tricky_password_round_trips_through_zsh(self):
        shell_env.save("http://aikvm.local:8080", TRICKY, self.rc)
        self.assertEqual(source(self.rc), ["http://aikvm.local:8080", TRICKY])

    def test_also_works_in_bash(self):
        shell_env.save("http://aikvm.local:8080", TRICKY, self.rc)
        self.assertEqual(source(self.rc, "bash")[1], TRICKY)

    def test_keeps_existing_content_and_replaces_block(self):
        with open(self.rc, "w") as f:
            f.write("export PATH=/opt/bin:$PATH\nalias ll='ls -l'")  # no trailing newline
        shell_env.save("http://a:8080", "first-password-123", self.rc)
        shell_env.save("http://b:8080", "second-password-123", self.rc)
        text = self.read()
        self.assertTrue(text.startswith("export PATH=/opt/bin:$PATH\nalias ll='ls -l'\n"))
        self.assertEqual(text.count(shell_env.BEGIN), 1)
        self.assertNotIn("first-password", text)
        self.assertIn("second-password-123", text)

    def test_block_in_the_middle_is_replaced_in_place(self):
        shell_env.save("http://a:8080", "first-password-123", self.rc)
        with open(self.rc, "a") as f:
            f.write("export AFTER=1\n")
        shell_env.save("http://a:8080", "second-password-123", self.rc)
        self.assertTrue(self.read().rstrip().endswith("export AFTER=1"))

    def test_creates_missing_file_private(self):
        shell_env.save("http://a:8080", "a-long-password", self.rc)
        self.assertEqual(stat.S_IMODE(os.stat(self.rc).st_mode), 0o600)

    def test_rejects_bad_passwords(self):
        for bad in [
            "short",
            "has-a-line\nbreak-123",
            "pässwörd€-long-enough",
            " leading-space-pw",
            "trailing-space-pw ",
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                shell_env.save("http://a:8080", bad, self.rc)
        self.assertFalse(os.path.exists(self.rc))

    def test_url_for_host(self):
        self.assertEqual(shell_env.url_for_host("aikvm.local"), "http://aikvm.local:8080")
        self.assertEqual(shell_env.url_for_host("http://10.0.0.5:9000/"), "http://10.0.0.5:9000")


class SetupIntegrationTests(unittest.TestCase):
    """setup_sd.py --configure-only --save-env writes ~/.zshrc (HOME points to a temp dir)."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.old_home = os.environ.get("HOME")
        os.environ.update(
            {
                "HOME": self.home,
                "AIKVM_API_PASSWORD": "setup-api-pass-123",
                "AIKVM_PI_PASSWORD": "pi-login",
                "AIKVM_WIFI_PASSWORD": "wifipass1",
            }
        )
        self.boot = tempfile.mkdtemp()
        for name, text in (("config.txt", "[all]\n"), ("cmdline.txt", "root=x\n")):
            with open(os.path.join(self.boot, name), "w") as f:
                f.write(text)

    def tearDown(self):
        os.environ["HOME"] = self.old_home
        for k in ("AIKVM_API_PASSWORD", "AIKVM_PI_PASSWORD", "AIKVM_WIFI_PASSWORD"):
            os.environ.pop(k, None)
        shutil.rmtree(self.home)
        shutil.rmtree(self.boot)

    def run_setup(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = setup_sd.main(
                [
                    "--configure-only",
                    self.boot,
                    "--hostname",
                    "mykvm",
                    "--user",
                    "parag",
                    "--no-wifi",
                    "--no-ssh-key",
                    *extra,
                ]
            )
        return code, out.getvalue()

    def test_save_env(self):
        code, out = self.run_setup("--save-env")
        self.assertEqual(code, 0, out)
        rc = os.path.join(self.home, ".zshrc")
        with open(rc) as f:
            text = f.read()
        self.assertIn("export AIKVM_PI_URL='http://mykvm.local:8080'", text)
        self.assertIn("export AIKVM_PI_PASSWORD='setup-api-pass-123'", text)
        self.assertNotIn("setup-api-pass-123", out)  # never printed

    def test_configure_only_does_not_save_by_default(self):
        code, _ = self.run_setup()
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".zshrc")))


class RemoveBlockTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.rc = os.path.join(self.dir, ".zshrc")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_save_then_remove_restores_file_exactly(self):
        original = "export PATH=/opt/bin:$PATH\nalias ll='ls -l'\n"
        with open(self.rc, "w") as f:
            f.write(original)
        shell_env.save("http://a:8080", "a-long-password", self.rc)
        self.assertTrue(shell_env.has_block(self.rc))
        self.assertTrue(shell_env.remove(self.rc))
        with open(self.rc) as f:
            self.assertEqual(f.read(), original)
        self.assertFalse(shell_env.has_block(self.rc))

    def test_remove_when_absent(self):
        self.assertFalse(shell_env.remove(self.rc))  # no file
        with open(self.rc, "w") as f:
            f.write("export X=1\n")
        self.assertFalse(shell_env.remove(self.rc))  # no block
        with open(self.rc) as f:
            self.assertEqual(f.read(), "export X=1\n")


class FreshStartTests(unittest.TestCase):
    """Detecting a previous setup, asking, and deleting only after the disk is confirmed."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.old_home = os.environ["HOME"]
        os.environ["HOME"] = self.home
        os.environ.pop("AIKVM_PROFILE_FILE", None)
        self.rc = os.path.join(self.home, ".zshrc")
        self.profiles = os.path.join(self.home, ".config", "ai-kvm", "profiles.json")

    def tearDown(self):
        os.environ["HOME"] = self.old_home
        for k in ("AIKVM_API_PASSWORD", "AIKVM_PI_PASSWORD", "AIKVM_WIFI_PASSWORD"):
            os.environ.pop(k, None)
        shutil.rmtree(self.home)

    def make_previous_setup(self):
        with open(self.rc, "w") as f:
            f.write("export KEEP=1\n")
        shell_env.save("http://aikvm.local:8080", "old-api-password", self.rc)
        os.makedirs(os.path.dirname(self.profiles))
        with open(self.profiles, "w") as f:
            f.write('{"http://aikvm.local:8080": {"os": "windows", "layout": "us"}}')

    def ask(self, answer, fresh=False):
        from unittest import mock

        out = io.StringIO()
        with mock.patch("builtins.input", return_value=answer), contextlib.redirect_stdout(out):
            return setup_sd.ask_fresh_start(setup_sd.existing_config(), fresh), out.getvalue()

    def test_nothing_found_means_no_question(self):
        self.assertEqual(setup_sd.existing_config(), [])
        ok, out = self.ask("n")
        self.assertTrue(ok)
        self.assertEqual(out, "")

    def test_finds_password_block_and_profiles(self):
        self.make_previous_setup()
        found = [what for what, _ in setup_sd.existing_config()]
        self.assertEqual(
            found, ["Pi address and API password", "keyboard profiles of target computers"]
        )

    def test_answers(self):
        self.make_previous_setup()
        for answer, expected in [
            ("y", True),
            ("YES", True),
            ("n", False),
            ("", False),
            ("maybe", False),
        ]:
            with self.subTest(answer=answer):
                self.assertEqual(self.ask(answer)[0], expected)
        self.assertTrue(self.ask("n", fresh=True)[0])  # --fresh skips the question

    def test_question_explains_what_is_deleted(self):
        self.make_previous_setup()
        _, out = self.ask("n")
        self.assertIn("erases the SD card", out)
        self.assertIn(self.profiles, out)
        self.assertIn("Nothing is deleted until", out)

    def test_delete(self):
        self.make_previous_setup()
        with contextlib.redirect_stdout(io.StringIO()):
            setup_sd.delete_existing_config(setup_sd.existing_config())
        self.assertFalse(os.path.exists(self.profiles))
        with open(self.rc) as f:
            self.assertEqual(f.read(), "export KEEP=1\n")
        self.assertEqual(setup_sd.existing_config(), [])

    def run_main(self, answers, *args):
        from unittest import mock

        os.environ.update(
            {
                "AIKVM_API_PASSWORD": "new-api-password",
                "AIKVM_PI_PASSWORD": "pi",
                "AIKVM_WIFI_PASSWORD": "wifipass1",
            }
        )
        out = io.StringIO()
        with (
            mock.patch("builtins.input", side_effect=answers),
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch.object(setup_sd, "hash_login_password", return_value="$6$x$y"),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            code = setup_sd.main(
                [
                    "--disk",
                    "disk99",
                    "--hostname",
                    "aikvm",
                    "--user",
                    "parag",
                    "--no-wifi",
                    "--no-ssh-key",
                    *args,
                ]
            )
        return code, out.getvalue()

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_saying_no_changes_nothing(self):
        self.make_previous_setup()
        code, out = self.run_main(["n"])
        self.assertEqual(code, 1)
        self.assertIn("existing setup is kept", out)
        self.assertTrue(shell_env.has_block(self.rc))
        self.assertTrue(os.path.exists(self.profiles))

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_yes_but_disk_not_confirmed_keeps_old_setup(self):
        # disk99 doesn't exist: the run stops at disk selection, before any deletion.
        self.make_previous_setup()
        code, out = self.run_main(["y"])
        self.assertEqual(code, 1)
        self.assertIn("disk99", out)
        self.assertTrue(shell_env.has_block(self.rc))
        self.assertTrue(os.path.exists(self.profiles))


class ReadBlockTests(unittest.TestCase):
    """aikvm serve reads the block when Claude Code wasn't started from a terminal."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.rc = os.path.join(self.dir, ".zshrc")
        self.addCleanup(shutil.rmtree, self.dir)
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in shell_env.VARS])

    def test_parses_tricky_password_without_running_the_shell(self):
        with open(self.rc, "w") as f:
            f.write("echo should-not-run > /tmp/never\n$(touch /tmp/never2)\n")
        shell_env.save("http://aikvm.local:8080", TRICKY, self.rc)
        self.assertEqual(
            shell_env.read_block(self.rc),
            {"AIKVM_PI_URL": "http://aikvm.local:8080", "AIKVM_PI_PASSWORD": TRICKY},
        )

    def test_no_block(self):
        self.assertEqual(shell_env.read_block(self.rc), {})
        with open(self.rc, "w") as f:
            f.write("export AIKVM_PI_PASSWORD='outside-the-block-123'\n")
        self.assertEqual(shell_env.read_block(self.rc), {})

    def test_environment_wins_and_block_fills_gaps(self):
        shell_env.save("http://from-block:8080", "block-password-123", self.rc)
        os.environ["AIKVM_PI_URL"] = "http://from-env:8080"
        filled = shell_env.load_into_environ(self.rc)
        self.assertEqual(filled, ["AIKVM_PI_PASSWORD"])
        self.assertEqual(os.environ["AIKVM_PI_URL"], "http://from-env:8080")
        self.assertEqual(os.environ["AIKVM_PI_PASSWORD"], "block-password-123")

    def test_password_only_block(self):
        shell_env.save(None, "serial-password-123", self.rc)
        self.assertEqual(
            shell_env.read_block(self.rc), {"AIKVM_PI_PASSWORD": "serial-password-123"}
        )


if __name__ == "__main__":
    unittest.main()
