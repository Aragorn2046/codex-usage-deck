"""Render live metrics and parse the native Codex footer."""

import os
import re
import select
import subprocess
import sys
import termios
import time
import tty

from .data import EFFORT, MODEL, Reader, label, percentage, title_pin

RESET = "\x1b[0m"
COLORS = {
    "state": "38;5;84", "context": "38;5;147", "weekly": "38;5;221",
    "five_hour": "38;5;81", "cache": "38;5;123", "muted": "38;5;245",
    "highlight": "38;5;255", "control": "1;38;5;123", "activity_trail": "38;5;240",
    "context_glint": "38;5;189", "weekly_glint": "38;5;229", "five_hour_glint": "38;5;159",
}
PANE = re.compile(r"%[0-9]+")
STARTUP_TITLE = "codex-usage-deck"
ANSI = re.compile(
    r"(?:\x1b[\]P^_X]|[\x90\x98\x9d\x9e\x9f])[^\r\n]*?(?:\x1b\\|[\x07\x9c]|(?=\r?\n)|$)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b[ -/]*[@-Z\\-~]?"
)
STATUS_HELP = re.compile(
    r"(?:←\s*for agents\s*(?:·\s*)?)?"
    r"(?:(?:tab to queue message|\?\s*for shortcuts)\s*(?:·\s*)?){0,2}"
    r"(?:⚠\ufe0f?\s*\d+\s+warnings?\s*·\s*f2 to view)?", re.I
)
NATIVE_MODEL = re.compile(
    rf"({MODEL.pattern})(?:\s+(?:\((?:reasoning:\s*)?({EFFORT.pattern})\)|({EFFORT.pattern})))?",
    re.I | re.ASCII,
)
NATIVE_METRICS = (
    ("context", r"(?:ctx|context)(?:\s+(?:limit|window|remaining))?"),
    ("weekly", r"(?:weekly|week|wk)(?:\s+(?:limit|remaining))?"),
    ("five_hour", r"(?:(?:5|five)[ -]?hours?|5h)(?:\s+(?:limit|remaining))?"),
)
NATIVE_STATES = {
    "ready": "Ready", "idle": "Ready", "running": "Working", "working": "Working",
    "needs you": "Needs you", "awaiting approval": "Needs you", "done": "Done",
    "interrupted": "Interrupted", "offline": "Offline",
}
NATIVE_HOST = re.compile(r"[a-z0-9][a-z0-9._-]{0,252}", re.I | re.ASCII)
NATIVE_PERMISSION = re.compile(r"[a-z][a-z -]{0,40}", re.I | re.ASCII)
INPUT_CSI = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")
MOUSE = re.compile(rb"\x1b\[<0;([1-9][0-9]{0,5});([1-9][0-9]{0,5})([Mm])")
PASTE_END = b"\x1b[201~"


def _status_fields(line):
    fields = [part.strip() for part in line.split("·")]
    model = NATIVE_MODEL.fullmatch(fields[0])
    if model is None or len(fields) < 2:
        return None
    values = {"model": model[1], "effort": model[2] or model[3] or ""}
    if (len(fields) >= 4 and fields[-3].casefold() in NATIVE_STATES
            and NATIVE_HOST.fullmatch(fields[-2]) and NATIVE_PERMISSION.fullmatch(fields[-1])):
        # These native fields stay visible in Codex and are not deck data.
        fields = fields[:-2]
    for index, part in enumerate(fields[1:], 1):
        if state := NATIVE_STATES.get(part.casefold()):
            values["state"] = state
            continue
        for key, prefix in NATIVE_METRICS:
            match = re.fullmatch(rf"{prefix}\s*[:=]?\s*(\d{{1,3}}(?:\.\d+)?)\s*%\s*left", part, re.I)
            if match and (left := percentage(float(match[1]))) is not None:
                values[key] = 100 - left
                break
        else:
            # At narrow widths the last native item may have been truncated.
            if index == len(fields) - 1 and part.endswith("…"):
                break
            return None
    return values if any(key in values for key in ("context", "weekly", "five_hour", "state")) else None


