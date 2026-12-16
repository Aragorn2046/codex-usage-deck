import io
import os
import re
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from codex_usage_deck import view

CREST = re.compile(r"\x1b\[38;5;255m(━)\x1b\[0m")
ROW = re.compile(r"\x1b\[(\d+);1H(.*)\x1b\[K")


def plain(lines):
    return [view.ANSI.sub("", line) for line in lines]


class MotionTests(unittest.TestCase):
    def test_sweep_stays_inside_the_static_fill(self):
        values = {"state": "Working", "context": 0, "weekly": 41, "five_hour": 100,
                  "cache_latest": (16_000, 4_000)}
        static = view.render(values, 80, False, 100)
        visible = plain(static)
        self.assertIn("0% used", visible[1])
        self.assertIn("41% used", visible[2])
        self.assertIn("100% used", visible[3])
        self.assertIn("16,000 cached · 4,000 uncached · 80% hit", visible[4])
        self.assertEqual(tuple(map(len, visible[:4])), (80, 80, 80, 80))
        self.assertLessEqual(len(visible[4]), 80)

        frames, swept = set(), set()
        for phase in range(80):
            frame = view.render(values, 80, False, 100, phase=phase)
            frames.add(tuple(frame))
            self.assertEqual(plain(frame), visible)
            self.assertEqual((frame[0], frame[1], frame[4]), (static[0], static[1], static[4]))
            for row in (2, 3):
                highlights = list(CREST.finditer(frame[row]))
                self.assertLessEqual(len(highlights), 1)
                for match in highlights:
                    column = len(view.ANSI.sub("", frame[row][:match.start()]))
                    self.assertEqual(visible[row][column], "━")
                    if row == 2:
                        swept.add(column)
        self.assertGreater(len(frames), 12)
        self.assertEqual(swept, {column for column, glyph in enumerate(visible[2]) if glyph == "━"})

    def test_inactive_phase_and_quota_reset_remove_the_sweep(self):
        values = {"state": "Working", "weekly": 80}
        first = view.render(values, 80, False, 100, phase=5)
        second = view.render(values, 80, False, 100, phase=6)
        self.assertNotEqual(first[2], second[2])
        self.assertEqual(plain(first), plain(second))
        for phase in (5, 6):
            with self.subTest(phase=phase):
                static = view.render(values, 80, False, 100)
                self.assertIsNone(CREST.search(static[2]))
                reset = view.render({**values, "weekly": 0}, 80, False, 100, phase=phase)
                self.assertIsNone(CREST.search(reset[2]))
                self.assertIn("0% used", plain(reset)[2])
                self.assertNotIn("━", reset[2])

    def test_waiting_and_compact_labels_stay_static(self):
        for values, height, label in (({}, 5, "Waiting for Codex"), ({}, 1, "Waiting for Codex"),
                                      ({"state": "Working", "context": 6}, 1, "CTX 6%")):
            with self.subTest(values=values, height=height):
                static = view.render(values, 50, height == 1, 100)
                self.assertEqual(len(static), height)
                self.assertIn(label, plain(static)[0])
                for phase in range(24):
                    self.assertEqual(view.render(values, 50, height == 1, 100, phase=phase), static)
                self.assertTrue(all(len(line) <= 50 for line in plain(static)))

    def test_runtime_keeps_polling_and_input_separate_from_motion(self):
        cases = (("Working", True, 8), ("Ready", True, 2),
                 ("Working", False, 0), ("Ready", False, 0))
        for state, enabled, fps in cases:
            with self.subTest(state=state, enabled=enabled):
                tick = 0.0
                writes, polls, clicks = [], [], []
                keys = [(0.0625, b"\x1b[20~"), (0.25, b"\x1b[<0;80;1M"),
                        (0.3125, b"\x1b[<0;80;1m"), (1.0625, b"")]

                def wait(fds, _, __, delay):
                    nonlocal tick
                    if keys[0][0] <= tick + delay:
                        tick = keys[0][0]
                        return fds, [], []
                    tick += delay
                    return [], [], []

                def snapshot():
                    polls.append(tick)
                    return {"state": state, "weekly": 41}

                stdout = Mock(spec=io.TextIOBase)
                stdout.write.side_effect = lambda value: writes.append((tick, value))
                reader, session = Mock(), Mock()
                clock = SimpleNamespace(monotonic=lambda: tick, time=lambda: 100)
                terminal = SimpleNamespace(
                    environ={} if enabled else {"CODEX_DECK_MOTION": "0"}, path=os.path,
                    get_terminal_size=lambda _: os.terminal_size((80, 5)),
                    read=Mock(side_effect=lambda *_: keys.pop(0)[1]),
                )
                session.snapshot.side_effect = snapshot
                with patch.multiple(view, os=terminal, sys=SimpleNamespace(stdin=Mock(), stdout=stdout),
                                    time=clock, select=SimpleNamespace(select=wait),
                                    termios=Mock(), tty=Mock(), Reader=Mock(return_value=reader),
                                    Session=Mock(return_value=session)):
                    view.run(Mock(), lambda: clicks.append(tick))
                self.assertEqual(polls, [0, 0.5, 1])
                self.assertEqual(terminal.read.call_count, 4)
                self.assertEqual(clicks, [0.3125])
                reader.close.assert_called_once()
                self.assertEqual(sum(value.count("\x1b[2J") for _, value in writes), 1)
                updates = [(when, *match.groups()) for when, value in writes
                           if (match := ROW.fullmatch(value))]
                self.assertEqual([(t, row) for t, row, _ in updates[:5]],
                                 [(0, str(row)) for row in range(1, 6)])
                frames = updates[5:]
                if fps:
                    # Input can shift a redraw within its animation interval.
                    self.assertEqual([int(when * fps) for when, _, _ in frames],
                                     list(range(1, fps + 1)))
                    self.assertEqual(len({line for _, _, line in frames}), fps)
                    for phase, (_, row, line) in enumerate(frames, 1):
                        self.assertEqual(row, "3")
                        self.assertIsNotNone(CREST.search(line))
                        self.assertEqual(plain([line]), plain([updates[2][2]]))
                        self.assertEqual(line, view.render({"state": state, "weekly": 41},
                                                           80, False, 100, phase=phase)[2])
                else:
                    self.assertEqual(frames, [])
                    self.assertTrue(all(CREST.search(line) is None for _, _, line in updates))
