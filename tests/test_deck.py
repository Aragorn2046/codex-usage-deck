import io
import os
import subprocess
import sys
import tomllib
import unittest
from unittest.mock import Mock, patch

from codex_usage_deck import launch, view

FOOTER = "fixture-model high · context 70% left · weekly 59% left · 5h 77% left · Ready\n? for shortcuts"
TITLE = "00000000-0000-7000-8000-000000000001"


class ViewTests(unittest.TestCase):
    def test_native_footer_with_ansi_and_wrapping(self):
        capture = "\x1b]0;ignored\x07\x1b[32m" + FOOTER.replace(" · weekly", " ·\nweekly") + "\x1b[0m"
        self.assertEqual(view.parse_footer(capture), {
            "model": "fixture-model", "effort": "high", "context": 30.0,
            "weekly": 41.0, "five_hour": 23.0, "state": "Ready",
        })
        self.assertEqual(view.parse_footer(FOOTER + "\nAdditional output"), {})

    def test_startup_footer_without_reading_sessions(self):
        tmux = Mock()
        tmux.run.side_effect = ["%0", "24\t" + view.STARTUP_TITLE, FOOTER, view.STARTUP_TITLE]
        reader = Mock()
        self.assertEqual(view.Session(tmux, reader).snapshot()["weekly"], 41)
        reader.snapshot.assert_not_called()

    def test_minimal_footer_waits_for_current_thread_usage(self):
        help_row = "\n? for shortcuts"
        short = "Ready · example-host · Full Access" + help_row
        self.assertEqual(view.parse_footer(short), {"state": "Ready"})
        self.assertEqual(view.parse_footer("5h 82% left ·\n" + short),
                         {"state": "Ready", "five_hour": 18})
        self.assertEqual(view.parse_footer("5h 82% left · Ready" + help_row),
                         {"state": "Ready", "five_hour": 18})
        self.assertEqual(view.parse_footer("Ready" + help_row), {"state": "Ready"})
        self.assertEqual(view.parse_footer(short.replace("example-host", "not a hostname")), {})
        self.assertEqual(view.parse_footer(short.splitlines()[0]), {})
        tmux, reader = Mock(), Mock()
        tmux.run.side_effect = ["%0", "24\t" + view.STARTUP_TITLE, short, view.STARTUP_TITLE,
                                "%0", "24\t" + TITLE, short, TITLE]
        session = view.Session(tmux, reader)
        values = session.snapshot()
        reader.snapshot.assert_not_called()
        for compact in (True, False):
            display = "\n".join(view.render(values, 40, compact, 0, color=False))
            self.assertIn("Ready", display)
            self.assertIn("Usage after first turn", display)
            self.assertNotIn("%", display)

        reader.snapshot.return_value = {"model": "demo-model", "effort": "high",
                                        "used": 200, "capacity": 1000, "weekly": 25}
        display = "\n".join(view.render(session.snapshot(), 80, False, 0, color=False))
        reader.snapshot.assert_called_once_with(TITLE)
        for label in ("demo-model high", "20% used", "25% used"):
            self.assertIn(label, display)
        self.assertNotIn("Usage after first turn", display)

    def test_title_change_during_capture_discards_footer_and_metrics(self):
        tmux = Mock()
        tmux.run.side_effect = ["%0", "24\t" + TITLE, FOOTER, view.STARTUP_TITLE]
        reader = Mock()
        self.assertEqual(view.Session(tmux, reader).snapshot(), {})
        reader.snapshot.assert_not_called()

    def test_disk_windows_and_native_context_complement_each_other(self):
        tmux = Mock()
        tmux.run.side_effect = ["%0", "24\t" + TITLE, FOOTER, TITLE]
        reader = Mock()
        reader.snapshot.return_value = {"weekly": 42, "weekly_reset": 200}
        values = view.Session(tmux, reader).snapshot()
        self.assertEqual((values["weekly"], values["weekly_reset"], values["context"]), (42, 200, 30))
        reader.snapshot.assert_called_once_with(TITLE)

    def test_render_responsive_gauges_and_resets(self):
        values = {"state": "Working", "used": 1234, "capacity": 2000, "weekly": 42,
                  "five_hour": 18, "weekly_reset": 310, "five_hour_reset": 160}
        for width in (40, 60, 120):
            with self.subTest(width=width):
                lines = view.render(values, width, False, 100, color=False)
                self.assertEqual(len(lines), 4)
                self.assertTrue(all(len(line) <= width for line in lines))
                self.assertIn("766 tokens left", lines[1])
                self.assertIn("reset in 3m", lines[2])
                self.assertIn("reset in 1m", lines[3])
                self.assertIn("5h 18%", view.render(values, width, True, 100, color=False)[0])


