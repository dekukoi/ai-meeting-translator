import json
import subprocess
import sys
import unittest
from threading import Event
from unittest.mock import patch

from backend.app import audio
from backend.app.captions import FRAME_BYTES


PA_A = b"\x01\x02" * (FRAME_BYTES // 2)
PA_B = b"\x03\x04" * (FRAME_BYTES // 2)
LAUNCH = subprocess.Popen


def recorder(command, **kwargs):
    frame = PA_A if command[-1].startswith("a") else PA_B
    return LAUNCH([sys.executable, "-B", "-c",
                   f"import os, time; os.write(1, {frame!r} * 2); time.sleep(30)"], **kwargs)


class AudioCaptureTests(unittest.TestCase):
    def test_combined_source_requires_both_defaults_and_keeps_pcm_separate(self):
        devices = [{"name": "a.monitor", "description": "Monitor of A"},
                   {"name": "b.input", "description": "Microphone B"}]
        with patch.object(audio.subprocess, "check_output",
                          side_effect=[json.dumps(devices).encode(), b"a\n", b"b.input\n"]):
            items, warning = audio.sources()
        self.assertIsNone(warning)
        self.assertIn(audio.COMBINED, [item["id"] for item in items])

        stop = Event()
        routes = []
        processes = []
        defaults = {audio.AUTO_OUTPUT: "a.monitor", audio.AUTO_INPUT: "b.input"}

        def track_recorder(command, **kwargs):
            process = recorder(command, **kwargs)
            processes.append(process)
            return process

        with (patch.object(audio, "default_device", side_effect=defaults.__getitem__),
              patch.object(audio.subprocess, "Popen", side_effect=track_recorder) as record):
            capture = audio.frames(audio.COMBINED, stop, routes.append)
            try:
                first = next(capture)
                self.assertIsInstance(first, tuple)
                tagged_frames = [first, *(next(capture) for _ in range(3))]
                self.assertCountEqual(tagged_frames, [("desktop", PA_A), ("mic", PA_B)] * 2)
                self.assertEqual(routes, [audio.COMBINED])
                stop.set()
                self.assertEqual(list(capture), [])
            finally:
                capture.close()
        self.assertCountEqual([call.args[0][-1] for call in record.call_args_list], defaults.values())
        self.assertTrue(all(process.poll() is not None for process in processes))

    def test_discovery_exposes_defaults_only_when_they_resolve_to_available_devices(self):
        devices = [
            {"name": "a.monitor", "description": "Monitor of A"},
            {"name": "a.input", "description": "Microphone A"},
        ]
        replies = [json.dumps(devices).encode(), b"a\n", b"missing\n"]
        with patch.object(audio.subprocess, "check_output", side_effect=replies):
            items, warning = audio.sources()
        self.assertIsNone(warning)
        self.assertNotIn(audio.COMBINED, [item["id"] for item in items])
        self.assertEqual({item["id"]: item["target"] for item in items if "target" in item},
                         {audio.AUTO_OUTPUT: "pulse:a.monitor"})
        self.assertIn({"id": "pulse:a.input", "label": "Microphone / input · Microphone A",
                       "kind": "input", "device_name": "Microphone A"}, items)
        self.assertIn({"id": "pulse:a.monitor", "label": "Speaker monitor · Monitor of A",
                       "kind": "output", "device_name": "A"}, items)
        self.assertEqual(items[0]["id"], "demo")

    def test_automatic_capture_switches_pcm_and_reports_the_resolved_route(self):
        for source, lookup, suffix in [(audio.AUTO_OUTPUT, "get-default-sink", ".monitor"),
                                       (audio.AUTO_INPUT, "get-default-source", ".input")]:
            with self.subTest(source=source):
                routes = []
                stop = Event()
                clock = 0
                if suffix == ".monitor":
                    replies = [b"a\n", b"b\n"]
                else:
                    replies = [b"a.input\n", b"b.input\n"]
                with (patch.object(audio.subprocess, "check_output", side_effect=replies) as defaults,
                      patch.object(audio.subprocess, "Popen", side_effect=recorder) as record,
                      patch.object(audio, "monotonic", side_effect=lambda: clock)):
                    capture = audio.frames(source, stop, routes.append)
                    try:
                        self.assertEqual(next(capture), PA_A)
                        self.assertEqual(routes, [f"pulse:a{suffix}"])
                        clock = 2
                        self.assertEqual(next(capture), PA_B)
                        self.assertEqual(routes, [f"pulse:a{suffix}", f"pulse:b{suffix}"])
                        stop.set()
                        self.assertEqual(list(capture), [])
                    finally:
                        capture.close()
                self.assertEqual([call.args[0] for call in defaults.call_args_list], [["pactl", lookup]] * 2)
                self.assertEqual([call.args[0][-1] for call in record.call_args_list],
                                 [f"a{suffix}", f"b{suffix}"])

    def test_explicit_capture_uses_only_the_pinned_device(self):
        stop = Event()
        routes = []
        with (patch.object(audio.subprocess, "check_output", return_value=b"b\n") as defaults,
              patch.object(audio.subprocess, "Popen", side_effect=recorder) as record):
            capture = audio.frames("pulse:a.monitor", stop, routes.append)
            try:
                self.assertEqual([next(capture), next(capture)], [PA_A, PA_A])
                self.assertEqual(routes, ["pulse:a.monitor"])
            finally:
                capture.close()
        defaults.assert_not_called()
        record.assert_called_once()
        self.assertIn("--property=node.dont-reconnect=true", record.call_args.args[0])
        self.assertEqual(record.call_args.args[0][-1], "a.monitor")

    def test_automatic_capture_keeps_pcm_during_a_temporary_default_lookup_failure(self):
        stop = Event()
        routes = []
        clock = 0
        with (patch.object(audio.subprocess, "check_output", side_effect=[b"a\n", OSError, b"b\n"]),
              patch.object(audio.subprocess, "Popen", side_effect=recorder),
              patch.object(audio, "monotonic", side_effect=lambda: clock)):
            capture = audio.frames(audio.AUTO_OUTPUT, stop, routes.append)
            try:
                self.assertEqual(next(capture), PA_A)
                clock = 2
                self.assertEqual(next(capture), PA_A)
                self.assertEqual(routes, ["pulse:a.monitor"])
                clock = 4
                self.assertEqual(next(capture), PA_B)
                self.assertEqual(routes, ["pulse:a.monitor", "pulse:b.monitor"])
            finally:
                capture.close()

    def test_automatic_capture_reports_a_default_that_stays_unavailable(self):
        clock = 0
        with (patch.object(audio.subprocess, "check_output", side_effect=[b"a\n", OSError, OSError]),
              patch.object(audio.subprocess, "Popen", side_effect=recorder),
              patch.object(audio, "monotonic", side_effect=lambda: clock)):
            capture = audio.frames(audio.AUTO_OUTPUT, Event())
            try:
                self.assertEqual(next(capture), PA_A)
                clock = 2
                self.assertEqual(next(capture), PA_A)
                clock = 8
                with self.assertRaisesRegex(RuntimeError, "System audio default unavailable"):
                    next(capture)
            finally:
                capture.close()

    def test_automatic_capture_can_find_a_new_default_after_the_recorder_exits(self):
        def launch(command, **kwargs):
            if command[-1] == "a.monitor":
                return LAUNCH([sys.executable, "-B", "-c", f"import os; os.write(1, {PA_A!r})"], **kwargs)
            return recorder(command, **kwargs)

        routes = []
        with (patch.object(audio.subprocess, "check_output", side_effect=[b"a\n", OSError, b"b\n"]),
              patch.object(audio.subprocess, "Popen", side_effect=launch)):
            capture = audio.frames(audio.AUTO_OUTPUT, Event(), routes.append)
            try:
                self.assertEqual(next(capture), PA_A)
                self.assertEqual(next(capture), PA_B)
                self.assertEqual(routes, ["pulse:a.monitor", "pulse:b.monitor"])
            finally:
                capture.close()

    def test_missing_system_default_reports_an_actionable_error_before_recording(self):
        with (patch.object(audio.subprocess, "check_output", side_effect=OSError),
              patch.object(audio.subprocess, "Popen") as record):
            with self.assertRaisesRegex(RuntimeError, "System audio default unavailable. Refresh audio sources."):
                next(audio.frames(audio.AUTO_OUTPUT, Event()))
        record.assert_not_called()
