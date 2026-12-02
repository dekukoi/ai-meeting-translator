import subprocess
import sys
import unittest
from threading import Event, Timer
from time import monotonic
from unittest.mock import patch

from backend.app import audio
from backend.app.captions import FRAME_BYTES


PCM_FRAME = b"\x01\x02" * (FRAME_BYTES // 2)
LAUNCH = subprocess.Popen


class RecordingPlaybackTests(unittest.TestCase):
    def test_ffmpeg_supplies_frames_when_available(self):
        def launch(command, **kwargs):
            return LAUNCH([sys.executable, "-B", "-c",
                           f"import os; os.write(1, {PCM_FRAME!r} + b'123')"], **kwargs)

        with patch.object(audio.subprocess, "Popen", side_effect=launch) as start:
            self.assertEqual(list(audio.frames("clip:it", Event())), [PCM_FRAME, b"12"])
        start.assert_called_once()
        command = start.call_args.args[0]
        self.assertEqual(command[0], "ffmpeg")
        self.assertIn("-re", command)

    def test_gstreamer_supplies_frames_and_stops_when_ffmpeg_is_missing(self):
        processes = []

        def launch(command, **kwargs):
            if command[0] == "ffmpeg":
                raise FileNotFoundError(command[0])
            process = LAUNCH([sys.executable, "-B", "-c",
                              f"import os, time; os.write(1, {PCM_FRAME!r}); "
                              "os.close(1); time.sleep(30)"], **kwargs)
            processes.append(process)
            return process

        stop = Event()
        with patch.object(audio.subprocess, "Popen", side_effect=launch) as start:
            playback = audio.frames("clip:vi", stop)
            self.addCleanup(playback.close)
            self.assertEqual(next(playback), PCM_FRAME)
            timer = Timer(0.1, stop.set)
            timer.start()
            try:
                before_stop = monotonic()
                self.assertEqual(list(playback), [])
                self.assertLess(monotonic() - before_stop, 1)
            finally:
                timer.cancel()
                timer.join()
        self.assertIsNotNone(processes[0].returncode)
        commands = [call.args[0] for call in start.call_args_list]
        self.assertEqual([command[0] for command in commands], ["ffmpeg", "gst-launch-1.0"])
        self.assertIn("sync=true", commands[1])
        self.assertIn("audio/x-raw,format=S16LE,rate=16000,channels=1", commands[1])

    def test_missing_both_decoders_reports_installation_error(self):
        with patch.object(audio.subprocess, "Popen", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(RuntimeError, "Install FFmpeg or GStreamer"):
                list(audio.frames("clip:en", Event()))

    def test_decoder_failure_reports_input_error_without_retrying(self):
        for decoder in ("ffmpeg", "gst-launch-1.0"):
            with self.subTest(decoder=decoder):
                def launch(command, **kwargs):
                    if command[0] != decoder:
                        raise FileNotFoundError(command[0])
                    return LAUNCH([sys.executable, "-B", "-c", "raise SystemExit(1)"], **kwargs)

                with patch.object(audio.subprocess, "Popen", side_effect=launch) as start:
                    with self.assertRaisesRegex(RuntimeError, f"Could not decode.*{decoder}"):
                        list(audio.frames("clip:en", Event()))
                self.assertEqual(start.call_count, 1 if decoder == "ffmpeg" else 2)
