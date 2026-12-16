"""Read usage and progress from only the rollout selected by the native title."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import errno
import json
import math
import os
from pathlib import Path
import re
import stat
import time
import uuid

UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
PREFIX = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{5}")
ROLLOUT = re.compile(
    rf"rollout-[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T[0-9]{{2}}-[0-9]{{2}}-[0-9]{{2}}"
    rf"(?:\.[0-9]+)?-({UUID})\.jsonl"
)
FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
MAX_LINE = 1024 * 1024
MODEL = re.compile(r"[a-z0-9][a-z0-9._-]{0,80}", re.ASCII | re.I)
EFFORT = re.compile(r"default|auto|none|off|minimal|low|medium|med|high|x[-_ ]?high|extra[-_ ]high|max", re.I)


def title_pin(title):
    """Match only the native full UUID or its exact UUIDv7 abbreviation."""
    if re.fullmatch(UUID, title.lower()):
        return title.lower()
    prefix = title.removesuffix("...").lower()
    return prefix if title.endswith("...") and PREFIX.fullmatch(prefix) else ""


def mapping(value):
    return value if isinstance(value, dict) else {}


def integer(value):
    return value if type(value) is int and 0 <= value < 2**63 else None


def percentage(value):
    return value if type(value) in (float, int) and 0 <= value <= 100 else None


def timestamp(value):
    if isinstance(value, str):
        try:
            date = datetime.fromisoformat(value)
            return date.timestamp() if date.tzinfo is not None else None
        except (ValueError, OverflowError, OSError):
            return None
    if type(value) in (float, int) and 0 <= value < 2**53 and math.isfinite(value):
        return value
    return None


def label(value, pattern):
    return value if isinstance(value, str) and pattern.fullmatch(value) else ""


def decode(raw):
    try:
        return mapping(json.loads(raw))
    except (ValueError, RecursionError):
        return {}


@contextmanager
def directory(parts):
    fd = os.open("/", FLAGS | os.O_DIRECTORY)
    try:
        for part in parts:
            child = os.open(part, FLAGS | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def uuid_days(pin):
    thread = uuid.UUID(pin.ljust(36, "0"))
    if thread.version != 7:
        return ()
    try:
        date = datetime.fromtimestamp((thread.int >> 80) / 1000, timezone.utc).date()
        return tuple(tuple((date + timedelta(days=offset)).isoformat().split("-"))
                     for offset in (0, -1, 1))
    except (ValueError, OverflowError, OSError):
        return ()


def stamp(fd):
    info = os.fstat(fd)
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns


class Lookup:
    def __init__(self, root):
        self.root = root
        self.pin = ""
        self.scan = None
        self.stamps = {}
        self.match = None

    def close(self):
        if self.scan is not None:
            self.scan.close()
            self.scan = None

    def _entries(self, day, levels):
        try:
            with directory((*self.root, *day)) as fd, os.scandir(fd) as entries:
                self.stamps[day] = stamp(fd)
                for entry in entries:
                    yield None  # Bound work even in directories with no matches.
                    if levels:
                        width = 4 if not day else 2
                        if len(entry.name) == width and re.fullmatch(r"[0-9]+", entry.name):
                            yield from self._entries((*day, entry.name), levels - 1)
                    elif (match := ROLLOUT.fullmatch(entry.name)) and match[1].startswith(self.pin):
                        yield (*day, entry.name), match[1]
        except OSError as error:
            if error.errno not in (errno.ENOENT, errno.ENOTDIR):
                raise
            self.stamps[day] = None

    def _search(self, days):
        for day in days:
            yield from self._entries(day, 0 if day else 3)

    def _unchanged(self):
        for day, before in self.stamps.items():
            try:
                with directory((*self.root, *day)) as fd:
                    after = stamp(fd)
            except OSError as error:
                if error.errno not in (errno.ENOENT, errno.ENOTDIR):
                    raise
                after = None
            if before != after:
                return False
        return True

    def find(self, pin):
        try:
            if pin != self.pin or (self.scan is None and not self._unchanged()):
                self.close()
                self.pin, self.stamps, self.match = pin, {}, None
                days = uuid_days(pin)
                # A shortened title without a usable date cannot pin a rollout.
                if days or len(pin) == 36:
                    self.scan = self._search(days or ((),))
            if self.scan is None:
                return self.match
            for _ in range(2048):
                item = next(self.scan, False)
                if item is False:
                    self.close()
                    if self._unchanged():
                        return self.match
                    self.pin, self.match = "", None
                    return None
                if item is not None:
                    if self.match is not None:
                        self.close()
                        self.match = None
                        return None
                    self.match = item
        except OSError:
            self.close()
            self.pin, self.match = "", None
        return None


class Reader:
    def __init__(self, home):
        root = Path(os.path.abspath(os.path.expanduser(home)), "sessions")
        self.root = root.parts[1:]
        self.lookup = Lookup(self.root)
        self.relative = None
        self.pin = self.thread = ""
        self._reset()

    def _reset(self):
        self.values = {}
        self.identity = None
        self.offset = 0
        self.prefix = self.anchor = b""
        self.partial = bytearray()
        self.dropping = self.verified = False

    def close(self):
        self.lookup.close()
        self.lookup.pin = ""
        self.relative = None
        self.pin = self.thread = ""
        self._reset()

    def snapshot(self, pin):
        if not (re.fullmatch(UUID, pin) or PREFIX.fullmatch(pin)):
            self.close()
            return {}
        if pin != self.pin:
            self.close()
            self.pin = pin
        candidate = self.lookup.find(pin)
        if candidate and self.thread and candidate[1] != self.thread:
            candidate = None
        relative = candidate[0] if candidate else None
        if relative != self.relative:
            self.relative = relative
            self._reset()
        if candidate:
            try:
                self._tail(relative, candidate[1])
            except (OSError, ValueError):
                self._reset()
            if self.verified:
                self.thread = candidate[1]
        return self.values.copy() if self.verified else {}

    def _tail(self, relative, thread):
        *day, name = relative
        with directory((*self.root, *day)) as parent:
            before = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise ValueError
            fd = os.open(name, FLAGS | os.O_NONBLOCK, dir_fd=parent)
            try:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino)):
                    raise ValueError
                self._read(fd, info, thread)
            finally:
                os.close(fd)

    def _read(self, fd, info, thread):
        identity = info.st_dev, info.st_ino
        if (identity != self.identity or info.st_size < self.offset
                or os.pread(fd, len(self.prefix), 0) != self.prefix
                or os.pread(fd, len(self.anchor), self.offset - len(self.anchor)) != self.anchor):
            self._reset()
            self.identity = identity
        remaining = min(4 * MAX_LINE, info.st_size - self.offset)
        deadline = time.monotonic() + 0.05
        while remaining and time.monotonic() < deadline:
            chunk = os.pread(fd, min(64 * 1024, remaining), self.offset)
            if not chunk:
                break
            self._consume(chunk, thread)
            self.offset += len(chunk)
            remaining -= len(chunk)
            self.prefix = (self.prefix + chunk[:256])[:256]
            self.anchor = (self.anchor + chunk)[-256:]

    def _consume(self, chunk, thread):
        lines = chunk.split(b"\n")
        for index, line in enumerate(lines):
            complete = index < len(lines) - 1
            if not self.dropping and len(line) + len(self.partial) <= MAX_LINE:
                self.partial.extend(line)
                if complete:
                    self._line(self.partial, thread)
                    self.partial.clear()
            else:
                if not self.verified:
                    raise ValueError
                self.partial.clear()
                self.dropping = not complete

    def _line(self, line, thread):
        if not line.strip():
            return
        entry = decode(line)
        kind = entry.get("type")
        payload = mapping(entry.get("payload"))
        if not self.verified or kind == "session_meta":
            if kind != "session_meta" or payload.get("id") != thread:
                raise ValueError
            if not self.verified:
                self.verified = True
                self.values["state"] = "Ready"
        elif kind == "turn_context":
            model = label(payload.get("model"), MODEL)
            if model and model != self.values.get("model"):
                self.values.pop("effort", None)
                if "model" in self.values:
                    self.values.pop("used", None)
                    self.values.pop("capacity", None)
                self.values["model"] = model
            if effort := label(payload.get("effort") or payload.get("reasoning_effort"), EFFORT):
                self.values["effort"] = effort
        elif kind == "event_msg":
            self._event(payload, entry.get("timestamp"))
        elif kind == "response_item" and payload.get("name") == "update_plan":
            if payload.get("type") in ("function_call", "custom_tool_call"):
                arguments = payload.get("arguments", payload.get("input"))
                self._plan(decode(arguments) if isinstance(arguments, str) else mapping(arguments))

    def _event(self, payload, when):
        kind = payload.get("type")
        if kind in ("task_started", "turn_started"):
            started = timestamp(payload.get("started_at"))
            self.values.update(state="Working", started=started if started is not None else timestamp(when))
            if capacity := integer(payload.get("model_context_window")):
                if capacity != self.values.get("capacity"):
                    self.values.pop("used", None)
                self.values["capacity"] = capacity
        elif kind in ("task_complete", "turn_completed", "turn_aborted"):
            self.values.update(state="Interrupted" if kind == "turn_aborted" else "Done", started=None)
        elif kind == "token_count":
            self._metrics(payload)
        elif kind == "plan_update":
            self._plan(payload)
        elif kind == "item_completed":
            item = mapping(payload.get("item"))
            if item.get("type") == "plan":
                self._plan(item)

    def _plan(self, payload):
        plan = payload.get("plan")
        if isinstance(plan, list):
            statuses = [mapping(step).get("status") for step in plan]
            if all(status in ("pending", "in_progress", "completed") for status in statuses):
                self.values["plan"] = (statuses.count("completed"), len(statuses))

    def _metrics(self, payload):
        info = mapping(payload.get("info"))
        last = mapping(info.get("last_token_usage"))
        if last:
            input_tokens = integer(last.get("input_tokens"))
            cached = integer(last.get("cached_input_tokens"))
            if input_tokens and cached is not None and cached <= input_tokens:
                self.values["cache_latest"] = (cached, input_tokens - cached)
            else:
                self.values.pop("cache_latest", None)
        for key, raw in (
            ("used", last.get("total_tokens")),
            ("total", mapping(info.get("total_token_usage")).get("total_tokens")),
            ("capacity", info.get("model_context_window")),
        ):
            value = integer(raw)
            if value is not None and (key != "capacity" or value > 0):
                self.values[key] = value
        limits = mapping(payload.get("rate_limits"))
        for slot in ("primary", "secondary"):
            window = mapping(limits.get(slot))
            field = {10080: "weekly", 300: "five_hour"}.get(integer(window.get("window_minutes")))
            if field:
                value = percentage(window.get("used_percent"))
                if value is not None:
                    self.values[field] = value
                if "resets_at" in window:
                    self.values[field + "_reset"] = timestamp(window.get("resets_at"))
