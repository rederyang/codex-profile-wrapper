"""Discover local Codex profile layers and choose one before starting the official CLI."""

import json
import os
import re
import runpy
import sqlite3
import sys
import tempfile
import tomllib
from contextlib import closing
from functools import lru_cache
from pathlib import Path

HOME = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
APP = Path(__file__).resolve().parent
CHOICES = HOME / ".profile-picker" / "choices"
SUFFIX = ".config.toml"
VALID = re.compile(r"[A-Za-z0-9_-]+")
BASE = ""
# Base has an empty internal key so a real default.config.toml remains addressable.
UUID = re.compile(r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$", re.IGNORECASE)
ADMIN = {
    "agents",
    "login",
    "logout",
    "mcp",
    "plugin",
    "app-server",
    "remote-control",
    "app",
    "completion",
    "update",
    "doctor",
    "sandbox",
    "debug",
    "queue",
    "archive",
    "delete",
    "migrate-rollouts",
    "migrate-nfs-db",
    "unarchive",
    "exec-server",
    "features",
    "help",
    "mcp-server",
    "server",
}
VALUE = {
    "-c",
    "--config",
    "--enable",
    "--disable",
    "--remote",
    "--remote-auth-token-env",
    "--env",
    "-i",
    "--image",
    "-m",
    "--model",
    "--local-provider",
    "-p",
    "--profile",
    "-s",
    "--sandbox",
    "-C",
    "--cd",
    "--add-dir",
    "-a",
    "--ask-for-approval",
    "--thread-source",
    "--web-search",
    "--approvals-reviewer",
    "--service-tier",
    "--reasoning-summary",
    "--verbosity",
    "--effort",
    "--output-schema",
    "--color",
    "-o",
    "--output-last-message",
    "--commit",
    "--base",
    "--title",
    "--cyber-access-program",
}


def die(msg):
    print("codex · " + msg, file=sys.stderr)
    raise SystemExit(2)


def native(args):
    """Execute the recorded CLI directly, keeping profile selection out of PATH lookup."""
    try:
        info = json.loads((APP / "install.json").read_text())
        real = Path(info["native"])
        if not real.is_absolute() or not real.is_file() or not os.access(real, os.X_OK):
            die("Codex CLI has moved. Reinstall with --codex /path/to/codex.")
        if real.samefile(APP / "codex") or real.samefile(__file__):
            die("Refusing to launch the wrapper recursively.")
        os.execv(str(real), [str(real), *args])
    except (OSError, KeyError, TypeError, ValueError):
        die("Cannot start the original Codex CLI. Run ./install.sh from the checkout.")


def clean(value, limit=200):
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in value[:limit]).split())


def load_config(path, optional=False):
    try:
        with path.open("rb") as fp:
            return tomllib.load(fp), ""
    except FileNotFoundError:
        return {}, "" if optional else "File not found"
    except (ValueError, OSError):
        return {}, "Invalid or unreadable TOML"


@lru_cache(maxsize=1)
def profiles():
    base_file = HOME / "config.toml"
    base, error = load_config(base_file, optional=True)
    files = {BASE: base_file}
    for path in sorted(HOME.glob("*" + SUFFIX), key=lambda p: p.name.casefold()):
        key = path.name[: -len(SUFFIX)]
        if VALID.fullmatch(key) and path.is_file():
            files[key] = path
    result = {}
    for key, path in files.items():
        if key == BASE:
            layer, problem = {}, error
        else:
            layer, problem = load_config(path)
            problem = error or problem or ("" if layer else "Empty profile")
        name = "default" if key == BASE else "default (file)" if key == "default" else key
        provider = layer.get("model_provider", base.get("model_provider", "openai"))
        model = clean(layer.get("model", base.get("model", "")))
        if not isinstance(provider, str) or not provider or provider != clean(provider):
            problem = problem or "Invalid model_provider"
            provider = ""
        if problem:
            provider = ""
        try:
            updated = int(path.stat().st_mtime * 1000)
        except OSError:
            updated = 0
        result[key] = {
            "key": key,
            "base": key == BASE,
            "name": name,
            "filename": path.name,
            "provider": provider,
            "model": model,
            "problem": problem,
            "updated": updated,
            "search": f"{name} {path.name} {provider} {model}".casefold(),
        }
    return result


