"""End-to-end test against a running compose stack (api on 127.0.0.1:<port>). Standard library only.

    python3 -I tests/e2e.py <hostile dir with manifest.json> <port>      (token in MEDIAWASH_TOKEN)

For every file: POST, wait for the verdict, compare with the manifest. For clean ones: download, check the magic
bytes, size, sha256 and that no planted marker survived. After every job: the original is gone from disk; after a
full download the job directory is gone and the id answers 404. Also: a cut download keeps the job.
Inspects the jobs volume through `docker compose exec api` (read-only checks). Prints one line per check.
"""
import http.client
import json
import os
import socket
import struct
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
COMPOSE = ["docker", "compose", "-f", os.path.join(HERE, "..", "docker", "compose.yaml")]
MARKERS = [b"SECRET-METADATA", b"<script", b"<?php", b"ICC-SHOULD-NOT", b"Exif", b"EvilCam", b"PK\x03\x04"]
fails = 0


def check(ok, what):
    global fails
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        fails += 1


def req(port, token, method, path, body=None, ctype="application/octet-stream"):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    h = {"Authorization": "Bearer " + token}
    if body is not None:
        h["Content-Type"] = ctype
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, data


def on_disk(job_id, name):
    path = "/jobs/%s/%s" % (job_id, name) if name else "/jobs/%s" % job_id
    r = subprocess.run(COMPOSE + ["exec", "-T", "api", "python3", "-I", "-c",
                                  "import os,sys; print(os.path.exists(sys.argv[1]))", path],
                       capture_output=True, text=True, timeout=60)
    return r.stdout.strip() == "True"


def wait(port, token, job_id, seconds=90):
    end = time.time() + seconds
    while time.time() < end:
        code, data = req(port, token, "GET", "/v1/jobs/" + job_id)
        st = json.loads(data)
        if st.get("status") != "queued":
            return st
        time.sleep(0.3)
    return {"status": "timeout"}


def main(hostile_dir, port):
    token = os.environ["MEDIAWASH_TOKEN"]
    with open(os.path.join(hostile_dir, "manifest.json")) as f:
        manifest = json.load(f)
    cut_done = False
    delivered = []
    for name, exp in sorted(manifest.items()):
        with open(os.path.join(hostile_dir, name), "rb") as f:
            body = f.read()
        code, data = req(port, token, "POST", "/v1/wash?type=image", body)
        if code != 202:
            check(False, "%s: POST gave %d" % (name, code))
            continue
        job_id = json.loads(data)["id"]
        st = wait(port, token, job_id)
        check(st["status"] == exp["expect"] and st.get("reason") == exp.get("reason"),
              "%s: %s %s (expected %s %s)" % (name, st["status"], st.get("reason", ""), exp["expect"], exp.get("reason", "")))
        check(not on_disk(job_id, "original"), "%s: original deleted after the job" % name)
        if st["status"] != "clean":
            continue
        check(st["type"] == exp["type"] and [st["width"], st["height"]] == exp["size"],
              "%s: %s %dx%d" % (name, st["type"], st["width"], st["height"]))
        if not cut_done:   # cut the first clean download mid-way: the job must survive and the retry must work
            s = socket.create_connection(("127.0.0.1", port), timeout=10)
            s.sendall(("GET /v1/jobs/%s/file HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer %s\r\n\r\n" % (job_id, token)).encode())
            s.recv(64)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            s.close()
            time.sleep(0.5)
            check(on_disk(job_id, ""), "%s: cut download keeps the job" % name)
            cut_done = True
        code, clean = req(port, token, "GET", "/v1/jobs/%s/file" % job_id)
        magic_ok = clean[:3] == b"\xff\xd8\xff" if exp["type"] == "image/jpeg" else clean[:8] == b"\x89PNG\r\n\x1a\n"
        import hashlib
        check(code == 200 and magic_ok and len(clean) == st["size"] and hashlib.sha256(clean).hexdigest() == st["sha256"],
              "%s: download (%d bytes, sha256 matches)" % (name, len(clean)))
        found = [m.decode(errors="replace") for m in MARKERS if m in clean]
        check(not found, "%s: no planted marker survived %s" % (name, found or ""))
        time.sleep(0.2)
        check(on_disk(job_id, "delivered"), "%s: marked delivered after the full download" % name)
        delivered.append((name, job_id))
    # delivered jobs disappear after the grace (MEDIAWASH_DELIVERED_GRACE_SECONDS, short in this test)
    time.sleep(int(os.environ.get("GRACE_WAIT", "20")))
    for name, job_id in delivered:
        check(not on_disk(job_id, ""), "%s: job directory gone after the grace" % name)
        check(req(port, token, "GET", "/v1/jobs/" + job_id)[0] == 404, "%s: id answers 404 afterwards" % name)
    # API guards
    check(req(port, "x" * 40, "GET", "/v1/jobs/" + "0" * 32)[0] == 401, "wrong token -> 401")
    check(req(port, token, "POST", "/v1/wash?type=pdf", b"%PDF")[0] == 400, "type=pdf -> 400 (images only in v1)")
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.putrequest("POST", "/v1/wash?type=image")
    c.putheader("Authorization", "Bearer " + token)
    c.putheader("Content-Type", "application/octet-stream")
    c.putheader("Content-Length", str(20 * 1024 * 1024 + 1))
    c.endheaders()
    check(c.getresponse().status == 413, "over 20 MB -> 413 before reading")
    c.close()
    print("\n%d checks failed" % fails)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], int(sys.argv[2])))
