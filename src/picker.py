"""Terminal menus for the local Codex launcher. Never read or execute shell UI settings."""

import os
import select
import signal
import sys
import termios
import time
import tty
import unicodedata as ud
from functools import lru_cache

ESC = "\x1b"
RESET = ESC + "[0m"


def style(s, codes="1"):
    return f"{ESC}[{codes}m{s}{RESET}"


def cells(s):
    return sum(0 if ud.combining(c) else 2 if ud.east_asian_width(c) in "WF" else 1 for c in s)


def fit(s, n, pad=False):
    n = max(0, n)
    size = cells(s)
    if size > n:
        out = []
        size = 0
        for c in s:
            k = cells(c)
            if size + k >= n:
                break
            size += k
            out.append(c)
        s = "".join(out) + ("…" if n else "")
        size += bool(n)
    return s + " " * (n - size if pad else 0)


# Catppuccin Mocha syntax accents in Codex CLI 0.178.0 order. Identity is
# independent of the viewport, sort order and title. See the upstream
# codex-rs/tui/src/thread_color.rs and style/contrast.rs for the conventions.
ACCENTS = tuple(
    tuple(bytes.fromhex(h))
    for h in [
        "a6e3a1",
        "f5c2e7",
        "fab387",
        "cba6f7",
        "94e2d5",
        "89b4fa",
        "f9e2af",
        "eba0ac",
        "f38ba8",
        "89dceb",
        "f2cdcd",
        "74c7ec",
        "b4befe",
        "f5e0dc",
    ]
)
TEXT, SUBTLE = (205, 214, 244), (135, 140, 164)
SELECT, STRIPE = (99, 168, 248), (42, 42, 57)
ACTIVE, IDLE = (76, 76, 76), (57, 57, 71)
UNREAD, POINTER = (59, 130, 246), (0, 0, 46)