def checked(key):
    p = profiles().get(key)
    if p is None:
        die("The selected profile no longer exists.")
    if p["problem"]:
        die(f"{p['filename']} · {p['problem']}. No session started.")
    return p


def choose(rows, **kwargs):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        die("No interactive terminal. Specify -p default or -p NAME, or resume by session ID.")
    try:
        config, _ = load_config(HOME / "config.toml", optional=True)
        tui = config.get("tui", {})
        return runpy.run_path(str(APP / "picker.py"))["menu"](
            rows, settings=tui if isinstance(tui, dict) else {}, **kwargs
        )
    except (OSError, EOFError):
        die("Cannot open the terminal menu. Use -p NAME to select a profile.")


def pick_profile(note="", candidates=None):
    rows = list(profiles().values()) if candidates is None else candidates
    return choose(rows, title="Select a profile", note=note)


def candidates(provider):
    return [
        r
        for r in profiles().values()
        if not r["problem"] and provider and r["provider"] == provider
    ]


def match(sid, provider):
    """Only an unambiguous provider or an explicit, still-matching choice can route automatically."""
    options = candidates(provider)
    if sid and UUID.fullmatch(sid):
        try:
            old = json.loads((CHOICES / (sid + ".json")).read_text())
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            return None
        else:
            if isinstance(old, dict) and old.get("provider") == provider:
                return next((p["key"] for p in options if p["key"] == old.get("profile")), None)
            return None
    return options[0]["key"] if len(options) == 1 else None


def remember(sid, provider, key):
    # Use one atomic record per confirmed ambiguous session. Never store its text or credentials.
    if not sid or not UUID.fullmatch(sid) or not provider or checked(key)["provider"] != provider:
        return
    tmp = None
    try:
        CHOICES.parent.mkdir(mode=0o700, exist_ok=True)
        CHOICES.mkdir(mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=CHOICES, delete=False) as f:
            tmp = Path(f.name)
            json.dump({"provider": provider, "profile": key}, f)
        os.replace(tmp, CHOICES / (sid + ".json"))
    except OSError:
        die("Could not save the session's profile choice. Use -p NAME for an explicit override.")
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def forward_explicit_profile(args, flags, fork_index):
    provided = [(k, i, v) for k in ("-p", "--profile") for i, v in flags.get(k, [])]
    if not provided:
        return
    if len(provided) != 1:
        native(args)
    k, i, v = provided[0]
    listed = profiles()
    if v in listed and v != BASE:
        target = checked(v)
    elif v == "default" or (v == "openai" and listed[BASE]["provider"] == "openai"):
        # Legacy -p openai stays usable while there is no real openai.config.toml.
        target = checked(BASE)
    else:
        native(args)

    # Native fork filters names by the destination provider. Resolve the source
    # across providers first, while the original argument indices still apply.
    if fork_index is not None and not UUID.fullmatch(args[fork_index]):
        args[fork_index], _ = resolve(
            args[fork_index], working_directory(flags), all_dirs=True, include_exec=True,
            last=False, action="fork", fork_target=target["name"],
        )
    if target["base"]:
        start = i - 1 if i and args[i - 1] == k else i
        native(args[:start] + args[i + 1 :])
    native(args)


