"""Launch Codex in a private tmux window with a bottom usage deck."""

import fcntl
import json
import os
from pathlib import Path
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import tomllib

from . import __version__
from .view import STARTUP_TITLE, demo, run as run_view

NAME = "codex-usage-deck"
INNER = "CODEX_USAGE_DECK_INNER"
SESSION = "deck"
STATUS = 'tui.status_line=["model-with-reasoning","run-state","hostname","permissions"]'
TITLE = 'tui.terminal_title=["session-id"]'
SUBCOMMANDS = frozenset("""
    exec e review login logout mcp mcp-server app-server app completion sandbox debug apply a
    resume fork cloud features help doctor update acp exec-server windows-sandbox-setup
""".split())
VALUE_OPTIONS = frozenset("""
    --config -c --model -m --profile -p --image -i --sandbox -s
    --ask-for-approval -a --cd -C --add-dir --enable --disable
""".split())
FLAGS = frozenset("""
    --oss --search --full-auto
    --no-alt-screen --last --all --include-non-interactive --ephemeral
""".split())

HELP = """Usage: codex-usage-deck [CODEX OPTIONS] [PROMPT]
       codex-usage-deck resume [CODEX OPTIONS] [SESSION]
       codex-usage-deck --help | --version | --demo

F9   Show or hide the usage deck.
F10  Toggle the compact deck.
     Click the F10 control to compact or expand.
Esc  Return focus to Codex when the deck has focus.

The interactive deck requires a terminal and modern tmux.
Set CODEX_USAGE_DECK=0 to launch Codex directly.
Set CODEX_DECK_MOTION=0 to turn off gauge animation.
Run codex --help for native options and commands.
"""


def interactive_options(args):
    """Return config overrides for a known TUI route, or None for passthrough."""
    configs = []
    positionals = []
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            break
        if arg == "-" or not arg.startswith("-"):
            positionals.append(arg)
            continue
        option, equals, value = arg.partition("=")
        if option not in VALUE_OPTIONS and not equals and len(arg) > 2 and arg[:2] in VALUE_OPTIONS:
            option, equals, value = arg[:2], "=", arg[2:]
        if option in VALUE_OPTIONS:
            if not equals:
                if index == len(args):
                    return None
                value = args[index]
                index += 1
            if option in ("-c", "--config"):
                configs.append(value)
        elif arg not in FLAGS:
            return None
    if positionals and positionals[0] in SUBCOMMANDS and positionals[0] not in ("resume", "fork"):
        return None
    return configs


def _overridden(configs):
    overridden = set()
    for config in configs:
        key = config.partition("=")[0].strip()
        try:
            document = tomllib.loads(key + " = true")
        except tomllib.TOMLDecodeError:
            continue
        tui = document.get("tui", {})
        if not isinstance(tui, dict):
            return {"status_line", "terminal_title"}
        overridden.update(tui)
    return overridden


def native_command(command, configs):
    overridden = _overridden(configs)
    options = []
    if "status_line" not in overridden:
        options.extend(("-c", STATUS))
    if "terminal_title" not in overridden:
        options.extend(("-c", TITLE))
    return [command[0], *options, *command[1:]]


class Tmux:
    def __init__(self, binary, directory):
        self.binary = binary
        self.directory = Path(directory)
        self.command = [binary, "-S", str(self.directory / "tmux"), "-f", "/dev/null"]
        self.env = os.environ.copy()
        self.env.pop("TMUX", None)
        self.env.pop("TMUX_PANE", None)

    def run(self, *args, start=False):
        command = self.command if start else [*self.command, "-N"]
        return subprocess.check_output(
            [*command, *args], stderr=subprocess.DEVNULL,
            env=self.env, encoding="utf-8", errors="replace", timeout=3,
        ).removesuffix("\n")

    def set(self, option, value):
        self.run("set-option", "-g", option, value)

    def helper(self, *args):
        # Resolve the package after tmux starts a fresh process in the caller's cwd.
        entry = (
            "import sys; sys.path.insert(0,sys.argv.pop(1)); "
            "from codex_usage_deck.launch import internal; raise SystemExit(internal())"
        )
        return [
            sys.executable, "-B", "-c", entry, str(Path(__file__).resolve().parents[1]),
            *args,
        ]

    def layout_command(self, action):
        args = self.helper("layout", self.binary, str(self.directory), action)
        # run-shell expands tmux formats before invoking the shell.
        return shlex.join(args).replace("#", "##")


