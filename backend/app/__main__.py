"""Start the local meeting translator with python3 -m backend.app."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from urllib.parse import urlsplit

from .audio import AUTO_INPUT, AUTO_OUTPUT, sources
from .captions import Options
from .engines import ROOT, model_setup_issue
from .meeting import Meeting

ASSETS = {"/": ("frontend/public/index.html", "text/html; charset=utf-8"),
          "/app.js": ("frontend/public/app.js", "text/javascript; charset=utf-8"),
          "/app.css": ("frontend/public/app.css", "text/css; charset=utf-8"),
          "/docs/model-setup.md": ("docs/model-setup.md", "text/plain; charset=utf-8")}


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, data, mime):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status, data):
        self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json")

    def _local(self):
        host = self.headers.get("Host", "")
        return host in {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}

    def do_GET(self):
        if not self._local():
            return self._json(403, {"error": "Use the local server address"})
        path = urlsplit(self.path).path
        meeting = self.server.meeting
        if path in ASSETS:
            file, mime = ASSETS[path]
            return self._send(200, (ROOT / file).read_bytes(), mime)
        if path == "/api/sources":
            items, warning = sources()
            defaults = {item["id"]: item["target"] for item in items if "target" in item}
            return self._json(200, {"sources": items, "warning": warning, "model_setup_issue": model_setup_issue(),
                                    "default_input": defaults.get(AUTO_INPUT), "default_output": defaults.get(AUTO_OUTPUT)})
        if path == "/api/state":
            return self._json(200, meeting.snapshot())
        if path == "/api/transcript":
            state = meeting.snapshot()
            if state["export"]:
                file = meeting.directory / state["run"] / "transcript.md"
                return self._send(200, file.read_bytes(), "text/markdown; charset=utf-8")
        if path == "/api/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            revision = None
            try:
                while True:
                    state = meeting.snapshot(revision)
                    message = ": heartbeat" if state["revision"] == revision else "data: " + json.dumps(state)
                    self.wfile.write((message + "\n\n").encode())
                    self.wfile.flush()
                    revision = state["revision"]
            except (BrokenPipeError, ConnectionResetError):
                return
        self._json(404, {"error": "Unknown path"})

    def do_POST(self):
        origin = self.headers.get("Origin")
        if not self._local() or (origin and origin != "http://" + self.headers["Host"]):
            return self._json(403, {"error": "Use the local meeting page"})
        if self.headers.get_content_type() != "application/json":
            return self._json(415, {"error": "Expected JSON"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192:
                raise ValueError("Invalid request size")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Expected an object")
            meeting = self.server.meeting
            if self.path == "/api/start":
                source, device, debug = data.get("source"), data.get("device", "cuda"), data.get("debug", False)
                if not isinstance(source, str) or source not in [s["id"] for s in sources()[0]]:
                    raise ValueError("Select an available audio source")
                if device not in ("cuda", "cpu") or not isinstance(debug, bool):
                    raise ValueError("Invalid device or debug setting")
                return self._json(200, meeting.start(source, Options.parse(data), device, debug))
            elif self.path == "/api/config":
                meeting.configure(Options.parse(data), data.get("run"))
            elif self.path == "/api/stop":
                meeting.stop(data.get("run"))
            elif self.path == "/api/caption-observation":
                if data.keys() != {"run", "revision", "page"}:
                    raise ValueError("Expected run, revision and page identifiers")
                try:
                    meeting.observe_caption(data["run"], data["revision"], data["page"])
                except OSError:
                    return self._json(503, {"error": "Could not record the caption observation"})
                return self._json(200, {"accepted": True})
            else:
                return self._json(404, {"error": "Unknown action"})
            self._json(200, meeting.snapshot())
        except (ValueError, TypeError, UnicodeError) as error:
            self._json(400, {"error": str(error)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.meeting = Meeting()
        print(f"Meeting translator: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            state = server.meeting.snapshot()
            if state["state"] in ("loading", "listening", "stopping"):
                server.meeting.stop(state["run"])
                while state["state"] not in ("finished", "error"):
                    state = server.meeting.snapshot(state["revision"])


if __name__ == "__main__":
    main()