def parse(args):
    """Index routing flags without rewriting quoted arguments or text after --."""
    flags = {}
    words = []
    literal = False
    i = 0
    while i < len(args):
        token = args[i]
        if literal or token == "-" or not token.startswith("-"):
            words.append(i)
        elif token == "--":
            literal = True
        else:
            flag, eq, value = token.partition("=")
            if not eq and len(flag) > 2 and flag[:2] in VALUE and not flag.startswith("--"):
                flag, value, eq = flag[:2], flag[2:], "="
            if not eq and flag in VALUE:
                if i + 1 >= len(args):
                    native(args)
                i += 1
                value = args[i]
            flags.setdefault(flag, []).append((i, value))
        i += 1
    return flags, words


def working_directory(flags):
    directory = Path.cwd()
    for k in ("-C", "--cd"):
        if k in flags:
            directory = Path(flags[k][-1][1]).expanduser().resolve()
    return directory


def connect():
    """Open the newest local Codex state file read-only, without running migrations."""
    directory = Path(os.environ.get("CODEX_SQLITE_HOME") or HOME).expanduser()
    try:
        with (HOME / "config.toml").open("rb") as f:
            loc = tomllib.load(f).get("sqlite_home")
        if loc and not os.getenv("CODEX_SQLITE_HOME"):
            directory = Path(loc).expanduser()
            if not directory.is_absolute():
                directory = HOME / directory
    except (OSError, ValueError, TypeError):
        pass
    files = [
        p for p in directory.glob("state_*.sqlite") if re.fullmatch(r"state_\d+\.sqlite", p.name)
    ]
    if not files:
        return None
    path = max(files, key=lambda p: int(p.stem.split("_")[1]))
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", timeout=2, uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def resolve(name, directory, all_dirs, include_exec, last, action="resume", *, fork_target=None):
    """Resolve a thread to its exact ID and provider before launching the native CLI."""
    try:
        db = connect()
        if db is None:
            return name, None
        with closing(db):
            if name and UUID.fullmatch(name):
                row = db.execute(
                    "SELECT id,model_provider FROM threads WHERE id=?", (name.lower(),)
                ).fetchone()
                return (row["id"], row["model_provider"]) if row else (name, None)
            cols = {r[1] for r in db.execute("PRAGMA table_info(threads)")}
            updated = "updated_at_ms" if "updated_at_ms" in cols else "updated_at*1000"
            created = (
                "created_at_ms"
                if "created_at_ms" in cols
                else "created_at*1000"
                if "created_at" in cols
                else updated
            )
            sqlname = "name" if "name" in cols else "NULL"
            read_cols = {r[1] for r in db.execute("PRAGMA table_info(thread_read_receipts)")}
            unread = "0"
            if {"thread_id", "first_unread_turn"} <= read_cols:
                unread = (
                    "EXISTS (SELECT 1 FROM thread_read_receipts rr "
                    "WHERE rr.thread_id=threads.id AND rr.first_unread_turn IS NOT NULL)"
                )
            query = (
                f"SELECT id, model_provider, {unread} AS unread, {updated} AS stamp, "
                f"{created} AS started, cwd, rollout_path, {sqlname} AS thread_name, title "
                "FROM threads WHERE archived=0"
            )
            values = []
            if name:
                query += f" AND {sqlname}=?"
                values.append(name)
            else:
                query += (
                    " AND source IN ('cli','vscode','appServer','app_server'"
                    + (",'exec'" if include_exec else "")
                    + ")"
                )
            query += " ORDER BY stamp DESC,id DESC"
            rows = []
            for r in db.execute(query, values):
                if not UUID.fullmatch(r["id"]):
                    continue
                folder = Path(r["cwd"] or "/").resolve()
                if last and not all_dirs and folder != directory:
                    continue
                if not name and r["rollout_path"]:
                    path = Path(r["rollout_path"])
                    if not path.is_file() and not Path(str(path) + ".zst").is_file():
                        continue
                if last:
                    return r["id"], r["model_provider"]
                title = clean(r["thread_name"] or r["title"]) or "Untitled"
                if fork_target is not None:
                    # In a source picker the user has already chosen the destination.
                    profile = clean(r["model_provider"]) or "unknown"
                    title = f"{r['id'][-8:]}  {title}"
                else:
                    key = match(r["id"], r["model_provider"])
                    profile = profiles()[key]["name"] if key is not None else "choose"
                rows.append(
                    {
                        "key": r["id"],
                        "unread": bool(r["unread"]),
                        "provider": r["model_provider"],
                        "profile": profile,
                        "here": folder == directory,
                        "folder": clean(folder.name),
                        "cwd": clean(str(folder)),
                        "created": r["started"] or 0,
                        "updated": r["stamp"] or 0,
                        "title": title,
                        "search": " ".join(
                            [title, profile, clean(str(folder)), r["id"]]
                        ).casefold(),
                    }
                )
    except (sqlite3.Error, OSError, ValueError, TypeError) as e:
        if fork_target is not None:
            die(f"Could not read the local session index ({type(e).__name__}). Pass the source UUID.")
        die(
            f"Could not read the local session index ({type(e).__name__}). Use -p NAME to choose explicitly."
        )
    if not rows:
        if name:
            return name, None
        die("No sessions found. Try codex resume --all or start a new session with codex.")
    if name and len(rows) == 1:
        return rows[0]["key"], rows[0]["provider"]
    title = "Resume a previous session" if action == "resume" else "Fork a previous session"
    if fork_target is not None:
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            die("Multiple sessions have this name. Pass the source UUID or choose interactively.")
        title = f"Fork into {fork_target} · Select the source session"
    key = choose(rows, title=title, action=action, picking=False, all_dirs=all_dirs or bool(name))
    return key, next(r["provider"] for r in rows if r["key"] == key)