def parse_footer(capture):
    """Match the status immediately above the native help rows."""
    lines = ANSI.sub("", capture).rstrip().splitlines()[-10:]
    for help_count in range(1, min(4, len(lines))):
        help_text = " ".join(" ".join(lines[-help_count:]).split())
        if not help_text or not STATUS_HELP.fullmatch(help_text):
            continue
        preceding = lines[:-help_count]
        for rows in range(1, min(5, len(preceding)) + 1):
            if values := _status_fields(" ".join(preceding[-rows:])):
                return values
    return {}


class Session:
    def __init__(self, tmux, reader):
        self.tmux = tmux
        self.reader = reader
        self.bound = ("", "")
        self.native = {}

    def snapshot(self):
        try:
            pane = self.tmux.run("show-options", "-gv", "@cud_main")
            if not PANE.fullmatch(pane):
                raise ValueError
            height, title = self.tmux.run(
                "display-message", "-p", "-t", pane, "#{pane_height}\t#{pane_title}"
            ).split("\t", 1)
            rows = int(height)
            pin = title_pin(title)
            if rows < 1 or not (pin or title == STARTUP_TITLE):
                raise ValueError
            capture = self.tmux.run(
                "capture-pane", "-pJ", "-t", pane, "-S", str(max(0, rows - 10)), "-E", str(rows - 1),
            )
            if self.tmux.run("display-message", "-p", "-t", pane, "#{pane_title}") != title:
                raise ValueError
        except (OSError, ValueError, subprocess.SubprocessError):
            self.bound = ("", "")
            self.native = {}
            self.reader.close()
            return {}
        binding = pane, title
        if binding != self.bound:
            self.reader.close()
            self.bound, self.native = binding, {}
        footer = parse_footer(capture)
        if footer:
            self.native = footer
        values = self.reader.snapshot(pin) if pin else {}
        # The visible footer reflects model switches and run state immediately.
        observed_model = self.native.get("model")
        if observed_model and observed_model != values.get("model") and "model" in values:
            values.pop("effort", None)
            values.pop("capacity", None)
            values.pop("used", None)
        for key in ("model", "effort"):
            if key in self.native:
                values[key] = self.native[key]
        if "state" in footer:
            values["state"] = footer["state"]
        elif "state" not in values and "state" in self.native:
            values["state"] = self.native["state"]
        for key in ("context", "weekly", "five_hour"):
            if key not in values and key in self.native:
                values[key] = self.native[key]
        return values


def duration(seconds):
    if seconds < 60:
        return f"{int(seconds)}s"
    minutes = int(seconds) // 60
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 1440:
        return f"{minutes // 60}h {minutes % 60:02d}m"
    return f"{minutes // 1440}d {minutes % 1440 // 60:02d}h"


def _paint(text, color, enabled):
    return f"\x1b[{COLORS[color]}m{text}{RESET}" if enabled and text else text


def _row(parts, width, color):
    result = []
    for value, shade in parts:
        fitted = value[:width]
        result.append(_paint(fitted, shade, color))
        width -= len(fitted)
        if not width:
            break
    return "".join(result)


def _pct(value):
    return f"{value:.2f}".rstrip("0").rstrip(".") + "%"


def _metric(name, value, details, width, color, key, phase=None):
    reading = f"{_pct(value)} used" if value is not None else "—"
    heading = f" {name:<4}  "
    shown = []
    room = width - len(heading) - len(reading)
    for detail in details:
        piece = (" · " if shown else "  ") + detail
        if detail and len(piece) <= room:
            shown.append(piece)
            room -= len(piece)
    parts = [(heading, key)]
    if value is not None and room >= 7:
        length = room - 2
        filled = round(length * value / 100)
        if color and phase is not None and filled == 1:
            parts.append(("━", "highlight" if phase % 2 == 0 else key + "_glint"))
        elif color and phase is not None and filled > 1:
            # Reverse at the ends of the fill and clip the glint's shoulders there.
            last = filled - 1
            crest = last - abs(phase % (2 * last) - last)
            start = max(0, crest - 2)
            end = min(filled, crest + 3)
            parts.extend([
                ("━" * start, key),
                ("━" * (crest - start), key + "_glint"),
                ("━", "highlight"),
                ("━" * (end - crest - 1), key + "_glint"),
                ("━" * (filled - end), key),
            ])
        else:
            parts.append(("━" * filled, key))
        parts.append(("─" * (length - filled) + "  ", "muted"))
    parts.append((reading, key))
    parts.extend((item, "muted") for item in shown)
    return _row(parts, width, color)