@lru_cache(maxsize=1024)
def identity(key):
    value = 14695981039346656037
    for octet in key.encode("utf-8"):
        value = ((value ^ octet) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return ACCENTS[value % len(ACCENTS)]


def luminance(rgb):
    def linear(x):
        v = x / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    return sum(weight * linear(c) for weight, c in zip((0.2126, 0.7152, 0.0722), rgb))


@lru_cache(maxsize=128)
def readable(rgb, bg):
    if bg is None:
        return rgb
    surface = luminance(bg) + 0.05
    toward = 0 if surface * surface >= 0.0525 else 255
    for step in range(256):
        adjusted = tuple((v * (255 - step) + toward * step) // 255 for v in rgb)
        ink = luminance(adjusted) + 0.05
        if max(surface, ink) >= 4.5 * min(surface, ink):
            return adjusted
    return (toward,) * 3


@lru_cache(maxsize=128)
def indexed(rgb):
    levels = (0, 95, 135, 175, 215, 255)
    palette = [(r, g, b) for r in levels for g in levels for b in levels] + [
        (n, n, n) for n in range(8, 239, 10)
    ]

    def distance(i):
        return sum((a - b) ** 2 for a, b in zip(palette[i], rgb))

    return 16 + min(range(len(palette)), key=distance)


class Paint:
    def __init__(self, settings):
        term = os.getenv("TERM", "")
        rgb = os.getenv("COLORTERM", "").lower() in ("truecolor", "24bit") or os.getenv(
            "TERM_PROGRAM"
        ) in ("herdr", "ghostty")
        self.level = 24 if rgb else 256 if "256" in term else 16
        if os.getenv("NO_COLOR") or term == "dumb":
            self.level = 0
        self.identities = settings.get("status_line_use_colors", True)
        self.mocha = settings.get(
            "theme", "catppuccin-mocha"
        ) == "catppuccin-mocha" and self.level in (24, 256)

    def span(self, s, fg=TEXT, bg=None, bold=False):
        if not s:
            return ""
        codes = ["1"] if bold else []
        if self.mocha:
            if fg != UNREAD:
                fg = readable(fg, bg)
            for prefix, color in ((38, fg), (48, bg)):
                if color is None:
                    continue
                if self.level == 24:
                    codes.append(f"{prefix};2;{color[0]};{color[1]};{color[2]}")
                else:
                    codes.append(f"{prefix};5;{indexed(color)}")
        elif bg == SELECT:
            codes.append("7")
        elif bg == ACTIVE:
            codes.append("4")
        elif self.level and fg in ACCENTS:
            codes.append(
                str((92, 95, 93, 95, 96, 94, 93, 91, 91, 96, 91, 96, 94, 95)[ACCENTS.index(fg)])
            )
        elif self.level and fg == UNREAD:
            codes.append("94")
        return style(s, ";".join(codes)) if codes else s

    def row(self, r, idx, selected, w, picking, scope, order, name_w, prov_w, double):
        bg = SELECT if selected else STRIPE if idx % 2 == 0 else None
        key = r["name"] if picking else r["key"].lower()
        main = identity(key) if self.identities else TEXT
        prefix = "› " if selected else "  "
        pieces = [(prefix, POINTER if selected else TEXT, selected)]
        if picking:
            num = f"{idx + 1}. " if idx < 9 else "   "
            pieces.append((num, SUBTLE, False))
            name = fit(r["name"], name_w, True) if w > 44 else r["name"]
            pieces.append((name, main, selected))
            if w > 44:
                if r["problem"]:
                    pieces.append((r["problem"], ACCENTS[8], False))
                else:
                    pieces.extend(
                        [
                            (fit(r["provider"], prov_w, True), TEXT, False),
                            (r["model"], SUBTLE, False),
                        ]
                    )
            sub = (
                r["filename"]
                + "    "
                + ("modified " + age(r["updated"]) if r["updated"] else "built-in settings")
            )
            if w <= 44:
                sub = (r["problem"] or r["provider"]) + "    " + r["filename"]
        else:
            stamp = age(r["created" if order else "updated"])
            if not double:
                if w > 50:
                    pieces.append((fit(stamp, 12, True), SUBTLE, False))
                pieces.append((fit(r["profile"], name_w, True), SUBTLE, False))
                if scope and w >= 82:
                    pieces.append((fit(r["folder"], min(20, w // 6), True), SUBTLE, False))
            if r.get("unread"):
                pieces.append(("● ", UNREAD, selected))
            pieces.append((r["title"], main, selected))
            sub = fit(stamp, 12, True) + r["profile"] + "    " + r["cwd"] + "    " + r["key"]

        def line(parts):
            left = w - 2
            spans = ["  "]
            for s, fg, bold in parts:
                if left <= 0:
                    break
                part = fit(s, left)
                spans.append(self.span(part, fg, bg, bold))
                left -= cells(part)
            if left > 0 and (selected or (self.mocha and bg is not None)):
                spans.append(self.span(" " * left, TEXT, bg))
            return "".join(spans)

        rendered = [line(pieces)]
        if double:
            rendered.append(line([(("     " if picking else "  ") + sub, SUBTLE, False)]))
        return rendered


def age(stamp):
    if not stamp:
        return ""
    seconds = max(0, int(time.time() - stamp / 1000))
    for step, unit in [
        (31536000, "y"),
        (2592000, "mo"),
        (604800, "w"),
        (86400, "d"),
        (3600, "h"),
        (60, "m"),
        (1, "s"),
    ]:
        if seconds >= step:
            return f"{seconds // step}{unit} ago"
    return "now"


def keyboard():
    special = {
        "[A": "up",
        "[B": "down",
        "[C": "right",
        "[D": "left",
        "OA": "up",
        "OB": "down",
        "OC": "right",
        "OD": "left",
        "[Z": "backtab",
        "[H": "home",
        "OH": "home",
        "[F": "end",
        "OF": "end",
        "[1~": "home",
        "[4~": "end",
        "[5~": "pageup",
        "[6~": "pagedown",
    }
    pending = b""
    while True:
        if not pending and not select.select([0], [], [], 0.2)[0]:
            yield "idle"
            continue
        b, pending = pending or os.read(0, 1), b""
        if not b:
            yield "quit"
            return
        if b == b"\x1b":
            if not select.select([0], [], [], 0.045)[0]:
                yield "escape"
                continue
            seq = os.read(0, 1)
            if seq not in (b"[", b"O"):
                # Two rapid keystrokes may already be queued in the same tty buffer.
                pending = seq
                yield "escape"
                continue
            if seq in (b"[", b"O"):
                while len(seq) < 24 and select.select([0], [], [], 0.04)[0]:
                    ch = os.read(0, 1)
                    if not ch:
                        break
                    seq += ch
                    if 64 <= ch[0] <= 126:
                        break
            yield special.get(seq.decode("ascii", "ignore"), "ignore")
            continue
        if b[0] >= 128:
            for _ in range(1 if b[0] < 224 else 2 if b[0] < 240 else 3):
                if select.select([0], [], [], 0.06)[0]:
                    b += os.read(0, 1)
        c = b.decode("utf-8", "ignore")
        if c:
            yield c


def options(paint, label, choices, current, target, condensed):
    out = paint.span(label + ":", SUBTLE)
    if not condensed:
        out += " "
    for i, val in enumerate(choices):
        if i == current:
            out += paint.span(" " + val + " ", TEXT, ACTIVE if target else IDLE, True)
        elif not condensed:
            out += paint.span(" " + val + " ", SUBTLE)
    return out


def hints(paint, picking, action, q, w, comfy):
    line1 = [
        ("enter", action),
        ("esc", "clear" if q else "cancel"),
        ("⌃c", "quit"),
        ("tab", "focus"),
        ("←/→", "option"),
    ]
    line2 = [("⌃o", "compact" if comfy else "comfy"), ("↑/↓", "browse")]
    if picking and not q:
        line2.append(("1–9", "select"))
    if w < 59:
        line1 = line1[:3]
        line2 = [("↑/↓", "browse"), ("tab", "focus"), ("←/→", "option")]

    def build(pairs):
        n = 1
        out = []
        for k, v in pairs:
            n += cells(k) + cells(v) + 1 + (3 if out else 0)
            if n > w:
                break
            out.append(paint.span(k, TEXT, bold=True) + paint.span(" " + v, SUBTLE))
        return " " + "   ".join(out)

    return build(line1), build(line2)


def menu(rows, *, title, action="select", picking=True, all_dirs=False, note="", settings=None):
    """Rows and labels contain printable text only. Return the exact selected key."""
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise SystemExit("codex · No interactive terminal. Specify -p default or -p NAME.")
    paint = Paint(settings or {})
    original = termios.tcgetattr(0)
    oldsig = {}

    def stop(*_):
        raise SystemExit(130)

    def output(s):
        sys.stderr.write(s)
        sys.stderr.flush()

    query, focus, order, pos, offset, comfy = "", 0, 0, 0, 0, False
    scope = 0 if picking else int(all_dirs)
    filters = ("All", "Named") if picking else ("Cwd", "All")
    sorts = ("Name", "Modified") if picking else ("Updated", "Created")

    def collect():
        terms = query.casefold().split()
        items = [
            r
            for r in rows
            if (not picking or not scope or not r["base"])
            and (picking or scope or r["here"])
            and all(t in r["search"] for t in terms)
        ]
        if picking:
            items.sort(
                key=lambda r: (not r["base"], -r["updated"] if order else 0, r["name"].casefold())
            )
        else:
            items.sort(key=lambda r: (r["created" if order else "updated"], r["key"]), reverse=True)
        return items

    items = collect()

    def dimensions():
        s = os.get_terminal_size(2)
        return min(s.columns or 80, 600), min(s.lines or 24, 300)

    events = keyboard()
    previous = []
    size = None
    try:
        for sig in [signal.SIGHUP, signal.SIGTERM, signal.SIGINT]:
            oldsig[sig] = signal.signal(sig, stop)
        tty.setraw(0)
        output(ESC + "[?1049h" + ESC + "[?25l" + ESC + "[H" + ESC + "[2J")
        while True:
            w, h = dimensions()
            if w < 22 or h < 6:
                screen = [fit("Resize to 22 × 6 or larger", w - 1)]
                page = 1
            else:
                compact = h < 16
                pad = [] if compact else [""]
                filtering = options(paint, "Filter", filters, scope, focus == 0, w < 60)
                sorting = options(paint, "Sort", sorts, order, focus == 1, w < 60)
                opts = " " + filtering + (" " if w < 60 else "   ") + sorting
                if w < 35:
                    opts = " " + (filtering if focus == 0 else sorting)
                search = (
                    " Search: " + fit(query, w - 10)
                    if query
                    else paint.span(" Type to search", SUBTLE)
                )
                top = [" " + style(fit(title, w - 2))] + pad
                if h >= 9:
                    top += [opts] + pad
                top += [search]
                if note and h >= 11:
                    top += [" " + paint.span(fit(note, w - 2), SUBTLE)]
                if h >= 10:
                    top += [""]
                total = len(items)
                help1, help2 = hints(paint, picking, action, query, w, comfy)
                footer = ["", help1] + ([help2] if h >= 9 else []) + ([""] if h >= 11 else [])
                body = h - len(top) - len(footer)
                double = comfy and body >= 2
                page = max(1, body // (2 if double else 1))
                offset = max(0, min(offset, pos, max(0, total - page)))
                if pos >= offset + page:
                    offset = pos - page + 1
                scroll = max(0, total - page)
                ratio = round(100 * offset / scroll) if scroll else 100
                count = f" {pos + 1 if total else 0} / {total} · {ratio}% "
                if cells(count) > w - 2:
                    count = f" {ratio}% "
                footer[0] = (
                    style("─" * (w - cells(count) - 1), "2")
                    + paint.span(count, SUBTLE)
                    + style("─", "2")
                )
                lines = []
                if not items:
                    msg = (
                        "No results for your search"
                        if query
                        else "No profiles found"
                        if picking
                        else "No sessions found"
                    )
                    lines.append("  " + style(paint.span(fit(msg, w - 3), SUBTLE), "3"))
                prov_w = 0
                if picking:
                    name_w = min(
                        max((cells(r["name"]) for r in items), default=0) + 3, max(12, w // 3)
                    )
                    prov_w = min(
                        max((cells(r["provider"]) for r in items), default=0) + 3, max(10, w // 3)
                    )
                else:
                    name_w = min(
                        max((cells(r["profile"]) for r in items), default=0) + 3, max(10, w // 4)
                    )
                for idx, r in enumerate(items[offset : offset + page], offset):
                    lines.extend(
                        paint.row(
                            r, idx, idx == pos, w, picking, scope, order, name_w, prov_w, double
                        )
                    )
                screen = top + lines + [""] * max(0, body - len(lines)) + footer
            # Redraw changed lines only. Absolute positions also avoid wrapping the bottom row.
            changes = []
            if size != (w, h):
                previous = []
                size = (w, h)
                changes.append(ESC + "[2J")
            for n, line in enumerate(screen):
                if n >= len(previous) or previous[n] != line:
                    changes.append(f"{ESC}[{n + 1};1H{ESC}[2K" + line)
            if changes:
                output("".join(changes))
            previous = screen
            while True:
                key = next(events)
                if key != "idle" or dimensions() != (w, h):
                    break
            if key in ("quit", "\x03", "\x04"):
                stop()
            if key == "escape":
                if not query:
                    stop()
                query = ""
            elif key in ("\r", "\n"):
                if items and w >= 22 and h >= 6:
                    return items[pos]["key"]
                continue
            elif key in ("up", "\x10", "down", "\x0e", "home", "end", "pageup", "pagedown"):
                delta = {
                    "up": -1,
                    "\x10": -1,
                    "down": 1,
                    "\x0e": 1,
                    "home": -len(items),
                    "end": len(items),
                    "pageup": -page,
                    "pagedown": page,
                }[key]
                pos = max(0, min(pos + delta, len(items) - 1))
                continue
            elif key in ("\t", "backtab"):
                focus = 1 - focus
                continue
            elif key in ("left", "right"):
                if focus == 0:
                    scope = 1 - scope
                else:
                    order = 1 - order
            elif key == "\x0f":
                comfy = not comfy
                continue
            elif key in ("\x7f", "\x08"):
                query = query[:-1]
            elif key == "\x15":
                query = ""
            elif key == "\x17":
                query = query.rstrip().rpartition(" ")[0]
            elif (
                picking
                and not query
                and key in "123456789"
                and len(key) == 1
                and int(key) <= len(items)
                and w >= 22
                and h >= 6
            ):
                return items[int(key) - 1]["key"]
            elif len(key) == 1 and key.isprintable() and len(query) < 180:
                query += key
            else:
                continue
            pos = offset = 0
            items = collect()
    finally:
        try:
            output(RESET + ESC + "[?25h" + ESC + "[?1049l")
        finally:
            termios.tcsetattr(0, termios.TCSANOW, original)
            for sig, handler in oldsig.items():
                signal.signal(sig, handler)
