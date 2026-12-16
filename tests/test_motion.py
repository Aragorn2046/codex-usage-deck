import io
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from codex_usage_deck import view


class MotionTests(unittest.TestCase):
    def test_idle_sweep_and_glints_stay_inside_the_static_fill(self):
        values = {"state": "Ready", "context": 0, "weekly": 41, "five_hour": 100}
        lines = view.render(values, 80, False, 100)
        plain = [view.ANSI.sub("", line) for line in lines]
        screen = view._DeckScreen()
        screen.layout(lines, 80, 4, True)
        frames = []
        swept = set()
        for phase in range(24):
            frames.append(screen.animate(phase, False))
            for (row, col), (glyph, _, _) in screen.accents.items():
                self.assertEqual(plain[row - 1][col - 1], glyph)
                self.assertNotEqual(row, 2)
                if row == 3:
                    swept.add(col)
            self.assertEqual(screen.lines, tuple(lines))
        self.assertGreater(len(set(frames)), 12)
        self.assertGreater(len(swept), 8)
        self.assertTrue(all("\x1b[2J" not in frame and "\x1b[2K" not in frame for frame in frames))
        self.assertIn("41% used", plain[2])
        self.assertIn("100% used", plain[3])
        self.assertEqual(tuple(map(len, plain)), (80, 80, 80, 80))

    def test_activity_changes_the_sweep_and_a_quota_reset_removes_it(self):
        screen = view._DeckScreen()
        lines = view.render({"weekly": 80}, 80, False, 100)
        screen.layout(lines, 80, 4, True)
        screen.animate(5, False)
        idle = {point for point in screen.accents if point[0] == 3}
        screen.animate(5, True)
        working = {point for point in screen.accents if point[0] == 3}
        self.assertTrue(idle and working)
        self.assertNotEqual(idle, working)
        reset = view.render({"weekly": 0}, 80, False, 100)
        self.assertIn("\x1b[3;1H\x1b[2K", screen.layout(reset, 80, 4, True))
        screen.animate(6, False)
        self.assertTrue(all(row != 3 for row, _ in screen.accents))

    def test_waiting_and_compact_accents_preserve_labels(self):
        for values, height in (({}, 4), ({}, 1), ({"context": 6}, 1)):
            screen = view._DeckScreen()
            lines = view.render(values, 50, height == 1, 100)
            screen.layout(lines, 50, height, True)
            first = screen.animate(0, False)
            self.assertEqual(screen.animate(0, False), "")
            self.assertNotEqual(first, screen.animate(1, False))
            self.assertEqual(screen.lines, tuple(lines))
            self.assertTrue(all(row == 1 for row, _ in screen.accents))

    def test_runtime_keeps_polling_and_keyboard_separate_from_motion(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                tick = 0.0
                writes = []
                keys = [(0.0625, b"\x1b[20~"), (1.0625, b"")]

                def wait(fds, _, __, delay):
                    nonlocal tick
                    if keys[0][0] <= tick + delay:
                        tick = keys[0][0]
                        return fds, [], []
                    tick += delay
                    return [], [], []

                stdout = Mock(spec=io.TextIOBase)
                stdout.write.side_effect = lambda value: writes.append((tick, value))
                reader, session = Mock(), Mock()
                clock = SimpleNamespace(monotonic=lambda: tick, time=lambda: 100)
                terminal = SimpleNamespace(
                    environ={} if enabled else {"CODEX_DECK_MOTION": "0"}, path=os.path,
                    get_terminal_size=lambda _: os.terminal_size((80, 4)),
                    read=Mock(side_effect=lambda *_: keys.pop(0)[1]),
                )
                session.snapshot.return_value = {"state": "Ready", "weekly": 41}
                with patch.multiple(view, os=terminal, sys=SimpleNamespace(stdin=Mock(), stdout=stdout),
                                    time=clock, select=SimpleNamespace(select=wait),
                                    termios=Mock(), tty=Mock(), Reader=Mock(return_value=reader),
                                    Session=Mock(return_value=session)):
                    view.run(Mock())
                self.assertEqual(session.snapshot.call_count, 3)
                self.assertEqual(terminal.read.call_count, 2)
                reader.close.assert_called_once()
                self.assertEqual(writes[1][0], 0)
                self.assertTrue(all("\x1b[2J" not in value for _, value in writes))
                updates = writes[1:-1]
                if enabled:
                    self.assertGreaterEqual(len(updates), 7)
                    self.assertTrue(all(b[0] - a[0] >= 0.125 for a, b in zip(updates, updates[1:])))
                    self.assertTrue(all("\x1b[2K" not in value for _, value in updates[1:]))
                else:
                    self.assertEqual(len(updates), 1)