def layout(tmux, action):
    main, bottom, compact, hidden, width, height = tmux.run(
        "display-message", "-p", "-t", SESSION,
        "#{@cud_main}|#{@cud_bottom}|#{@cud_compact}|#{@cud_hidden}|#{window_width}|#{window_height}",
    ).split("|")
    width, height = int(width), int(height)
    panes = tmux.run("list-panes", "-t", SESSION, "-F", "#{pane_id}").splitlines()
    if main not in panes:
        return
    bottom = bottom if bottom in panes else ""
    if action == "compact":
        compact = "0" if compact == "1" else "1"
        tmux.set("@cud_compact", compact)
    if action == "hide":
        hidden = "0" if hidden == "1" else "1"
        tmux.set("@cud_hidden", hidden)
    visible = hidden != "1" and width >= 40 and height >= 12
    rows = "1" if compact == "1" or height < 17 else "5"
    if bottom and not visible:
        tmux.run("kill-pane", "-t", bottom)
        tmux.set("@cud_bottom", "")
    elif visible and not bottom:
        bottom = tmux.run(
            "split-window", "-dPv", "-l", rows, "-t", main, "-F", "#{pane_id}",
            "--", *tmux.helper("view", tmux.binary, str(tmux.directory)),
        )
        tmux.run("select-pane", "-t", main)
        tmux.set("@cud_bottom", bottom)
    elif bottom:
        tmux.run("resize-pane", "-t", bottom, "-y", rows)
        if action == "compact":
            tmux.run("select-pane", "-t", main)