def _control(width, compact):
    label = "[F10 Expand]" if compact else "[F10 Compact]"
    return max(0, width - len(label)), label


def _header(parts, width, compact, color):
    start, control = _control(width, compact)
    if start < 2:
        return _row([(control, "control")], width, color)
    used = min(start - 1, sum(len(text) for text, _ in parts))
    return (_row(parts, used, color) + " " * (start - used) + _paint(control, "control", color))


def _cache_readout(counts, width):
    if counts is None:
        return "Cache tax  Latest request unavailable"
    cached, uncached = counts
    counts_text = f"{cached:,} cached · {uncached:,} uncached"
    tenths = 1000 * cached // (cached + uncached)
    hit = "<0.1%" if cached and not tenths else f"{tenths / 10:g}%"
    for reading in (f"Cache tax  {counts_text} · {hit} hit", f"Cache tax  {counts_text}", counts_text):
        if len(reading) <= width:
            return reading
    return counts_text


def render(values, width, compact, now, color=True, *, phase=None):
    if not values:
        waiting = _header([(" Waiting for Codex  F9 Hide", "muted")], width, compact, color)
        return [waiting] if compact else [waiting, "", "", "", ""]
    state = values.get("state", "")
    model = label(values.get("model"), MODEL)
    effort = label(values.get("effort"), EFFORT)
    model_line = " ".join(filter(None, (model, effort)))
    context = values.get("context")
    left = ""
    if (used := values.get("used")) is not None and (capacity := values.get("capacity")):
        context = min(used, capacity) / capacity * 100
        left = f"{max(0, capacity - used):,} tokens left"
    windows = (("CTX", context, "context"), ("Week", values.get("weekly"), "weekly"),
               ("5h", values.get("five_hour"), "five_hour"))
    header_room = _control(width, compact)[0] - 1
    if compact:
        metrics = [(f"{name} {_pct(value) if value is not None else '—'}", key)
                   for name, value, key in windows]
        parts = [(state + "  ", "state")] if state else []
        if sum(len(item) + 2 for item, _ in metrics) + len(state) > header_room:
            parts = []
        parts.extend((item + "  ", key) for item, key in metrics)
        cache = values.get("cache_latest")
        remaining = header_room - sum(len(item) for item, _ in parts)
        for detail, key in ((_cache_readout(cache, remaining) if cache else "", "cache"),
                            (left, "context"), (model_line, "context"), ("F9 Hide", "muted")):
            if detail and sum(len(item) for item, _ in parts) + len(detail) <= header_room:
                parts.append((detail + "  ", key))
        return [_header(parts, width, compact, color)]
    parts = [(" " + state, "state")] if state else []
    if model_line:
        parts.append(("  " + model_line, "context"))
    if plan := values.get("plan"):
        parts.append((f"  Plan {plan[0]}/{plan[1]}", "state"))
    if (started := values.get("started")) is not None and started <= now:
        parts.append(("  " + duration(now - started), "five_hour"))
    if (total := values.get("total")) is not None:
        parts.append((f"  Session {total:,} tokens", "muted"))
    hint = "F9 Hide"
    padding = header_room - sum(len(item) for item, _ in parts) - len(hint)
    if padding < 2:
        padding += len(hint)
        hint = ""
    # _header already reserves a space before the control.
    hint_gap = 1 if hint else 0
    if color and phase is not None and state == "Working" and padding >= 4 + hint_gap:
        trail = "·" * min(2, padding - 3 - hint_gap)
        track = min(12, padding - len(trail) - 1 - hint_gap)
        after = track - 1 - phase % track + hint_gap
        parts.extend([
            (" " * (padding - after - len(trail) - 1), "muted"),
            (trail, "activity_trail"),
            ("•", "highlight"),
            (" " * after + hint, "muted"),
        ])
    elif hint:
        parts.append((" " * padding + hint, "muted"))
    result = [_header(parts, width, compact, color)]
    for name, value, key in windows:
        details = [left] if key == "context" else []
        if (reset := values.get(key + "_reset")) is not None:
            details.append(f"reset in {duration(reset - now)}" if reset > now else "reset due")
        if value is not None and (key != "context" or not left):
            details.append(f"{_pct(100 - value)} left")
        result.append(_metric(name, value, details, width, color, key, phase))
    result.append(_row([(_cache_readout(values.get("cache_latest"), width), "cache")], width, color))
    return result


