import json
import os
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
USER_STATE_PATH = DATA_DIR / "user_state.json"

HOST = "127.0.0.1"
PORT = int(os.environ.get("PORT", "8000"))


def load_user_state() -> dict:
    if not USER_STATE_PATH.exists():
        return {"saved_ids": [], "hidden_ids": [], "notes": {}, "applications": {}}
    try:
        data = json.loads(USER_STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {
                "saved_ids": list(dict.fromkeys(data.get("saved_ids") or [])),
                "hidden_ids": list(dict.fromkeys(data.get("hidden_ids") or [])),
                "notes": data.get("notes") if isinstance(data.get("notes"), dict) else {},
                "applications": data.get("applications") if isinstance(data.get("applications"), dict) else {},
            }
    except Exception:
        pass
    return {"saved_ids": [], "hidden_ids": [], "notes": {}, "applications": {}}


def save_user_state(payload: dict) -> dict:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    clean = {
        "saved_ids": list(dict.fromkeys(payload.get("saved_ids") or [])),
        "hidden_ids": list(dict.fromkeys(payload.get("hidden_ids") or [])),
        "notes": payload.get("notes") if isinstance(payload.get("notes"), dict) else {},
        "applications": payload.get("applications") if isinstance(payload.get("applications"), dict) else {},
    }
    tmp = USER_STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(USER_STATE_PATH)
    return clean


class RadarHandler(SimpleHTTPRequestHandler):
    def _send_json(self, code: int, body: dict) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/state":
            self._send_json(200, load_user_state())
            return
        if parsed.path == "/profile.json":
            self._send_json(403, {"error": "profile.json is private"})
            return
        super().do_GET()

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/state":
            self._send_json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("JSON object expected")
            saved = save_user_state(payload)
            self._send_json(200, {"ok": True, "state": saved})
        except Exception as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})

    def log_message(self, format: str, *args) -> None:
        return


def main() -> None:
    handler = partial(RadarHandler, directory=str(ROOT))
    server = ThreadingHTTPServer((HOST, PORT), handler)
    print(f"Artist Radar local server running at http://{HOST}:{PORT}")
    print("Stop with Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
