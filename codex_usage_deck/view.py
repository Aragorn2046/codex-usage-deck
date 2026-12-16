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
    "five_hour": "38;5;81", "muted": "38;5;245",
}
PANE = re.compile(r"%[0-9]+")
HOST = re.compile(r"[a-z0-9][a-z0-9._-]{0,252}", re.I | re.ASCII)
PERMISSION = re.compile(r"[a-z][a-z -]{0,40}", re.I | re.ASCII)
STARTUP_TITLE = "codex-usage-deck"
FIRST_TURN = "Usage after first turn"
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
NATIVE_PERCENT = {
    key: re.compile(rf"{prefix}\s*[:=]?\s*(\d{{1,3}}(?:\.\d+)?)\s*%\s*left", re.I)
    for key, prefix in NATIVE_METRICS
}
NATIVE_STATES = {
    "ready": "Ready", "idle": "Ready", "running": "Working", "working": "Working",
    "needs you": "Needs you", "awaiting approval": "Needs you", "done": "Done",
    "interrupted": "Interrupted", "offline": "Offline",
}


def _status_fields(line):
    fields = [part.strip() for part in line.split("·")]
    if (len(fields) in (3, 4) and HOST.fullmatch(fields[-2]) and PERMISSION.fullmatch(fields[-1])
            and fields[-1].casefold() not in NATIVE_STATES):
        status = fields[:-2]
    else:
        status = fields
    if len(status) in (1, 2) and (state := NATIVE_STATES.get(status[-1].casefold())):
        if len(status) == 1:
            return {"state": state}
        match = NATIVE_PERCENT["five_hour"].fullmatch(status[0])
        if match and (left := percentage(float(match[1]))) is not None:
            return {"state": state, "five_hour": 100 - left}

    model = NATIVE_MODEL.fullmatch(fields[0])
    if model is None or len(fields) < 2:
        return None
    values = {"model": model[1], "effort": model[2] or model[3] or ""}
    for index, part in enumerate(fields[1:], 1):
        if state := NATIVE_STATES.get(part.casefold()):
            values["state"] = state
            continue
        for key, pattern in NATIVE_PERCENT.items():
            match = pattern.fullmatch(part)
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
        state_only = None
        for rows in range(1, min(5, len(preceding)) + 1):
            if values := _status_fields(" ".join(preceding[-rows:])):
                # The last row can be valid on its own after the five-hour field wraps.
                if len(values) == 1 and rows < len(preceding) and preceding[-rows - 1].rstrip().endswith("·"):
                    state_only = values
                    continue
                return values
        if state_only:
            return state_only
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


def _metric(name, value, details, width, color, key):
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
        parts.extend([("━" * filled, key), ("─" * (length - filled) + "  ", "muted")])
    parts.append((reading, key))
    parts.extend((item, "muted") for item in shown)
    return _row(parts, width, color)


def render(values, width, compact, now, color=True):
    if not values:
        hint = " " + FIRST_TURN + "  F9 Hide  F10 Compact"
        waiting = _row([(hint, "muted")], width, color)
        return [waiting] if compact else [waiting, "", "", ""]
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
    first_turn = (state in ("Ready", "Working") and not model and context is None
                  and values.get("weekly") is None and values.get("used") is None)
    if compact:
        metrics = [(f"{name} {_pct(value) if value is not None else '—'}", key)
                   for name, value, key in windows if value is not None or not first_turn]
        parts = [(state + "  ", "state")] if state else []
        if sum(len(item) + 2 for item, _ in metrics) + len(state) + 2 > width:
            parts = []
        parts.extend((item + "  ", key) for item, key in metrics)
        for detail, key in ((FIRST_TURN if first_turn else "", "muted"), (left, "context"),
                            (model_line, "context"), ("F9/F10", "muted")):
            if detail and sum(len(item) for item, _ in parts) + len(detail) <= width:
                parts.append((detail + "  ", key))
        return [_row(parts, width, color)]
    parts = [(" " + state, "state")] if state else []
    if first_turn:
        parts.append(("  " + FIRST_TURN, "muted"))
    if model_line:
        parts.append(("  " + model_line, "context"))
    if plan := values.get("plan"):
        parts.append((f"  Plan {plan[0]}/{plan[1]}", "state"))
    if (started := values.get("started")) is not None and started <= now:
        parts.append(("  " + duration(now - started), "five_hour"))
    if (total := values.get("total")) is not None:
        parts.append((f"  Session {total:,} tokens", "muted"))
    hint = "F9 Hide  F10 Compact"
    padding = width - sum(len(item) for item, _ in parts) - len(hint)
    if padding >= 2:
        parts.append((" " * padding + hint, "muted"))
    result = [_row(parts, width, color)]
    for name, value, key in windows:
        details = [left] if key == "context" else []
        if (reset := values.get(key + "_reset")) is not None:
            details.append(f"reset in {duration(reset - now)}" if reset > now else "reset due")
        if value is not None and (key != "context" or not left):
            details.append(f"{_pct(100 - value)} left")
        result.append(_metric(name, value, details, width, color, key))
    return result