def demo(color):
    now = 1_800_000_000
    sample = {
        "state": "Working", "model": "demo-model", "effort": "high", "plan": (2, 4),
        "used": 24_000, "capacity": 80_000, "total": 39_120, "started": now - 87,
        "weekly": 41, "weekly_reset": now + 148_500, "five_hour": 23, "five_hour_reset": now + 2310,
        "cache_latest": (16_000, 4_000),
    }
    print("\n".join(render(sample, 80, False, now, color)))


class CompactClick:
    def __init__(self):
        self.pending = b""
        self.pasting = False
        self.pressed = None

    def feed(self, incoming, size):
        pending = self.pending + incoming
        activated = False
        start, _ = _control(size.columns, size.lines == 1)
        while pending:
            if self.pasting:
                end = pending.find(PASTE_END)
                if end < 0:
                    pending = pending[-(len(PASTE_END) - 1):]
                    break
                pending = pending[end + len(PASTE_END):]
                self.pasting = False
                continue
            escape = pending.find(b"\x1b")
            if escape < 0:
                pending = b""
                break
            pending = pending[escape:]
            if token := INPUT_CSI.match(pending):
                pending = pending[token.end():]
            elif len(pending) <= 32 and (pending == b"\x1b" or pending.startswith(b"\x1b[")):
                break
            else:
                pending = pending[1:]
                continue
            if token[0] == b"\x1b[200~":
                self.pasting = True
                self.pressed = None
            elif mouse := MOUSE.fullmatch(token[0]):
                inside = int(mouse[2]) == 1 and start < int(mouse[1]) <= size.columns
                if mouse[3] == b"M":
                    self.pressed = size if inside else None
                else:
                    activated |= inside and self.pressed == size
                    self.pressed = None
            elif token[0].startswith(b"\x1b[<"):
                self.pressed = None
        self.pending = pending
        return activated


def run(tmux, toggle_compact):
    reader = Reader(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"))
    session = Session(tmux, reader)
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    color = "NO_COLOR" not in os.environ
    motion = color and os.environ.get("CODEX_DECK_MOTION") != "0"
    click = CompactClick()
    previous_size, previous_lines = None, []
    next_poll = 0
    values = {}
    try:
        tty.setcbreak(fd)
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[?1000h\x1b[?1006h\x1b[?2004h")
        while True:
            tick = time.monotonic()
            if tick >= next_poll:
                values = session.snapshot()
                next_poll = time.monotonic() + 0.5
            size = os.get_terminal_size(sys.stdout.fileno())
            width, height = max(1, size.columns), max(1, size.lines)
            animate = motion and height > 1
            fast = animate and values.get("state") == "Working"
            # Idle glints advance on the existing half-second poll.
            phase = int(time.monotonic() * (8 if fast else 2)) if animate else None
            lines = render(values, width, height == 1, time.time(), color, phase=phase)[:height]
            if size != previous_size:
                sys.stdout.write("\x1b[2J")
                previous_size, previous_lines = size, []
                click = CompactClick()
            for index, line in enumerate(lines):
                if index >= len(previous_lines) or line != previous_lines[index]:
                    sys.stdout.write(f"\x1b[{index + 1};1H{line}\x1b[K")
            sys.stdout.flush()
            previous_lines = lines
            delay = max(0, next_poll - time.monotonic())
            ready, _, _ = select.select([fd], [], [], min(delay, 0.125) if fast else delay)
            if ready:
                incoming = os.read(fd, 4096)
                if not incoming:
                    break
                live_size = os.get_terminal_size(sys.stdout.fileno())
                if live_size == size and click.feed(incoming, size):
                    toggle_compact()
    except (KeyboardInterrupt, BrokenPipeError, OSError):
        pass
    finally:
        reader.close()
        termios.tcsetattr(fd, termios.TCSANOW, saved)
        sys.stdout.write(RESET + "\x1b[?2004l\x1b[?1006l\x1b[?1000l\x1b[?7h\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
