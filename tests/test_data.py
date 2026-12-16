import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
import uuid

from codex_usage_deck.data import Reader, title_pin

DATE = datetime(2030, 3, 14, tzinfo=timezone.utc)
MILLIS = int(DATE.timestamp() * 1000)
THREAD = str(uuid.UUID(int=(MILLIS << 80) | (7 << 76) | (2 << 62) | 1))
OTHER = str(uuid.UUID(int=(MILLIS << 80) | (7 << 76) | (2 << 62) | 2))
LEGACY = str(uuid.UUID(int=(4 << 76) | (2 << 62) | 3))


def record(kind, **payload):
    return {"type": kind, "payload": payload}


def event(kind, **payload):
    return record("event_msg", type=kind, **payload)


class ReaderTests(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name).resolve()
        self.reader = Reader(self.root)
        self.addCleanup(self.reader.close)

    def rollout(self, thread=THREAD, day="14"):
        folder = self.root / "sessions" / "2030" / "03" / day
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"rollout-2030-03-{day}T12-00-00-{thread}.jsonl"

    def write(self, file, *records):
        with file.open("a", encoding="utf-8") as target:
            for entry in records:
                target.write(json.dumps(entry) + "\n")

    def test_title_requires_exact_id_or_native_prefix(self):
        self.assertEqual(title_pin(THREAD.upper()), THREAD)
        self.assertEqual(title_pin(THREAD[:29] + "..."), THREAD[:29])
        for title in (" " + THREAD, THREAD + " suffix", THREAD[:28] + "...", THREAD[:29] + "…"):
            with self.subTest(title=title):
                self.assertEqual(title_pin(title), "")

    def test_partial_tail_metrics_and_progress(self):
        file = self.rollout()
        self.write(file, record("session_meta", id=THREAD),
                   record("turn_context", model="fixture-model", effort="high"),
                   event("task_started", started_at=1899720000, model_context_window=80000),
                   event("plan_update", plan=[{"status": "completed"}, {"status": "pending"}]))
        with file.open("a") as stream:
            stream.write('{"type":"event_msg","payload":{"type":"token_count"')
        before = self.reader.snapshot(THREAD)
        self.assertEqual(before["state"], "Working")
        self.assertEqual(before["plan"], (1, 2))
        self.assertNotIn("used", before)
        tail = {
            "info": {"last_token_usage": {"total_tokens": 13000}, "total_token_usage": {"total_tokens": 15500}},
            "rate_limits": {
                "primary": {"window_minutes": 10080, "used_percent": 45, "resets_at": 1899800000},
                "secondary": {"window_minutes": 300, "used_percent": 7, "resets_at": 1899730000},
            },
        }
        with file.open("a") as stream:
            stream.write("," + json.dumps(tail)[1:] + "}\n")
        self.write(file, event("task_complete", last_agent_message="Fixture message"))
        after = self.reader.snapshot(THREAD)
        self.assertEqual(after["state"], "Done")
        self.assertEqual(after["model"], "fixture-model")
        self.assertEqual(after["effort"], "high")
        self.assertEqual(after["used"], 13000)
        self.assertEqual(after["total"], 15500)
        self.assertEqual((after["weekly"], after["five_hour"]), (45, 7))
        self.assertEqual((after["weekly_reset"], after["five_hour_reset"]), (1899800000, 1899730000))
        self.assertNotIn("Fixture message", repr(after))

    def test_unknown_windows_and_invalid_values_are_ignored(self):
        file = self.rollout()
        self.write(file, record("session_meta", id=THREAD),
                   record("turn_context", model="unsafe\x1b[31m", effort="high\x1b[0m"),
                   event("token_count", info={"model_context_window": True},
                         rate_limits={"primary": {"window_minutes": 77, "used_percent": 84},
                                      "secondary": {"window_minutes": 300, "used_percent": 110}}))
        self.assertEqual(self.reader.snapshot(THREAD), {"state": "Ready"})

    def test_reset_can_arrive_without_usage(self):
        file = self.rollout()
        self.write(file, record("session_meta", id=THREAD),
                   event("token_count", rate_limits={
                       "primary": {"window_minutes": 300, "resets_at": 1899730000},
                   }))
        self.assertEqual(self.reader.snapshot(THREAD), {"state": "Ready", "five_hour_reset": 1899730000})

    def test_cache_uses_latest_request_and_survives_rate_only_updates(self):
        file = self.rollout()
        self.write(file, record("session_meta", id=THREAD),
                   event("token_count", info={
                       "last_token_usage": {"input_tokens": 700, "cached_input_tokens": 400},
                       "total_token_usage": {"input_tokens": 6700, "cached_input_tokens": 6000},
                   }))
        self.assertEqual(self.reader.snapshot(THREAD)["cache_latest"], (400, 300))
        self.write(file, event("token_count", info=None))
        self.assertEqual(self.reader.snapshot(THREAD)["cache_latest"], (400, 300))
        self.write(file, event("token_count", info={
            "last_token_usage": {"input_tokens": 120, "cached_input_tokens": 0},
        }))
        self.assertEqual(self.reader.snapshot(THREAD)["cache_latest"], (0, 120))
        for invalid in (None, True, 121):
            with self.subTest(invalid=invalid):
                self.write(file, event("token_count", info={
                    "last_token_usage": {"input_tokens": 120, "cached_input_tokens": invalid},
                }))
                self.assertNotIn("cache_latest", self.reader.snapshot(THREAD))

    def test_ambiguous_prefix_and_duplicate_full_id_fail_closed(self):
        first = self.rollout()
        self.write(first, record("session_meta", id=THREAD))
        self.assertEqual(self.reader.snapshot(THREAD[:29]), {"state": "Ready"})
        second = self.rollout(OTHER)
        self.write(second, record("session_meta", id=OTHER))
        self.assertEqual(self.reader.snapshot(THREAD[:29]), {})
        self.assertEqual(self.reader.snapshot(THREAD), {"state": "Ready"})
        duplicate = self.rollout(THREAD, day="15")
        self.write(duplicate, record("session_meta", id=THREAD))
        self.assertEqual(self.reader.snapshot(THREAD), {})

    def test_existing_short_pin_does_not_switch_to_a_different_thread(self):
        first = self.rollout()
        self.write(first, record("session_meta", id=THREAD))
        pin = THREAD[:29]
        self.assertEqual(self.reader.snapshot(pin), {"state": "Ready"})
        first.unlink()
        other = self.rollout(OTHER)
        self.write(other, record("session_meta", id=OTHER), event("task_started"))
        self.assertEqual(self.reader.snapshot(pin), {})
        self.assertEqual(self.reader.snapshot(OTHER)["state"], "Working")

    def test_wrong_session_and_file_replacement_invalidate_metrics(self):
        file = self.rollout()
        self.write(file, record("session_meta", id=THREAD), event("task_started"))
        self.assertEqual(self.reader.snapshot(THREAD)["state"], "Working")
        replacement = file.with_suffix(".temporary")
        self.write(replacement, record("session_meta", id=OTHER))
        replacement.replace(file)
        self.assertEqual(self.reader.snapshot(THREAD), {})

    def test_unsafe_file_types_are_never_opened(self):
        file = self.rollout()
        target = self.root / "sample"
        self.write(target, record("session_meta", id=THREAD))
        file.symlink_to(target)
        self.assertEqual(self.reader.snapshot(THREAD), {})
        file.unlink()
        file.hardlink_to(target)
        self.assertEqual(self.reader.snapshot(THREAD), {})

    def test_legacy_id_does_not_choose_first_match(self):
        self.write(self.rollout(LEGACY), record("session_meta", id=LEGACY))
        self.assertEqual(self.reader.snapshot(LEGACY), {"state": "Ready"})
        self.write(self.rollout(LEGACY, day="15"), record("session_meta", id=LEGACY))
        self.assertEqual(self.reader.snapshot(LEGACY), {})
