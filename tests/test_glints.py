import io
import os
import unittest
from unittest.mock import Mock, patch

from codex_usage_deck import view


class GlintTests(unittest.TestCase):
    def test_glint_stays_in_fill_and_reverses_at_each_end(self):
        values = {"context": 25, "weekly": 50, "five_hour": 100}
        static = view.render(values, 80, False, 100)
        for index, key in enumerate(("context", "weekly", "five_hour"), 1):
            with self.subTest(key=key):
                text = view.ANSI.sub("", static[index])
                filled = text.count("━")
                bright = f"\x1b[{view.COLORS['highlight']}m━{view.RESET}"
                shoulder = f"\x1b[{view.COLORS[key + '_glint']}m━━{view.RESET}"
                muted = f"\x1b[{view.COLORS['muted']}m"
                for phase, position in ((0, 0), (1, 1), (filled - 1, filled - 1),
                                        (filled, filled - 2), (2 * (filled - 1), 0)):
                    line = view.render(values, 80, False, 100, phase=phase)[index]
                    self.assertEqual(view.ANSI.sub("", line), text)
                    self.assertIn(shoulder, line)
                    self.assertEqual(line.count(bright), 1)
                    self.assertEqual(line.split(bright)[0].count("━"), position)
                    self.assertEqual(line.split(muted, 1)[1], static[index].split(muted, 1)[1])

    def test_single_cell_changes_color_and_empty_gauges_stay_static(self):
        values = {"context": 2, "weekly": 0}
        first = view.render(values, 80, False, 100, phase=0)
        second = view.render(values, 80, False, 100, phase=1)
        self.assertEqual(first[1].count("━"), 1)
        self.assertNotEqual(first[1], second[1])
        self.assertEqual(view.ANSI.sub("", first[1]), view.ANSI.sub("", second[1]))
        self.assertEqual(first[2:], second[2:])
        self.assertEqual(view.render(values, 80, False, 100, color=False, phase=1),
                         view.render(values, 80, False, 100, color=False))

    def test_live_cadence_keeps_polling_and_screen_clears_fixed(self):
        cases = (("Ready", {}, 5, 2), ("Working", {}, 5, 8),
                 ("Working", {"CODEX_DECK_MOTION": "0"}, 5, 1),
                 ("Working", {"NO_COLOR": "1"}, 5, 1), ("Working", {}, 1, 0))
        for state, environment, height, frames in cases:
            with self.subTest(state=state, environment=environment, height=height):
                elapsed = 0
                poll_times = []

                def snapshot():
                    poll_times.append(elapsed)
                    return {"state": state, "weekly": 50}

                def wait(_readers, _writers, _errors, delay):
                    nonlocal elapsed
                    elapsed += delay
                    return ([0] if elapsed >= 1 else [], [], [])

                session = Mock()
                session.snapshot.side_effect = snapshot
                stdout = Mock()
                toggle = Mock()
                with patch.dict(os.environ, environment, clear=True), \
                        patch.object(view, "Reader"), patch.object(view, "Session", return_value=session), \
                        patch.object(view.sys, "stdout", stdout), patch.object(view.sys, "stdin", Mock()), \
                        patch.object(view.termios, "tcgetattr"), patch.object(view.termios, "tcsetattr"), \
                        patch.object(view.tty, "setcbreak"), patch.object(view.os, "read", return_value=b""), \
                        patch.object(view.os, "get_terminal_size", return_value=os.terminal_size((80, height))), \
                        patch.object(view.time, "monotonic", side_effect=lambda: elapsed), \
                        patch.object(view.select, "select", side_effect=wait):
                    view.run(Mock(), toggle)

                writes = [call.args[0] for call in stdout.write.call_args_list]
                self.assertEqual(poll_times, [0, 0.5])
                self.assertEqual(sum(line.startswith("\x1b[3;1H") for line in writes), frames)
                self.assertEqual(sum("··" in line and "•" in line for line in writes), 8 if frames == 8 else 0)
                self.assertEqual(writes.count("\x1b[2J"), 1)
                toggle.assert_not_called()

    def test_demo_is_static(self):
        output = io.StringIO()
        with patch.object(view.sys, "stdout", output):
            view.demo(color=True)
        self.assertIn("56,000 tokens left", output.getvalue())
        for key in ("highlight", "context_glint", "weekly_glint", "five_hour_glint", "activity_trail"):
            self.assertNotIn(f"\x1b[{view.COLORS[key]}m", output.getvalue())
