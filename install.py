"""Install a per-user launcher and keep the original command recoverable."""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP = Path.home() / ".local/share/codex-profile-wrapper"
LAUNCHER = APP / "codex"
MANIFEST = APP / "install.json"
SOURCES = ("cli.py", "picker.py")
MANAGED = {*SOURCES, "codex"}


def fail(msg):
    raise SystemExit(f"codex-profile-wrapper · {msg}")


def absolute(path):
    # Preserve the stable "current" symlink of the standalone Codex installer.
    return Path(os.path.abspath(Path(path).expanduser()))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def installation():
    if not os.path.lexists(APP):
        return None
    if APP.is_symlink() or not APP.is_dir() or MANIFEST.is_symlink() or not MANIFEST.is_file():
        fail(f"Unrecognized installation at {APP}. No files changed.")
    info = json.loads(MANIFEST.read_text())
    if info.get("product") != APP.name or {p.name for p in APP.iterdir()} != MANAGED | {
        MANIFEST.name
    }:
        fail(f"Unexpected files at {APP}. Inspect them before continuing.")
    for name in MANAGED:
        path = APP / name
        if path.is_symlink() or not path.is_file() or digest(path) != info["sha256"].get(name):
            fail(f"{path} has changed. Back up local edits before continuing.")
    entry = Path(info["entry"])
    if not entry.is_absolute() or entry.name != "codex" or not entry.is_symlink():
        fail(f"The command at {entry} has changed. It was left untouched.")
    return info


def link_to(entry, target):
    """Replace a symlink atomically, including when its old target was relative."""
    with tempfile.TemporaryDirectory(dir=entry.parent) as temp:
        link = Path(temp) / "codex"
        link.symlink_to(target)
        os.replace(link, entry)


def uninstall(info):
    if info is None:
        print("Already uninstalled.")
        return
    entry = Path(info["entry"])
    if os.readlink(entry) != str(LAUNCHER):
        fail(f"The command at {entry} has changed. It was left untouched.")
    if info["previous"] is None:
        entry.unlink()
    else:
        link_to(entry, info["previous"])
    for name in MANAGED:
        (APP / name).unlink()
    MANIFEST.unlink()
    APP.rmdir()
    print("Uninstalled. Codex settings, sessions and saved choices were preserved.")


def native_path(option, info, entry, previous):
    found = option or (info or {}).get("native") or shutil.which("codex")
    if not found:
        fail("Install Codex CLI first or pass --codex /path/to/codex.")
    native = absolute(found)
    if not info and previous is not None and (
        native == entry or (entry.exists() and native.exists() and entry.samefile(native))
    ):
        native = absolute(entry.parent / previous)
    # A pre-release launcher may already be linked into the same bin directory.
    legacy = APP.parent / "codex-profile-picker"
    if native == legacy / "codex" and (legacy / "install.json").is_file():
        native = absolute(json.loads((legacy / "install.json").read_text())["previous_link"])
    if (
        native == entry
        or native == LAUNCHER
        or not native.is_file()
        or not os.access(native, os.X_OK)
    ):
        fail(f"Cannot run {native}. Pass --codex /path/to/codex.")
    if (LAUNCHER.exists() and native.samefile(LAUNCHER)) or APP in native.resolve().parents:
        fail("Refusing to launch the wrapper recursively.")
    return native


def install(args, info):
    directory = args.bin_dir or (Path(info["entry"]).parent if info else Path.home() / ".local/bin")
    entry = absolute(directory) / "codex"
    if info and str(entry) != info["entry"]:
        fail("Uninstall first to change --bin-dir.")
    if entry == LAUNCHER or APP in entry.resolve(strict=False).parents and not info:
        fail("Choose a bin directory outside the application directory.")
    if os.path.lexists(entry) and not entry.is_symlink():
        fail(f"Refusing to replace {entry}. Use --bin-dir ~/.local/codex-wrapper-bin.")
    current = os.readlink(entry) if entry.is_symlink() else None
    # A standalone Codex update can relink the command to our recorded native CLI.
    # Reinstall may recover that exact link, keeping the original uninstall target.
    if info and current not in (str(LAUNCHER), info["native"]):
        fail(f"The command at {entry} has changed. It was left untouched.")
    previous = info["previous"] if info else current
    if not info and previous is not None:
        found = shutil.which("codex")
        if not entry.exists() or not found or not entry.samefile(found):
            fail(f"An unrelated link exists at {entry}. Choose another --bin-dir.")
    native = native_path(args.codex, info, entry, previous)
    launcher = (
        "#!/bin/sh\nexec "
        + shlex.join([sys.executable, "-I", "-B", str(APP / "cli.py")])
        + ' "$@"\n'
    )
    entry.parent.mkdir(parents=True, exist_ok=True)
    APP.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=APP.parent) as temp:
        stage = Path(temp) / "new"
        stage.mkdir(mode=0o700)
        for name in SOURCES:
            data = (ROOT / "src" / name).read_bytes()
            compile(data, name, "exec")
            (stage / name).write_bytes(data)
        (stage / "codex").write_text(launcher)
        (stage / "codex").chmod(0o700)
        state = {
            "product": APP.name,
            "entry": str(entry),
            "native": str(native),
            "previous": previous,
            "sha256": {n: digest(stage / n) for n in sorted(MANAGED)},
        }
        (stage / MANIFEST.name).write_text(json.dumps(state, indent=2) + "\n")
        old = Path(temp) / "previous"
        if info:
            APP.rename(old)
        try:
            stage.rename(APP)
            if current is None:
                entry.symlink_to(LAUNCHER)
            elif not entry.is_symlink() or os.readlink(entry) != current:
                fail("The existing Codex entry changed during installation.")
            elif current != str(LAUNCHER):
                link_to(entry, LAUNCHER)
        except BaseException:
            if APP.exists() and not stage.exists():
                APP.rename(stage)
            if old.exists():
                old.rename(APP)
            raise
    print(f"Installed {entry}\nUsing {native}")
    resolved = shutil.which("codex")
    if not resolved or not entry.samefile(resolved):
        print("Add the following line to your shell configuration and reopen your terminal.")
        print(f'export PATH={shlex.quote(str(entry.parent))}:"$PATH"')
    else:
        print("Run codex to select a profile.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", metavar="PATH", help="path to the original Codex executable")
    parser.add_argument("--bin-dir", metavar="DIR", help="command directory (default ~/.local/bin)")
    parser.add_argument("--uninstall", action="store_true", help="restore the previous command")
    args = parser.parse_args()
    os.umask(0o077)
    info = installation()
    if args.uninstall:
        uninstall(info)
    else:
        install(args, info)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        fail(str(exc))