class LauncherTests(unittest.TestCase):
    def test_routes_machine_commands_as_passthrough(self):
        for args in (["exec", "--json"], ["-c", "a=2", "exec"], ["mcp", "list"],
                     ["resume", "--help"], ["--unknown"], ["--help", "resume"]):
            self.assertIsNone(launch.interactive_options(args))
        self.assertEqual(launch.interactive_options(["--profile", "sample", "resume", "--last"]), [])
        self.assertEqual(launch.interactive_options(["--", "exec"]), [])

    def test_preserves_explicit_footer_and_titles(self):
        configs = ['tui."status_line"=["model-with-reasoning"]']
        args = ["codex", "-c", configs[0], "resume", "--last"]
        proposed = launch.native_command(args, configs)
        self.assertEqual(proposed, ["codex", "-c", launch.TITLE, *args[1:]])
        self.assertEqual(launch.native_command(args, ["tui={}"]), args)
        defaults = launch.native_command(["codex"], [])
        self.assertEqual(tomllib.loads(defaults[2])["tui"]["status_line"],
                         ["five-hour-limit", "run-state"])

    def test_noninteractive_launch_preserves_argv(self):
        argv = ["codex-usage-deck", "exec", "--json", "literal ; $value"]
        with patch.object(sys, "argv", argv), patch.object(sys, "stdin", io.StringIO()), \
                patch.object(launch.shutil, "which", return_value="/fixture/codex"), \
                patch.object(launch.os, "execv", return_value=None) as execute, \
                patch.object(launch, "try_launch") as deck:
            launch.main()
        execute.assert_called_once_with("/fixture/codex", ["/fixture/codex", *argv[1:]])
        deck.assert_not_called()

    def test_inner_and_explicit_disable_skip_tmux(self):
        for environment in ({launch.INNER: "1"}, {"CODEX_USAGE_DECK": "0"}):
            with self.subTest(environment=environment), patch.dict(os.environ, {"TERM": "xterm", **environment}), \
                    patch.object(sys, "argv", ["codex-usage-deck", "resume", "--last"]), \
                    patch.object(sys, "stdin", Mock()), patch.object(sys, "stdout", Mock()), \
                    patch.object(sys, "stderr", Mock()), patch.object(launch.os, "execv"), \
                    patch.object(launch.shutil, "which", return_value="/fixture/codex") as which:
                launch.main()
                which.assert_called_once_with("codex")

    def test_missing_codex_is_actionable(self):
        with patch.object(sys, "argv", ["codex-usage-deck"]), patch.object(sys, "stderr", io.StringIO()) as stderr, \
                patch.object(launch.shutil, "which", return_value=None):
            self.assertEqual(launch.main(), 127)
            self.assertIn("PATH", stderr.getvalue())

    def test_module_entry_points_work_without_codex(self):
        for option, expected in (("--help", "F10"), ("--version", "0.1.0"), ("--demo", "56,000 tokens left")):
            with self.subTest(option=option):
                result = subprocess.run([sys.executable, "-B", "-m", "codex_usage_deck", option],
                                        env={"PATH": ""}, capture_output=True, text=True, check=True)
                self.assertIn(expected, result.stdout)
                self.assertEqual(result.stderr, "")