def demo(color):
    now = 1_800_000_000
    sample = {
        "state": "Working", "model": "demo-model", "effort": "high", "plan": (2, 4),
        "used": 24_000, "capacity": 80_000, "total": 39_120, "started": now - 87,
        "weekly": 41, "weekly_reset": now + 148_500, "five_hour": 23, "five_hour_reset": now + 2310,
    }
    print("\n".join(render(sample, 80, False, now, color)))


_MOTION_INTERVAL = 0.125
_BAR_STYLE = {
    COLORS["context"]: (183, 189, 231),
    COLORS["weekly"]: (222, 223, 230),
    COLORS["five_hour"]: (117, 153, 195),
}
_FILLED_BAR = re.compile(r"\x1b\[(38;5;\d+)m(━+)")
_MARGIN_SHADES = (23, 24, 30, 31, 37, 31, 30, 24)


class _DeckScreen:
    """Keep the measured layout and repaint only the changed accent cells."""

    def __init__(self):
        self.size = None
        self.lines = ()
        self.bars = []
        self.margin = 0
        self.accents = {}

    def layout(self, lines, width, height, motion):
        lines = tuple(lines[:height])
        previous = self.lines if self.size == (width, height) else ()
        self.size, self.lines = (width, height), lines
        if lines == previous:
            return ""
        dirty = {
            row: line for row, line in enumerate(lines, 1)
            if row > len(previous) or line != previous[row - 1]
        }
        if motion:
            self.accents = {point: cell for point, cell in self.accents.items() if point[0] not in dirty}
            self.bars = []
            for row, line in enumerate(lines[1:], 2):
                if match := _FILLED_BAR.search(line):
                    base, fill = match.groups()
                    col = len(ANSI.sub("", line[:match.start()])) + 1
                    self.bars.append((row, col, len(fill), base))
            header = ANSI.sub("", lines[0])
            # The compact layout may start directly with a label.
            self.margin = 1 if not header or header.startswith(" ") else header.find("  ") + 1
        return "".join(f"\x1b[{row};1H\x1b[2K{line}" for row, line in dirty.items())

    def animate(self, phase, working):
        pace = phase * (2 if working else 1)
        cells = {}
        if self.margin:
            shade = _MARGIN_SHADES[pace % len(_MARGIN_SHADES)]
            cells[1, self.margin] = (" ", f"48;5;{shade}", "0")
        for row, col, fill, base in self.bars:
            glow, halo, crest = _BAR_STYLE[base]
            glint = phase // (3 if working else 6) + row
            pixels = {}
            if fill >= 5:
                pixels[(glint * 13) % fill] = glow
                if glint % 3 and fill >= 10:
                    pixels[(glint * 7 + fill // 2) % fill] = halo
            # Let the trail leave the fill before the crest passes through again.
            head = (pace + row * 7) % (fill + 8) - 3
            for trail, shade in enumerate((crest, halo, glow, glow)):
                if 0 <= head - trail < fill:
                    pixels[head - trail] = shade
            cells.update({(row, col + pixel): ("━", f"38;5;{shade}", base)
                          for pixel, shade in pixels.items()})

        output = []
        for (row, col), cell in self.accents.items():
            if (row, col) not in cells:
                glyph, _, base = cell
                output.append(f"\x1b[{row};{col}H\x1b[{base}m{glyph}{RESET}")
        for (row, col), cell in cells.items():
            if cell != self.accents.get((row, col)):
                glyph, shade, _ = cell
                output.append(f"\x1b[{row};{col}H\x1b[{shade}m{glyph}{RESET}")
        self.accents = cells
        return "".join(output)


def run(tmux):
    reader = Reader(os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"))
    session = Session(tmux, reader)
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    screen = _DeckScreen()
    motion = os.environ.get("CODEX_DECK_MOTION") != "0"
    next_poll = next_motion = 0
    phase = 0
    try:
        tty.setcbreak(fd)
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l")
        while True:
            tick = time.monotonic()
            poll = screen.size is None or tick >= next_poll
            if poll:
                values = session.snapshot()
                next_poll = time.monotonic() + 0.5
            size = os.get_terminal_size(sys.stdout.fileno())
            width, height = max(1, size.columns), max(1, size.lines)
            update = ""
            if poll or screen.size != (width, height):
                lines = render(values, width, height == 1, time.time())
                update = screen.layout(lines, width, height, motion)
            tick = time.monotonic()
            visible_motion = motion and bool(screen.margin or screen.bars)
            due = visible_motion and tick >= next_motion
            if due:
                phase = int(tick / _MOTION_INTERVAL)
                next_motion = tick + _MOTION_INTERVAL
            if visible_motion and (due or update):
                update += screen.animate(phase, values.get("state") == "Working")
            if update:
                sys.stdout.write(update)
                sys.stdout.flush()
            wake = min(next_poll, next_motion) if visible_motion else next_poll
            ready, _, _ = select.select([fd], [], [], max(0, wake - time.monotonic()))
            if ready and not os.read(fd, 4096):
                break
    except (KeyboardInterrupt, BrokenPipeError, OSError):
        pass
    finally:
        reader.close()
        termios.tcsetattr(fd, termios.TCSANOW, saved)
        sys.stdout.write(RESET + "\x1b[?7h\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
