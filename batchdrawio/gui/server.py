"""Local ThreadingHTTPServer with loopback binding, one-time token auth, and offline CSP."""

from __future__ import annotations

import atexit
import hmac
import json
import secrets
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

from batchdrawio.gui.api import handle_api
from batchdrawio.gui.state import GuiState

_MEIPASS = getattr(sys, "_MEIPASS", None)
MAX_REQUEST_BYTES = 150 * 1024 * 1024  # ~100MB file after base64 upload encoding
STATIC_DIR = (
    (Path(_MEIPASS) / "batchdrawio" / "gui" / "static")
    if _MEIPASS
    else (Path(__file__).resolve().parent / "static")
)

_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
    ".json": "application/json; charset=utf-8",
}

_CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self';"
)


class BatchDrawIOHttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        state: GuiState,
        token: str,
    ) -> None:
        self.gui_state = state
        self.auth_token = token
        super().__init__(server_address, _RequestHandler)


class _RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        # Suppress noisy stdout HTTP access logs during GUI/test execution
        return

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        payload: bytes,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        if content_type.startswith("text/html"):
            self.send_header("Content-Security-Policy", _CSP_HEADER)
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(payload)

    def _is_authorized(self, query: dict[str, list[str]]) -> bool:
        expected = self.server.auth_token  # type: ignore[attr-defined]
        hdr = self.headers.get("X-BatchDrawIO-Token", "")
        if hdr and hmac.compare_digest(hdr, expected):
            return True
        q_tok = query.get("token", [""])[0]
        if q_tok and hmac.compare_digest(q_tok, expected):
            return True
        return False

    def _handle_request(self, method: str) -> None:
        parsed = urlparse(self.path)
        req_path = parsed.path
        query = parse_qs(parsed.query)

        if req_path.startswith("/api/"):
            if not self._is_authorized(query):
                err = b'{"error": "Unauthorized: invalid or missing X-BatchDrawIO-Token"}'
                self._send_bytes(403, "application/json; charset=utf-8", err)
                return

            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
            except ValueError:
                length = -1
            if length < 0 or length > MAX_REQUEST_BYTES:
                mb = MAX_REQUEST_BYTES // (1024 * 1024)
                err = json.dumps({"error": f"リクエストが大きすぎます（上限 {mb}MB）"}, ensure_ascii=False).encode("utf-8")
                self.close_connection = True  # the unread body must not be parsed as a next request
                self._send_bytes(413, "application/json; charset=utf-8", err)
                return
            self.server.gui_state.heartbeat()  # type: ignore[attr-defined]
            body_bytes = self.rfile.read(length) if length > 0 else b""
            status, ctype, data, extra = handle_api(
                method=method,
                path=req_path,
                query=query,
                body_bytes=body_bytes,
                state=self.server.gui_state,  # type: ignore[attr-defined]
            )
            self._send_bytes(status, ctype, data, extra)
            return

        if method != "GET":
            self._send_bytes(405, "text/plain; charset=utf-8", b"Method Not Allowed")
            return

        rel = "index.html" if req_path in {"", "/"} else req_path.lstrip("/")
        candidate = (STATIC_DIR / rel).resolve()
        if not candidate.is_relative_to(STATIC_DIR.resolve()) or not candidate.is_file():
            self._send_bytes(404, "text/plain; charset=utf-8", b"Not Found")
            return

        ctype = _MIME_TYPES.get(candidate.suffix.lower(), "application/octet-stream")
        self._send_bytes(200, ctype, candidate.read_bytes())

    def do_GET(self) -> None:  # noqa: N802
        self._handle_request("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle_request("POST")


def create_gui_server(
    port: int = 8765,
    token: Optional[str] = None,
    repo_root: Optional[Path] = None,
    output_root: Optional[Path] = None,
) -> BatchDrawIOHttpServer:
    """Create a loopback-only BatchDrawIO HTTP server (falls back to free port if busy)."""
    state = GuiState(repo_root=repo_root, output_root=output_root)
    auth_token = token or secrets.token_urlsafe(32)
    try:
        return BatchDrawIOHttpServer(("127.0.0.1", port), state=state, token=auth_token)
    except OSError:
        return BatchDrawIOHttpServer(("127.0.0.1", 0), state=state, token=auth_token)


def run_gui_server(port: int = 8765, open_browser: bool = True) -> int:
    """Start the local Web UI server and open the browser with one-time auth token."""
    server = create_gui_server(port=port)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/#token={server.auth_token}"
    print(f"BatchDrawIO GUI 起動完了: http://127.0.0.1:{actual_port}/")
    print("ブラウザのタブを閉じた場合は、次のURLを開き直してください（このウィンドウを閉じるまで有効）:")
    print(f"  {url}")
    state = server.gui_state  # type: ignore[attr-defined]
    print(f"出力先（未指定時）: {state.default_out_dir}")
    print("終了するには Ctrl+C を押してください。")

    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    atexit.register(state.cleanup)  # also on errors; a closed console window is swept on the next launch
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBatchDrawIO GUI を終了します。")
    finally:
        server.server_close()
        state.cleanup()
    return 0
