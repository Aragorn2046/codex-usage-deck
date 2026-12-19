import io
import os
from pathlib import Path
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

    def test_slim_native_footer_keeps_model_and_state_available(self):
        footer = "fixture-model high · Ready · example · Workspace\n? for shortcuts"
        self.assertEqual(view.parse_footer(footer), {
            "model": "fixture-model", "effort": "high", "state": "Ready",
        })

    def test_startup_footer_without_reading_sessions(self):
        tmux = Mock()
        tmux.run.side_effect = ["%0", "24\t" + view.STARTUP_TITLE, FOOTER, view.STARTUP_TITLE]
        reader = Mock()
        self.assertEqual(view.Session(tmux, reader).snapshot()["weekly"], 41)
        reader.snapshot.assert_not_called()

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
                self.assertEqual(len(lines), 5)
                self.assertTrue(all(len(line) <= width for line in lines))
                self.assertIn("766 tokens left", lines[1])
                self.assertIn("reset in 3m", lines[2])
                self.assertIn("reset in 1m", lines[3])
                self.assertIn("5h 18%", view.render(values, width, True, 100, color=False)[0])

    def test_cache_counts_and_motion_preserve_visible_metrics(self):
        values = {"state": "Working", "weekly": 50, "cache_latest": (16_000, 4_000)}
        static = view.render(values, 80, False, 100, color=True)
        animated = view.render(values, 80, False, 100, color=True, phase=0)
        self.assertNotEqual(static, animated)
        self.assertEqual([view.ANSI.sub("", line) for line in static[1:]],
                         [view.ANSI.sub("", line) for line in animated[1:]])
        self.assertIn("16,000 cached · 4,000 uncached · 80% hit", static[-1])
        self.assertEqual(static[-1], view.render(values, 80, False, 900_000, color=True)[-1])
        self.assertIn("Latest request unavailable", view.render({"state": "Ready"}, 40, False, 100)[-1])

    def test_click_requires_press_and_release_on_the_current_control(self):
        click = view.CompactClick()
        size = os.terminal_size((40, 5))
        self.assertFalse(click.feed(b"\x1b[<0;40;1m", size))
        self.assertFalse(click.feed(b"\x1b[<0;40", size))
        self.assertTrue(click.feed(b";1M\x1b[<0;40;1m", size))
        self.assertFalse(click.feed(b"\x1b[<0;2;1M\x1b[<0;40;1m", size))
        self.assertFalse(click.feed(b"\x1b[<0;40;1M", size))
        self.assertFalse(click.feed(b"\x1b[<0;40;1m", os.terminal_size((40, 1))))
        self.assertFalse(click.feed(b"\x1b[200~\x1b[<0;40;1M\x1b[<0;40;1m\x1b[201~", size))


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
        self.assertEqual(launch.STATUS.count("model-with-reasoning"), 1)
        for field in ("run-state", "hostname", "permissions"):
            self.assertIn(field, launch.STATUS)
        for field in ("context-remaining", "five-hour-limit", "weekly-limit"):
            self.assertNotIn(field, launch.STATUS)

    def test_compact_layout_resizes_and_returns_focus_to_codex(self):
        for current, expected in (("0", "1"), ("1", "5")):
            with self.subTest(current=current):
                tmux = Mock()
                tmux.run.side_effect = [f"%0|%1|{current}|0|80|24", "%0\n%1", "", ""]
                launch.layout(tmux, "compact")
                tmux.run.assert_any_call("resize-pane", "-t", "%1", "-y", expected)
                tmux.run.assert_called_with("select-pane", "-t", "%0")

    def test_hide_layout_only_closes_the_usage_pane(self):
        tmux = Mock()
        tmux.run.side_effect = ["%0|%1|0|0|80|24", "%0\n%1", ""]
        launch.layout(tmux, "hide")
        tmux.run.assert_called_with("kill-pane", "-t", "%1")
        tmux.set.assert_any_call("@cud_hidden", "1")
        tmux.set.assert_called_with("@cud_bottom", "")

    def test_noninteractive_launch_preserves_argv(self):
        argv = ["codex-usage-deck", "exec", "--json", "literal ; $value"]
        with patch.object(sys, "argv", argv), patch.object(sys, "stdin", io.StringIO()), \
                patch.object(launch.shutil, "which", return_value="/fixture/codex"), \
                patch.object(launch.os, "execv", return_value=None) as execute, \
                patch.object(launch, "try_launch") as deck:
            launch.main()
        execute.assert_called_once_with("/fixture/codex", ["/fixture/codex", *argv[1:]])
        deck.assert_not_called()

    def test_interactive_resume_passes_session_and_prompt_as_literal_arguments(self):
        args = ["resume", TITLE, "literal ; $value"]
        with patch.dict(os.environ, {"TERM": "xterm", "CODEX_USAGE_DECK": "1", launch.INNER: "0"}), \
                patch.object(sys, "argv", ["codex-usage-deck", *args]), \
                patch.object(sys, "stdin", Mock()), patch.object(sys, "stdout", Mock()), \
                patch.object(sys, "stderr", Mock()), patch.object(launch.os, "execv") as execute, \
                patch.object(launch.shutil, "which", side_effect=["/fixture/codex", "/fixture/tmux"]), \
                patch.object(launch, "try_launch", return_value=0) as deck:
            self.assertEqual(launch.main(), 0)
        deck.assert_called_once_with("/fixture/tmux", ["/fixture/codex", "-c", launch.STATUS, "-c",
                                                      launch.TITLE, *args])
        execute.assert_not_called()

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
        for option, expected in (("--help", "F10"), ("--version", "0.3.0"), ("--demo", "56,000 tokens left")):
            with self.subTest(option=option):
                result = subprocess.run([sys.executable, "-B", "-m", "codex_usage_deck", option],
                                        env={"PATH": ""}, capture_output=True, text=True, check=True)
                self.assertIn(expected, result.stdout)
                self.assertEqual(result.stderr, "")

    def test_package_metadata_version(self):
        metadata = Path(__file__).resolve().parents[1] / "pyproject.toml"
        with metadata.open("rb") as file:
            self.assertEqual(tomllib.load(file)["project"]["version"], "0.3.0")