def main(args):
    flags, words = parse(args)
    first = args[words[0]] if words and "--" not in args[: words[0]] else ""
    if first in ADMIN or set(flags) & {
        "--help",
        "-h",
        "-V",
        "--version",
        "--remote",
        "--cloud",
        "--oss",
        "--local-provider",
        "--ignore-user-config",
    }:
        native(args)
    batch = first in ("exec", "e")
    cmd = first
    if batch and len(words) > 1 and "--" not in args[: words[1]]:
        cmd = args[words[1]]
    tail = words[2 if batch else 1 :]
    last = "--last" in flags
    name = args[tail[0]] if tail and not last else None
    forward_explicit_profile(args, flags, tail[0] if cmd == "fork" and name else None)
    for k in ("-c", "--config"):
        for _, value in flags.get(k, []):
            if value.split("=", 1)[0].strip() == "model_provider":
                native(args)
    if cmd == "help":
        native(args)
    if cmd in ("resume", "fork"):
        sid, provider = resolve(
            name, working_directory(flags), "--all" in flags,
            batch or "--include-non-interactive" in flags, last, cmd,
        )
        if not sid:
            die("No local session index. Use -p NAME to open the native picker.")
        selected = match(sid, provider)
        if selected is None:
            matches = candidates(provider)
            if matches:
                selected = pick_profile(
                    "Confirm the profile for this session. Your choice will be saved.", matches
                )
                remember(sid, provider, selected)
            else:
                selected = pick_profile(
                    "No matching provider found. Check the profile before continuing."
                )
        if name:
            args[tail[0]] = sid
        else:
            pos = words[1 if batch else 0] + 1
            remove = {
                i
                for k in ("--last", "--all", "--include-non-interactive")
                for i, _ in flags.get(k, [])
            }
            args = (
                args[:pos] + [sid] + [x for i, x in enumerate(args[pos:], pos) if i not in remove]
            )
    else:
        selected = pick_profile()
    expected = checked(selected)
    profiles.cache_clear()
    fresh = checked(selected)
    if (fresh["provider"], fresh["model"]) != (expected["provider"], expected["model"]):
        die("The selected profile changed. Please try again.")
    native(args if selected == BASE else ["--profile", selected, *args])


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        raise SystemExit(130)
