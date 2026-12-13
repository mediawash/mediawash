"""HTTP API. Receives uploads, queues them and hands back the clean copy. It never opens or parses an upload.

    POST /v1/wash?type=image       raw body (application/octet-stream) -> 202 {"id", "status": "queued"}
    GET  /v1/jobs/<id>             -> queued | clean (type, width, height, sha256, size)
                                      | rejected (reason, plus lang and message in the Accept-Language asked for)
    GET  /v1/jobs/<id>/file        -> 200 the clean copy; the job is deleted once every byte was sent

Standard-library http.server: fine for a local alpha, not for exposure to the internet (see README).
"""
import hmac
import json
import os
import re
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from . import jobs, limits, texts

_JOB_RX = re.compile(r"\A/v1/jobs/([0-9a-f]{32})(/file)?\Z")
_TOKEN_RX = re.compile(r"\A[\x21-\x7e]{32,512}\Z")
_LEN_RX = re.compile(r"\A[0-9]{1,12}\Z")
_SLOTS = threading.BoundedSemaphore(16)


def load_token() -> bytes:
    token = os.environ.get("MEDIAWASH_TOKEN", "")
    if not _TOKEN_RX.match(token):
        raise SystemExit("MEDIAWASH_TOKEN must be set: 32 to 512 printable characters, no spaces")
    return token.encode()


class Handler(BaseHTTPRequestHandler):
    server_version = "mediawash"
    sys_version = ""
    timeout = 30
    error_content_type = "application/json"
    error_message_format = '{"error": "http_%(code)d"}'
    token = b""
    root = limits.JOBS_DIR

    # ---- helpers -------------------------------------------------------------------------
    def log_message(self, fmt, *args):  # method, path without query, status; never headers or bodies
        sys.stderr.write("%s %s\n" % (self.command, urlsplit(self.path).path[:80]))

    def _json(self, code: int, body: dict) -> None:
        data = json.dumps(body, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _fail(self, code: int, reason: str) -> None:
        self.close_connection = True
        self._json(code, {"error": reason})

    def _authorized(self) -> bool:
        got = self.headers.get("Authorization", "")
        expected = b"Bearer " + self.token
        return hmac.compare_digest(got.encode("latin-1", "replace"), expected)

    def _guard(self):
        if not _SLOTS.acquire(blocking=False):
            self._fail(503, "busy")
            return False
        if not self._authorized():
            _SLOTS.release()
            self._fail(401, "unauthorized")
            return False
        return True

    # ---- routes --------------------------------------------------------------------------
    def do_POST(self):
        if not self._guard():
            return
        try:
            self._post()
        finally:
            _SLOTS.release()

    def do_GET(self):
        if not self._guard():
            return
        try:
            self._get()
        finally:
            _SLOTS.release()

    def _post(self):
        url = urlsplit(self.path)
        if url.path != "/v1/wash":
            return self._fail(404, "not_found")
        if url.query != "type=image":
            return self._fail(400, "type_not_supported")
        if self.headers.get("Transfer-Encoding") is not None:
            return self._fail(411, "length_required")
        raw_len = self.headers.get("Content-Length")
        if raw_len is None or not _LEN_RX.match(raw_len):
            return self._fail(411, "length_required")
        length = int(raw_len)
        if length == 0:
            return self._fail(400, "empty_body")
        if length > limits.MAX_BYTES:
            return self._fail(413, "too_large")
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/octet-stream":
            return self._fail(415, "content_type")
        if jobs.count_queued(self.root) >= limits.MAX_QUEUED:
            return self._fail(503, "queue_full")
        try:
            job_id = jobs.create(self.root, self.rfile.read, length)
        except (EOFError, OSError, TimeoutError):
            return self._fail(400, "short_body")
        self._json(202, {"id": job_id, "status": "queued"})

    def _get(self):
        m = _JOB_RX.match(urlsplit(self.path).path)
        if m is None:
            return self._fail(404, "not_found")
        job_id, want_file = m.group(1), m.group(2) is not None
        st = jobs.read_status(self.root, job_id)
        if st is None:
            return self._fail(404, "not_found")
        if not want_file:
            body = {k: v for k, v in st.items() if k != "created"}
            body["id"] = job_id
            if body.get("status") == "rejected" and body.get("reason") in texts.MESSAGES[texts.DEFAULT]:
                body["lang"], body["message"] = texts.reason(body["reason"], self.headers.get("Accept-Language"))
            return self._json(200, body)
        if st["status"] != "clean":
            return self._fail(409, "not_ready" if st["status"] == "queued" else "rejected")
        self._send_clean(job_id, st)

    def _send_clean(self, job_id: str, st: dict):
        try:
            f = jobs.open_in_job(self.root, job_id, "clean")
        except (OSError, ValueError):
            return self._fail(404, "not_found")
        with f:
            if os.fstat(f.fileno()).st_size != st["size"]:
                return self._fail(500, "internal")
            self.send_response(200)
            self.send_header("Content-Type", st["type"])
            self.send_header("Content-Length", str(st["size"]))
            self.send_header("Content-Disposition", 'attachment; filename="clean.%s"' % ("png" if st["type"] == "image/png" else "jpg"))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            sent = 0
            try:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    sent += len(chunk)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                self.close_connection = True
                return  # cut mid-way: keep the job so a retry works
        self.close_connection = True
        if sent == st["size"] and self._client_read_everything():
            jobs.mark_delivered(self.root, job_id)   # the worker's sweep removes it after DELIVERED_GRACE

    def _client_read_everything(self) -> bool:
        """sendall() returning only means the kernel took the bytes. Close our side and wait for the client to close
        its side: a client that read the whole body closes cleanly (FIN, recv returns b""); one that hung up with body
        still unread makes its kernel answer with a reset. Reset, timeout or anything else = not complete: the job stays
        until a retry downloads it or the TTL removes it. Behind a proxy this can't see the app's cut, hence the grace."""
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(10)
            for _ in range(64):
                if not self.connection.recv(4096):
                    return True
            return False
        except OSError:
            return False


def main() -> None:
    Handler.token = load_token()
    root = limits.JOBS_DIR
    if not os.path.isdir(root) or not os.access(root, os.W_OK):
        raise SystemExit("jobs directory missing or not writable")
    host = os.environ.get("MEDIAWASH_BIND", "127.0.0.1")
    port = int(os.environ.get("MEDIAWASH_PORT", "8088"))
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    sys.stderr.write("mediawash api listening on %s:%d\n" % (host, port))
    server.serve_forever()


if __name__ == "__main__":
    main()
