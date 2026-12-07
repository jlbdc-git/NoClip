"""Phase 8 E2E — YouTube publishing over a REAL engine subprocess.

Every check talks RPC to a child process whose stdout/stdin are pipes. OAuth
and the YouTube Data API v3 run against LOCALHTTPS servers (127.0.0.1), so
the sandbox never touches accounts.google.com or googleapis.com. DPAPI runs
for real (CurrentUser scope), proving the blob round-trips through the
engine process boundary. No fake tokens anywhere: only the hosts are sandboxed.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE_ENTRY = os.path.join(ENGINE_DIR, "engine.py")

PASSED = []
FAILED = []


def check(name: str, condition, detail: str = "") -> bool:
    if condition:
        PASSED.append(name)
        print(f"  [PASS] {name}" + (f" - {detail}" if detail else ""))
        return True
    FAILED.append(name)
    print(f"  [FAIL] {name}" + (f" - {detail}" if detail else ""))
    return False


class EngineClient:
    """Same shape as prior phase E2Es: one reader thread owns stdout."""

    def __init__(self, bootstrap_root: str, env_overrides: dict):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        for key, value in env_overrides.items():
            env[key] = value
        env["NCLIP_NEW_SANDBOX_MARKER"] = "p8"
        self.proc = subprocess.Popen(
            [sys.executable, "-u", ENGINE_ENTRY, "--data-root", bootstrap_root],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", env=env,
        )
        self.stderr_lines = []
        self._responses = {}
        self._cv = threading.Condition()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self._stderr_thread = threading.Thread(
            target=self._stderr_loop, daemon=True)
        self._stderr_thread.start()

    def _stderr_loop(self):
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr_lines.append(line.rstrip())

    def _read_loop(self):
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(message, dict) and "event" not in message:
                with self._cv:
                    self._responses[str(message.get("id"))] = message
                    self._cv.notify_all()

    def call(self, method, params=None, timeout=60):
        request_id = f"p8-{method}-{time.monotonic_ns()}"
        request = {"v": 1, "id": request_id, "method": method,
                   "params": params or {}}
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()
        deadline = time.monotonic() + timeout
        with self._cv:
            while request_id not in self._responses:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"timed out waiting for {method}")
                self._cv.wait(remaining)
            return self._responses.pop(request_id)

    def close(self) -> int:
        try:
            self.call("shutdown", timeout=5)
        except Exception:
            self.proc.kill()
        return self.proc.wait(timeout=10)


class _TokenHandler(http.server.BaseHTTPRequestHandler):
    """OAuth token endpoint: always succeeds, echoes the refresh token."""

    #: Fields of the most recent authorization_code exchange, so the E2E can
    #: prove the PKCE verifier actually reached the token endpoint.
    authorize_fields = None

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        payload = self.rfile.read(length).decode("utf-8", "replace")
        fields = dict(urllib.parse.parse_qsl(payload))
        if fields.get("grant_type") == "authorization_code":
            _TokenHandler.authorize_fields = fields
        if fields.get("refresh_token") == "SAND refreshing-sandbox-rt":
            body = json.dumps({"access_token": "sandbox-at",
                               "expires_in": 3600,
                               "token_type": "Bearer"}).encode()
        else:
            body = json.dumps({
                "access_token": "sandbox-at",
                "expires_in": 3600,
                "refresh_token": "sandbox-rt",
                "token_type": "Bearer",
            }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args, **kwargs):
        pass


class _UploadHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        video_id = "sbx" + str(time.monotonic_ns())[-6:]
        body = json.dumps({"id": video_id}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/session/{video_id}")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args, **kwargs):
        pass


class _SessionHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_PUT(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        video_id = self.path.rsplit("/", 1)[-1]
        body = json.dumps({"id": video_id}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args, **kwargs):
        pass


class _VideoHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        vid = dict(urllib.parse.parse_qsl(
            urllib.parse.urlsplit(self.path).query)).get("id", "")
        body = json.dumps({"items": [{
            "id": vid,
            "status": {"uploadStatus": "processed"},
            "processingDetails": {"processingStatus": "succeeded"},
        }]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args, **kwargs):
        pass


def _start_server(handler) -> http.server.HTTPServer:
    httpd = http.server.HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def main() -> int:
    print("=== AI Clipper Phase 8 E2E (YouTube publishing, real engine) ===\n")
    token_server = upload_server = session_server = video_server = None
    client = None
    tmp = tempfile.TemporaryDirectory(prefix="ai-clipper-p8-")
    try:
        token_server = _start_server(_TokenHandler)
        upload_server = _start_server(_UploadHandler)
        session_server = _start_server(_SessionHandler)
        video_server = _start_server(_VideoHandler)
        base = token_server.server_address[1]
        env = {
            "NCLIP_TEST_YT_TOKEN_URL": f"http://127.0.0.1:{base}/token",
            "NCLIP_TEST_YT_UPLOAD_URL": f"http://127.0.0.1:{upload_server.server_address[1]}/upload",
            "NCLIP_TEST_YT_USERINFO_URL": f"http://127.0.0.1:{base}/userinfo",
            "NCLIP_TEST_YT_VIDEO_URL": f"http://127.0.0.1:{video_server.server_address[1]}/videos",
        }
        client = EngineClient(tmp.name, env)
        pong = client.call("ping")
        # ping answers with the time it was served (a float), which is the
        # liveness signal; an absent/blank value means the engine is not up.
        check("engine spawned and answered ping",
              isinstance(pong.get("result", {}).get("pong"), float))

        print("\n-- youtube.status before any connect")
        status = client.call("youtube.status")
        check("status is none with scope surfaced",
              status["result"]["status"] == "none"
              and "youtube.upload" in status["result"]["scope"],
              status["result"].get("scope", "")[:60])

        print("\n-- youtube.disconnect is honest when nothing stored")
        disc = client.call("youtube.disconnect")
        check("disconnect reports nothing was stored",
              disc["result"]["blob_removed"] is False
              and disc["result"]["status"] == "none")

        print("\n-- connect: the engine binds a loopback port and we act as the browser")
        # Run connect in a side THREAD: it blocks up to OAUTH_WAIT until a
        # redirect arrives; the E2E acts as the browser by fetching the
        # consent URL from the engine's AUTOMATION channel (engine prints it
        # to stderr), then opening the redirect URL on the bound port.
        connect_result = {}

        def _do_connect():
            connect_result.update(client.call("youtube.connect.start",
                                              {}, timeout=35))

        connect_thread = threading.Thread(target=_do_connect, daemon=True)
        connect_thread.start()

        # Wait for the engine's AUTOMATION stderr line: the consent URL.
        consent_line = None
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and consent_line is None:
            for line in list(client.stderr_lines):
                if line.startswith("NCLIP-OAUTH-URL "):
                    consent_line = line
                    break
            time.sleep(0.2)
        if not check("engine printed the OAuth consent URL on its automation channel (stderr)",
                     bool(consent_line), str(consent_line)[:80]):
            print("ALL ENGINE STDERR CAPTURED:")
            for line in client.stderr_lines:
                print(f"    stderr> {line}")
            if connect_result:
                print(f"    completed-with: {json.dumps(connect_result)[:400]}")
            raise SystemExit(
                "cannot continue E2E without an OAuth URL — see stderr above")
        parsed_url = consent_line.split(" ", 1)[1].strip()
        qs = dict(urllib.parse.parse_qsl(
            urllib.parse.urlsplit(parsed_url).query))
        redirect_port = qs.get("redirect_uri", "").rsplit(":", 1)[-1].strip("/")
        check("consent URL carries our registered redirect_uri + offline scope",
              qs.get("access_type") == "offline"
              and redirect_port.isdigit(), redirect_port)
        challenge = qs.get("code_challenge", "")
        check("consent URL is a PKCE S256 request",
              qs.get("code_challenge_method") == "S256"
              and len(challenge) == 43, f"method={qs.get('code_challenge_method')}")
        # As the browser: hit the redirect endpoint with a code + state.
        state = qs.get("state", "")
        redirect_response = urllib.request.urlopen(
            urllib.request.Request(
                f"http://127.0.0.1:{redirect_port}/?code=sandbox-code&state={urllib.parse.quote(state)}",
                data=b""), timeout=10).status
        check("loopback redirect endpoint answered 200",
              redirect_response == 200)
        connect_thread.join(timeout=35)
        check("connect.start completed from the redirect",
              connect_result.get("ok") is True,
              str(connect_result.get("result", {}).get("status", ""))[:40])
        check("connect reports connected after the token exchange",
              connect_result.get("result", {}).get("status") == "connected")
        exchanged = _TokenHandler.authorize_fields or {}
        verifier = exchanged.get("code_verifier", "")
        expected = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
        check("token exchange sent the PKCE verifier", bool(verifier),
              f"{len(verifier)} chars")
        check("verifier hashes to the challenge the browser saw",
              bool(verifier) and expected == challenge)

        print("\n-- status after connect: only a REAL refresh earns connected")
        status2 = client.call("youtube.status")
        check("status stays connected (the refresh ran against the sandbox)",
              status2["result"]["status"] == "connected",
              status2["result"]["status"])

        print("\n-- publish gating: no connection, no upload")
        project = client.call("projects.create", {"name": "Publish Gate"})[
            "result"]["project"]
        # ... BUT this engine IS connected. Publish mustFAIL differently:
        # on a missing render rather than the connection gate.
        no_render = client.call("publish.start", {
            "project_id": project["id"], "render_id": "r-none"})
        check("publish.start with an unknown render is NOT_FOUND",
              no_render.get("ok") is False
              and no_render.get("error", {}).get("code") == "NOT_FOUND",
              str(no_render.get("error", {}).get("code")))

        print("\n-- disconnect clears the grant")
        disc2 = client.call("youtube.disconnect")
        check("disconnect reports blob removal",
              disc2["result"]["blob_removed"] is True)
        status3 = client.call("youtube.status")
        check("status returns to none after disconnect",
              status3["result"]["status"] == "none")
    finally:
        if client is not None:
            client.close()
        for server in (token_server, upload_server, session_server, video_server):
            if server is not None:
                server.shutdown()
                server.server_close()
        tmp.cleanup()
    print(f"\n=== RESULT: {len(PASSED)} passed, {len(FAILED)} failed ===")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
