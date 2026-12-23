"""End-to-end tests using temporary homes and a CLI that only prints its arguments."""

import fcntl
import json
import os
import pty
import select
import shlex
import sqlite3
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path
from uuid import uuid4

INSTALLER = Path(__file__).resolve().parents[1] / "install.sh"


class WrapperTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "example home"
        self.config = self.home / ".codex"
        self.entry = self.home / ".local/bin/codex"
        self.native = self.home / "upstream/bin/codex"
        for folder in (self.config, self.entry.parent, self.native.parent):
            folder.mkdir(parents=True)
        fake = [sys.executable, "-I", "-c", "import json,sys; print(json.dumps(sys.argv[1:]))"]
        self.native.write_text("#!/bin/sh\nexec " + shlex.join(fake) + ' "$@"\n')
        self.native.chmod(0o700)
        self.env = {
            "HOME": str(self.home),
            "PYTHON": sys.executable,
            "PATH": os.pathsep.join((str(self.entry.parent), str(self.native.parent), os.defpath)),
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "LANG": "en_US.UTF-8",
        }
        (self.config / "config.toml").write_text('model="example"\n')
        (self.config / "team.config.toml").write_text('model_provider="gateway"\n')

    def command(self, *args, ok=True):
        result = subprocess.run(
            args,
            check=False,
            env=self.env,
            cwd=self.home,
            text=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result

    def install(self, *args, ok=True):
        return self.command(INSTALLER, *args, ok=ok)

    def cli(self, *args):
        return json.loads(self.command("codex", *args).stdout)

    def menu(self, args, keys, expected):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 20, 92, 0, 0))
        try:
            child = subprocess.Popen(
                ["codex", *args],
                stdin=slave,
                stdout=subprocess.PIPE,
                stderr=slave,
                env=self.env,
                cwd=self.home,
            )
        finally:
            os.close(slave)
        output = b""
        sent = False
        with child:
            try:
                end = time.monotonic() + 6
                while time.monotonic() < end and child.poll() is None:
                    if not select.select([master], [], [], 0.1)[0]:
                        continue
                    try:
                        chunk = os.read(master, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    output += chunk
                    if b"Type to search" in output and not sent:
                        os.write(master, keys)
                        sent = True
                stdout, _ = child.communicate(timeout=1)
            finally:
                if child.poll() is None:
                    child.kill()
        self.assertTrue(sent, output[-400:])
        self.assertIn(b"48;2;99;168;248", output)
        self.assertIn(b"[?1049l", output)
        if expected is None:
            self.assertEqual((child.returncode, stdout), (130, b""))
        else:
            self.assertEqual(child.returncode, 0, output[-400:])
            self.assertEqual(json.loads(stdout), expected)
        return output

    def thread(self, provider, name="example", where=None):
        sid = str(uuid4())
        log = self.config / (sid + ".jsonl")
        Path(str(log) + ".zst").touch()
        db = sqlite3.connect(self.config / "state_5.sqlite")
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS threads(
            id TEXT,model_provider TEXT,source TEXT,archived INTEGER,cwd TEXT,
            rollout_path TEXT,updated_at_ms INTEGER,name TEXT,title TEXT)""")
            db.execute(
                "INSERT INTO threads VALUES(?,?,'cli',0,?,?,?,?,?)",
                (
                    sid,
                    provider,
                    str(where or self.home),
                    str(log),
                    time.time_ns() // 1000000,
                    name,
                    name,
                ),
            )
            db.commit()
        finally:
            db.close()
        return sid

    def test_install_reinstall_and_remove(self):
        self.install()
        self.install()
        self.assertEqual(self.cli("--version"), ["--version"])
        self.assertEqual(self.cli("resume", "--help"), ["resume", "--help"])
        self.install("--uninstall")
        self.assertFalse(os.path.lexists(self.entry))
        self.assertTrue(self.native.is_file())
        self.install("--uninstall")

    def test_standalone_link_and_upgrades(self):
        # The "current" link can change without reinstalling this package.
        current = self.home / "current"
        current.symlink_to(self.native.parent)
        self.entry.symlink_to("../../current/codex")
        self.install()
        self.install()
        next_version = self.home / "next"
        self.native.parent.rename(next_version)
        current.unlink()
        current.symlink_to(next_version)
        self.native = next_version / "codex"
        self.assertEqual(self.cli("-p", "default", "exec", "hello world"), ["exec", "hello world"])
        self.install("--uninstall")
        self.assertEqual(os.readlink(self.entry), "../../current/codex")
        self.assertTrue(self.entry.samefile(self.native))

    def test_respect_other_files_and_later_changes(self):
        self.entry.write_text("owned by another installer")
        self.install(ok=False)
        self.assertEqual(self.entry.read_text(), "owned by another installer")
        self.entry.unlink()
        self.install()
        self.entry.unlink()
        self.entry.symlink_to(self.native)
        self.install("--uninstall", ok=False)
        self.assertTrue(self.entry.samefile(self.native))
        other = self.home / "different-cli"
        other.touch(mode=0o700)
        self.entry.unlink()
        self.entry.symlink_to(other)
        self.install(ok=False)
        self.assertTrue(self.entry.samefile(other))

    def test_reinstall_after_native_cli_resets_entry(self):
        self.entry.symlink_to("../../upstream/bin/codex")
        self.install()
        wrapper = self.entry.resolve()
        self.assertNotEqual(wrapper, self.native)
        self.entry.unlink()
        self.entry.symlink_to(self.native)
        self.install()
        self.assertEqual(self.entry.resolve(), wrapper)
        self.assertEqual(self.cli("--version"), ["--version"])
        self.install("--uninstall")
        self.assertEqual(os.readlink(self.entry), "../../upstream/bin/codex")

    def test_existing_launcher_is_restored(self):
        legacy = self.home / ".local/share/codex-profile-picker"
        legacy.mkdir(parents=True)
        old = legacy / "codex"
        old.write_text("#!/bin/sh\nexit 55\n")
        old.chmod(0o700)
        (legacy / "install.json").write_text(json.dumps({"previous_link": str(self.native)}))
        self.entry.symlink_to(old)
        self.install()
        self.assertEqual(self.cli("--version"), ["--version"])
        self.install("--uninstall")
        self.assertTrue(self.entry.samefile(old))

    def test_missing_cli_and_custom_paths(self):
        self.env["PATH"] = os.defpath
        self.install(ok=False)
        self.assertFalse(os.path.lexists(self.entry))
        other = self.home / "alternate bin"
        out = self.install("--bin-dir", other, "--codex", self.native)
        self.assertIn("export PATH=", out.stdout)
        self.assertEqual(json.loads(self.command(other / "codex", "--help").stdout), ["--help"])
        self.install("--uninstall")
        self.assertFalse(os.path.lexists(other / "codex"))

    def test_interactive_discovery_and_cancel(self):
        self.install()
        self.menu([], b"1", [])
        self.menu(["a question"], b"\x1b[B\r", ["--profile", "team", "a question"])
        self.menu([], b"\x1b", None)
        (self.config / "review.config.toml").write_text('model_reasoning_effort="high"\n')
        self.menu([], b"rev\r", ["--profile", "review"])
        self.menu([], b"\x03", None)

    def test_noninteractive_and_forwarding(self):
        self.install()
        self.command("codex", "exec", "hello", ok=False)
        args = ["exec", "-p", "team", "--", "--profile", "a b"]
        self.assertEqual(self.cli(*args), args)
        self.assertEqual(self.cli("--profile=default", "exec", "hello"), ["exec", "hello"])
        self.assertEqual(self.cli("login", "status"), ["login", "status"])
        (self.config / "bad.config.toml").write_text("broken = [")
        self.command("codex", "-p", "bad", "exec", "test", ok=False)

    def test_read_only_resume(self):
        self.install()
        sid = self.thread("gateway", "parser-check")
        other = self.thread("openai", "elsewhere", self.config)
        state = self.config / "state_5.sqlite"
        original = state.read_bytes()
        team = ["--profile", "team"]
        self.assertEqual(self.cli("resume", sid), team + ["resume", sid])
        self.assertEqual(self.cli("resume", "--last"), team + ["resume", sid])
        self.assertEqual(self.cli("resume", "--last", "--all"), ["resume", other])
        self.assertEqual(self.cli("fork", "parser-check"), team + ["fork", sid])
        self.assertEqual(
            self.cli("exec", "resume", sid, "hi"), team + ["exec", "resume", sid, "hi"]
        )
        self.menu(["resume", "--all"], b"parser-check\r", team + ["resume", sid])
        self.menu(["resume", "--all"], b"elsewhere\r", ["resume", other])
        self.assertEqual(state.read_bytes(), original)
        self.command("codex", "resume", str(uuid4()), ok=False)

    def test_named_fork_keeps_explicit_destination(self):
        self.install()
        name = "原项目 'one'"
        sid = self.thread("openai", name, self.config)
        state = self.config / "state_5.sqlite"
        original = state.read_bytes()
        for option in (["--profile", "team"], ["--profile=team"], ["-p", "team"], ["-pteam"]):
            with self.subTest(option=option):
                tail = ["--no-daemon", "--", "keep --profile unchanged"]
                self.assertEqual(
                    self.cli(*option, "fork", name, *tail),
                    option + ["fork", sid, *tail],
                )
        self.assertEqual(self.cli("fork", "-p", "team", name), ["fork", "-p", "team", sid])
        self.assertEqual(self.cli("fork", name, "--profile=team"), ["fork", sid, "--profile=team"])
        self.assertEqual(
            self.cli("-p", "team", "exec", "fork", name, "hello"),
            ["-p", "team", "exec", "fork", sid, "hello"],
        )
        options = ["exec", "-p", "team", "--web-search", "cached", "fork", "--effort", "high"]
        self.assertEqual(self.cli(*options, name, "hello"), options + [sid, "hello"])
        self.assertEqual(self.cli("resume", sid), ["resume", sid])
        self.assertEqual(state.read_bytes(), original)
        self.assertFalse((self.config / ".profile-picker").exists())

    def test_named_fork_default_aliases_and_archived_duplicates(self):
        self.install()
        live = self.thread("gateway", "project")
        archived = self.thread("openai", "project")
        db = sqlite3.connect(self.config / "state_5.sqlite")
        try:
            db.execute("UPDATE threads SET archived=1 WHERE id=?", (archived,))
            db.commit()
        finally:
            db.close()
        self.assertEqual(self.cli("-p", "default", "fork", "project"), ["fork", live])
        self.assertEqual(self.cli("fork", "project", "-p", "openai"), ["fork", live])
        (self.config / "default.config.toml").write_text('model_provider="custom"\n')
        self.assertEqual(
            self.cli("--profile=default", "fork", "project"),
            ["--profile=default", "fork", live],
        )

    def test_named_fork_picks_source_without_changing_target(self):
        self.install()
        source = self.thread("openai", "project")
        second = self.thread("gateway", "project")
        args = ["--profile", "team", "fork", "project"]
        error = self.command("codex", *args, ok=False)
        self.assertIn("UUID", error.stderr)
        self.assertFalse(error.stdout)
        output = self.menu(args, b"openai\r", [*args[:-1], source])
        for text in ("openai", "gateway", source[-8:], second[-8:], "team"):
            self.assertIn(text.encode(), output)
        self.menu(args, second[-8:].encode() + b"\r", [*args[:-1], second])
        self.menu(args, b"\x1b", None)
        self.assertFalse((self.config / ".profile-picker").exists())

    def test_explicit_fork_passthrough(self):
        self.install()
        prefix = ["-p", "team"]
        self.assertEqual(self.cli(*prefix, "fork", "missing"), prefix + ["fork", "missing"])
        sid = self.thread("openai", "project")
        for tail in (
            ["fork"], ["fork", "--all"], ["fork", sid, "project"],
            ["fork", "--last", "project"], ["fork", "--help", "project"],
            ["fork", "unknown"], ["resume", "project"], ["exec", "--", "fork", "project"],
            ["--remote", "ws://localhost:9000", "fork", "project"],
        ):
            with self.subTest(tail=tail):
                self.assertEqual(self.cli(*prefix, *tail), prefix + tail)

    def test_shared_provider_confirmation_is_per_session(self):
        self.install()
        sid = self.thread("openai")
        other = self.thread("openai", "other")
        review = self.config / "review.config.toml"
        review.write_text('model="other"\n')
        self.command("codex", "resume", sid, ok=False)
        want = ["--profile", "review", "resume", sid]
        self.menu(["resume", sid], b"review\r", want)
        self.assertEqual(self.cli("resume", sid), want)
        self.command("codex", "resume", other, ok=False)
        review.unlink()
        self.command("codex", "resume", sid, ok=False)
        self.menu(["resume", sid], b"\r", ["resume", sid])
        self.install("--uninstall")
        self.assertTrue((self.config / ".profile-picker/choices" / (sid + ".json")).is_file())


if __name__ == "__main__":
    unittest.main()
