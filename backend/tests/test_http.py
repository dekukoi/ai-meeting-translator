from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import patch

from backend.app.__main__ import Handler
from test_meeting import MeetingTestCase


class RequestSocket:
    """Pass raw HTTP bytes through the production handler without binding a port."""

    def __init__(self, request):
        self.input = BytesIO(request)
        self.output = bytearray()

    def makefile(self, mode, buffer_size):
        return self.input

    def sendall(self, data):
        self.output.extend(data)
        if data.startswith(b"data: "):
            raise BrokenPipeError


class QuietHandler(Handler):
    def log_message(self, *args):
        pass


class HttpContractTests(MeetingTestCase):
    def setUp(self):
        super().setUp()
        self.server = SimpleNamespace(server_port=8765, meeting=self.meeting)
        self.sources = [
            {"id": "demo", "label": "Guided demo · scripted captions"},
            {"id": "clip:it", "label": "Italian sample"},
        ]
        sources = patch("backend.app.__main__.sources", return_value=(self.sources, None))
        sources.start()
        self.addCleanup(sources.stop)

    def request(self, path, body=None):
        headers = ["Host: 127.0.0.1:8765"]
        verb = "GET"
        encoded = b""
        if body is not None:
            verb = "POST"
            encoded = json.dumps(body).encode("utf-8")
            headers.extend(["Origin: http://127.0.0.1:8765", "Content-Type: application/json",
                            f"Content-Length: {len(encoded)}"])
        raw = "\r\n".join([f"{verb} {path} HTTP/1.1", *headers, "", ""]).encode("ascii") + encoded
        socket = RequestSocket(raw)
        QuietHandler(socket, ("127.0.0.1", 0), self.server)
        headers, data = bytes(socket.output).split(b"\r\n\r\n", 1)
        status = int(headers.split(b" ", 2)[1])
        return status, headers.lower(), data

    def json_response(self, path, body=None, status=200):
        actual, headers, payload = self.request(path, body)
        self.assertEqual(actual, status, payload)
        self.assertIn(b"content-type: application/json", headers)
        return json.loads(payload)

    def event_state(self):
        status, headers, data = self.request("/api/events")
        self.assertEqual(status, 200)
        self.assertIn(b"content-type: text/event-stream", headers)
        self.assertTrue(data.endswith(b"\n\n"))
        self.assertTrue(data.startswith(b"data: "))
        return json.loads(data[6:])

    def test_page_and_meeting_contract_through_start_reconnect_stop_and_download(self):
        for path, content_type in [("/", b"text/html"), ("/app.js", b"text/javascript"), ("/app.css", b"text/css"),
                                   ("/docs/model-setup.md", b"text/plain")]:
            with self.subTest(path=path):
                status, headers, data = self.request(path)
                self.assertEqual(status, 200)
                self.assertIn(b"content-type: " + content_type, headers)
                self.assertTrue(data)

        with patch("backend.app.engines.check_models", side_effect=ValueError("Missing local asset")):
            self.assertEqual(self.json_response("/api/sources"), {
                "sources": self.sources, "warning": None, "model_setup_issue": "model-files",
                "default_input": None, "default_output": None,
            })
        idle = self.json_response("/api/state")
        self.assertEqual(idle["state"], "idle")
        self.assertEqual(self.event_state(), idle)
        self.assertEqual(self.request("/api/transcript")[0], 404)

        options = {"allowed": ["it", "vi"], "panes": ["it", "vi"], "shared": "it", "lock": None, "mode": "hybrid"}
        self.json_response("/api/start", {"source": "missing", **options}, status=400)
        started = self.json_response("/api/start", {"source": "clip:it", "device": "cpu", **options})
        self.assertEqual(started["source"], "clip:it")
        self.assertGreater(started["revision"], idle["revision"])
        self.capture.send((1000, 10))
        self.until(lambda state: state["draft"])

        run = started["run"]
        self.json_response("/api/config", {"run": "stale", **options}, status=400)
        self.json_response("/api/config", {"run": run, **options, "shared": "vi"}, status=400)
        self.json_response("/api/stop", {"run": "stale"}, status=400)
        self.assertEqual(self.json_response("/api/state")["run"], run)
        locked_options = {**options, "lock": "vi"}
        self.json_response("/api/config", {"run": run, **locked_options})
        self.until(lambda state: state["draft"] and state["draft"]["lang"] == "vi")
        reconnected = self.event_state()
        self.assertEqual(reconnected, self.json_response("/api/state"))
        self.assertEqual(reconnected["options"], locked_options)
        self.assertEqual(reconnected["draft"]["texts"], {"vi": "vi 1000 draft-10"})

        self.json_response("/api/stop", {"run": run})
        self.assertEqual(self.terminal()["state"], "finished")
        finished = self.event_state()
        self.assertEqual(finished["run"], run)
        self.assertIsNone(finished["draft"])
        self.assertEqual(finished["paragraphs"][0]["texts"], {"vi": "vi 1000 final", "it": "it(vi 1000 final)"})
        status, headers, data = self.request("/api/transcript")
        self.assertEqual(status, 200)
        self.assertIn(b"content-type: text/markdown", headers)
        self.assertIn(b"it(vi 1000 final)", data)
        self.assertNotIn(b"draft", data)

    def test_start_response_identifies_its_run_even_if_another_run_has_started(self):
        start = self.meeting.start
        runs = []

        def start_and_replace(*args):
            accepted = start(*args)
            run = self.meeting.snapshot()["run"]
            self.meeting.stop(run)
            self.capture.close()
            self.terminal()
            runs.append(run)
            start(*args)
            return accepted

        options = {"allowed": ["it", "vi"], "panes": ["en"], "lock": None, "mode": "live"}
        with patch.object(self.meeting, "start", side_effect=start_and_replace):
            response = self.json_response("/api/start", {"source": "clip:it", **options})
        self.assertEqual(response["run"], runs[0])
        self.assertEqual(response["options"]["shared"], "en")
        self.assertNotEqual(response["run"], self.event_state()["run"])

    def test_debug_caption_observations_validate_publications_and_survive_stop(self):
        run = self.start(debug=True)["run"]
        page = "c023ae10-7fc2-4fc1-9a74-ad62d89b088b"
        self.capture.send((1000, 10))
        draft = self.until(lambda state: state["draft"] and "en" in state["draft"]["texts"])
        marker, = draft["english_publications"]
        self.assertEqual(marker, {"revision": draft["revision"], "start": 0.0, "end": 1.0,
                                  "final": False, "paragraph": None, "offset": 0,
                                  "length": len(draft["draft"]["texts"]["en"])})

        self.capture.send((1000, 10))
        replacement = self.until(lambda state: state["draft"] and "draft-20" in state["draft"]["texts"].get("en", ""))
        self.assertNotIn(marker, replacement["english_publications"])
        draft_receipt = {"run": run, "revision": marker["revision"], "page": page}
        self.json_response("/api/caption-observation", draft_receipt)
        self.json_response("/api/stop", {"run": run})
        self.terminal()
        finished = self.event_state()
        final, = finished["english_publications"]
        self.assertEqual(final["paragraph"], 0)
        self.assertTrue(final["final"])
        self.assertEqual(final["revision"], next(
            event["revision"] for event in self.events(finished)
            if event["event"] == "translation" and event["target"] == "en" and event["final"]
        ))

        receipt = {"run": run, "revision": final["revision"], "page": page}
        for invalid in ({"run": "stale"}, {"revision": True}, {"revision": finished["revision"]},
                        {"page": "caption text"}, {"text": "caption text"}):
            self.json_response("/api/caption-observation", {**receipt, **invalid}, status=400)
        self.json_response("/api/caption-observation", receipt)
        self.json_response("/api/caption-observation", receipt)
        with patch("pathlib.Path.open", side_effect=OSError("disk unavailable")):
            self.json_response("/api/caption-observation", {**receipt, "page": "2a9bbd75-e038-41fc-a834-da2a15e7cdee"}, status=503)
        self.assertEqual(self.event_state(), finished)
        active_observation, observation = [event for event in self.events(finished) if event["event"] == "browser_observation"]
        self.assertEqual(active_observation["revision"], marker["revision"])
        self.assertEqual(active_observation["page"], page)
        self.assertEqual(set(observation), {"event", "elapsed", "page", "revision"})
        self.assertEqual((observation["revision"], observation["page"]), (final["revision"], page))
        self.assertGreaterEqual(observation["elapsed"], next(
            event["elapsed"] for event in self.events(finished) if event["event"] == "stop"
        ) - 0.0005)

        self.start()
        self.capture.send((1000, 3))
        self.capture.close()
        ordinary = self.terminal()
        self.assertNotIn("english_publications", ordinary)
        self.json_response("/api/caption-observation", {**receipt, "run": ordinary["run"]}, status=400)
        self.assertNotIn("browser_observation", [event["event"] for event in self.events(ordinary)])
