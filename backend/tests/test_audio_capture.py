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
    def test_discovery_exposes_defaults_only_when_they_resolve_to_available_devices(self):
        devices = [
            {"name": "a.monitor", "description": "Monitor of A"},
            {"name": "a.input", "description": "Microphone A"},
        ]
        replies = [json.dumps(devices).encode(), b"a\n", b"missing\n"]
        with patch.object(audio.subprocess, "check_output", side_effect=replies):
            items, warning = audio.sources()
        self.assertIsNone(warning)
        self.assertEqual({item["id"]: item["target"] for item in items if "target" in item},
                         {audio.AUTO_OUTPUT: "pulse:a.monitor"})
        self.assertIn({"id": "pulse:a.input", "label": "Microphone / input · Microphone A"}, items)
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

    def test_missing_system_default_reports_an_actionable_error_before_recording(self):
        with (patch.object(audio.subprocess, "check_output", side_effect=OSError),
              patch.object(audio.subprocess, "Popen") as record):
            with self.assertRaisesRegex(RuntimeError, "System audio default unavailable. Refresh audio sources."):
                next(audio.frames(audio.AUTO_OUTPUT, Event()))
        record.assert_not_called()