def locked_layout(tmux, action):
    try:
        with (tmux.directory / "layout.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            layout(tmux, action)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass  # The private window can resize or exit while a helper runs.


def configure(tmux, size, address):
    main = tmux.run(
        "new-session", "-dP", "-F", "#{pane_id}", "-s", SESSION,
        "-x", str(max(1, size.columns)), "-y", str(max(1, size.lines)),
        "-e", f"{INNER}=1", "--", *tmux.helper("pane", address), start=True,
    )
    for key, value in {
        "status": "off", "prefix": "None", "prefix2": "None", "mouse": "on",
        "default-shell": "/bin/sh", "@cud_main": main, "@cud_bottom": "",
        "@cud_compact": "0", "@cud_hidden": "0",
    }.items():
        tmux.set(key, value)
    tmux.run("select-pane", "-t", main, "-T", STARTUP_TITLE)
    for key, value in {
        "escape-time": "50", "extended-keys": "always", "extended-keys-format": "csi-u",
    }.items():
        tmux.run("set-option", "-s", key, value)
    layout(tmux, "initial")
    for key, action in (("F9", "hide"), ("F10", "compact")):
        tmux.run("bind-key", "-n", key, "run-shell", tmux.layout_command(action))
    tmux.run("bind-key", "-n", "S-Enter", "send-keys", "-H",
             "1b", "5b", "31", "33", "3b", "32", "75")
    tmux.run("bind-key", "-n", "Escape", "if-shell", "-F",
             "#{==:#{pane_id},#{@cud_main}}", "send-keys Escape", f"select-pane -t {main}")
    tmux.run("set-hook", "-g", "window-resized",
             "run-shell -b " + shlex.quote(tmux.layout_command("resize")))
    tmux.run("set-hook", "-g", "pane-exited",
             'if-shell -F "#{==:#{hook_pane},#{@cud_main}}" kill-server')


def run_pane(address):
    # Arguments travel over a socket inside a 0700 directory.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.connect(address)
        with channel.makefile("rb") as source:
            request = source.readline()
        if not request.endswith(b"\n"):
            return 0
        try:
            child = subprocess.Popen(json.loads(request))
        except OSError:
            print(f"{NAME}: could not start Codex.", file=sys.stderr)
            status = 127
        else:
            status = child.poll()
            while status is None:
                if select.select([channel], [], [], 0.2)[0] and not channel.recv(1):
                    return 0
                status = child.poll()
        channel.sendall(str(status).encode("ascii"))
        return 0


def _wait_attached(tmux, client):
    deadline = time.monotonic() + 3
    while client.poll() is None and time.monotonic() < deadline:
        if tmux.run("list-clients", "-t", SESSION, "-F", "#{client_pid}"):
            return True
        time.sleep(0.03)
    return False


def _exit_status(channel, client):
    status = bytearray()
    channel.settimeout(0.2)
    while True:
        try:
            chunk = channel.recv(32)
        except TimeoutError:
            if client.poll() is not None:
                return 1
            continue
        if not chunk:
            break
        status.extend(chunk)
    try:
        code = int(status)
    except ValueError:
        return 1
    return code if code >= 0 else 128 - code


class DeckSignal(BaseException):
    def __init__(self, number):
        self.number = number


def _interrupt(number, _frame):
    raise DeckSignal(number)


def _serve(tmux, size, command):
    address = str(tmux.directory / "argv")
    client = None
    committed = False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(address)
            listener.listen(1)
            listener.settimeout(3)
            configure(tmux, size, address)
            channel, _ = listener.accept()
            with channel:
                client = subprocess.Popen(
                    [*tmux.command, "-N", "attach-session", "-E", "-t", SESSION], env=tmux.env,
                )
                if not _wait_attached(tmux, client):
                    return None
                tmux.run("set-option", "-s", "exit-unattached", "on")
                payload = json.dumps(command).encode() + b"\n"
                channel.settimeout(3)
                committed = True
                channel.sendall(payload)
                return _exit_status(channel, client)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 1 if committed else None
    finally:
        try:
            tmux.run("kill-server")
        except (OSError, subprocess.SubprocessError):
            pass
        if client is not None:
            try:
                client.wait(timeout=2)
            except subprocess.TimeoutExpired:
                client.terminate()
                try:
                    client.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    client.kill()
                    client.wait()


def try_launch(binary, command):
    try:
        size = os.get_terminal_size(sys.stdout.fileno())
        with tempfile.TemporaryDirectory(prefix="cud-") as directory:
            handlers = {sig: signal.signal(sig, _interrupt)
                        for sig in (signal.SIGHUP, signal.SIGTERM)}
            try:
                return _serve(Tmux(binary, directory), size, command)
            finally:
                for sig, previous in handlers.items():
                    signal.signal(sig, previous)
    except DeckSignal as error:
        return 128 + error.number
    except KeyboardInterrupt:
        return 130
    except OSError:
        return None


def main():
    args = sys.argv[1:]
    if args in (["--help"], ["-h"]):
        print(HELP, end="")
        return 0
    if args == ["--version"]:
        print(f"{NAME} {__version__}")
        return 0
    if args == ["--demo"]:
        demo(sys.stdout.isatty() and "NO_COLOR" not in os.environ)
        return 0
    binary = shutil.which("codex")
    if binary is None:
        print(f"{NAME}: install the Codex CLI and ensure 'codex' is on PATH.", file=sys.stderr)
        return 127

    command = [binary, *args]
    configs = interactive_options(args)
    if (configs is not None and sys.stdin.isatty() and sys.stdout.isatty()
            and sys.stderr.isatty() and os.environ.get("TERM") not in (None, "", "dumb")
            and os.environ.get("CODEX_USAGE_DECK") != "0" and os.environ.get(INNER) != "1"):
        tmux = shutil.which("tmux")
        if tmux:
            result = try_launch(tmux, native_command(command, configs))
            if result is not None:
                return result
        print(f"{NAME}: usage deck unavailable. Check that modern tmux is installed. Starting Codex directly.",
              file=sys.stderr)
    try:
        os.execv(binary, command)
    except OSError:
        print(f"{NAME}: could not run the Codex executable on PATH.", file=sys.stderr)
        return 126


def internal():
    action, *args = sys.argv[1:]
    if action == "pane":
        return run_pane(*args)
    tmux = Tmux(*args[:2])
    if action == "view":
        run_view(tmux, lambda: locked_layout(tmux, "compact"))
    elif action == "layout":
        locked_layout(tmux, args[2])
    return 0
