"""Unit tests that need no image library and no hostile files: frame format, sniffing, queue and API.
Run: python3 -I -m unittest discover -s tests/unit -t .   (from the repo root, with src on the path; see run_unit.py)
"""
import http.client
import json
import os
import shutil
import struct
import tempfile
import threading
import time
import unittest
import zlib

from mediawash import api, jobs, ppm, sniff

TOKEN = "t" * 40


def png(width, height, extra_chunks=(), idat=None):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    out = sniff.PNG_MAGIC + chunk(b"IHDR", ihdr)
    for kind, body in extra_chunks:
        out += chunk(kind, body)
    if idat is None:
        idat = zlib.compress(b"\x00" * (width * 3 + 1) * height)
    return out + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


class TestPPM(unittest.TestCase):
    def test_roundtrip(self):
        for mode, ch in (("RGB", 3), ("RGBA", 4)):
            buf = ppm.header(3, 2, mode) + b"\x01" * (3 * 2 * ch)
            self.assertEqual(ppm.parse(buf, 100, 100)[:3], (3, 2, mode))

    def test_strict(self):
        good = ppm.header(2, 2, "RGB") + b"\x00" * 12
        for bad in (good + b"x", good[:-1], b"P6\n2 2\n65535\n" + b"\x00" * 24, b"P6 2 2 255\n" + b"\x00" * 12,
                    b"P6\n#c\n2 2\n255\n" + b"\x00" * 12, b"P6\n02 2\n255\n" + b"\x00" * 12, b"P3\n2 2\n255\n"):
            with self.assertRaises(ppm.FrameError):
                ppm.parse(bad, 100, 100)

    def test_limits(self):
        buf = ppm.header(20, 20, "RGB") + b"\x00" * 1200
        with self.assertRaises(ppm.FrameError):
            ppm.parse(buf, 399, 100)
        with self.assertRaises(ppm.FrameError):
            ppm.parse(buf, 1000, 19)


class TestSniff(unittest.TestCase):
    def test_magic(self):
        self.assertEqual(sniff.sniff(b"\xff\xd8\xff\xe0rest"), sniff.JPEG)
        self.assertEqual(sniff.sniff(png(1, 1)), sniff.PNG)
        self.assertEqual(sniff.sniff(b"RIFF\x00\x00\x00\x00WEBPVP8 "), sniff.WEBP)
        for other in (b"GIF89a", b"%PDF-1.7", b"<svg", b"II*\x00", b"BM", b"", b"\xff\xd8"):
            with self.assertRaises(sniff.Reject):
                sniff.sniff(other)

    def test_isobmff_brands(self):
        box = lambda brand: b"\x00\x00\x00\x1cftyp" + brand + b"\x00\x00\x00\x00mif1miaf"   # noqa: E731
        self.assertEqual(sniff.sniff(box(b"avif")), sniff.AVIF)
        for b in (b"heic", b"heix", b"heim", b"heis", b"mif1"):
            self.assertEqual(sniff.sniff(box(b)), sniff.HEIF)
        for b in (b"avis", b"msf1", b"hevc", b"hevx", b"hevs"):           # sequences (security review): refused before opening
            with self.assertRaisesRegex(sniff.Reject, "multi_frame"):
                sniff.sniff(box(b))
        for other in (box(b"isom"), box(b"qt  "), box(b"mp42"), b"\x00\x00\x00\x1cftyp", b"\x00\x00\x00\x1cftypavi"):
            with self.assertRaisesRegex(sniff.Reject, "unsupported_format"):
                sniff.sniff(other)                                      # video containers and short headers

    def test_png_precheck(self):
        sniff.png_precheck(png(4, 4), 100, 100)
        with self.assertRaisesRegex(sniff.Reject, "multi_frame"):
            sniff.png_precheck(png(4, 4, [(b"acTL", b"\x00\x00\x00\x02\x00\x00\x00\x00")]), 100, 100)
        with self.assertRaisesRegex(sniff.Reject, "too_large"):
            sniff.png_precheck(png(50000, 50000, idat=b""), 40_000_000, 100_000)
        with self.assertRaisesRegex(sniff.Reject, "decode_failed"):
            sniff.png_precheck(sniff.PNG_MAGIC + b"\x00\x00\x00\x0dIDAT", 100, 100)
        with self.assertRaisesRegex(sniff.Reject, "decode_failed"):
            sniff.png_precheck(png(4, 4)[:20], 100, 100)


class TestJobs(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root)

    def test_create_and_status(self):
        body = b"x" * 70000
        pos = [0]

        def read(n):
            chunk = body[pos[0]:pos[0] + n]
            pos[0] += len(chunk)
            return chunk
        jid = jobs.create(self.root, read, len(body))
        self.assertTrue(jobs.valid_id(jid))
        self.assertEqual(jobs.read_status(self.root, jid)["status"], "queued")
        with open(os.path.join(self.root, jid, "original"), "rb") as f:
            self.assertEqual(f.read(), body)
        self.assertEqual(jobs.queued(self.root), [jid])

    def test_short_body_leaves_nothing(self):
        with self.assertRaises(EOFError):
            jobs.create(self.root, lambda n: b"", 10)
        self.assertEqual([n for n in os.listdir(self.root) if jobs.valid_id(n)], [])
        self.assertEqual(os.listdir(os.path.join(self.root, ".tmp")), [])

    def test_ids(self):
        for bad in ("", "../x", "A" * 32, "0" * 31, "0" * 33, "0" * 32 + "\n", None):
            self.assertFalse(jobs.valid_id(bad))
        with self.assertRaises(ValueError):
            jobs.job_dir(self.root, "../etc")

    def test_status_is_validated(self):
        jid = "a" * 32
        os.mkdir(os.path.join(self.root, jid))
        for st in ({"status": "clean", "created": 1}, {"status": "rejected", "created": 1, "reason": "<script>"},
                   {"status": "queued"}, ["x"], {"status": "clean", "created": 1, "type": "text/html", "width": 1,
                                                  "height": 1, "sha256": "0" * 64, "size": 1}):
            jobs.write_status(self.root, jid, st)
            self.assertIsNone(jobs.read_status(self.root, jid), st)
        jobs.write_status(self.root, jid, {"status": "rejected", "created": 1, "reason": "too_large", "x": 1})
        self.assertEqual(jobs.read_status(self.root, jid), {"status": "rejected", "created": 1, "reason": "too_large"})

    def test_symlinks_are_never_followed(self):
        jid = "f" * 32
        d = os.path.join(self.root, jid)
        os.mkdir(d)
        secret = os.path.join(self.root, "secret")
        with open(secret, "w") as f:
            f.write('{"status": "queued", "created": 1}')
        os.symlink(secret, os.path.join(d, "status.json"))
        self.assertIsNone(jobs.read_status(self.root, jid))
        with self.assertRaises(OSError):
            jobs.open_in_job(self.root, jid, "status.json")
        os.unlink(os.path.join(d, "status.json"))
        os.rmdir(d)
        os.mkdir(os.path.join(self.root, "elsewhere"))
        os.symlink(os.path.join(self.root, "elsewhere"), d)       # the whole job directory as a symlink
        with self.assertRaises(OSError):
            jobs.open_in_job(self.root, jid, "clean")
        with self.assertRaises(ValueError):
            jobs.open_in_job(self.root, jid, "../secret")

    def test_sweep(self):
        old, new, rej = "b" * 32, "c" * 32, "d" * 32
        for jid, st in ((old, {"status": "clean", "created": 100, "type": "image/png", "width": 1, "height": 1,
                                "sha256": "0" * 64, "size": 1}),
                        (new, {"status": "queued", "created": 5000}),
                        (rej, {"status": "rejected", "created": 100, "reason": "decode_failed"})):
            os.mkdir(os.path.join(self.root, jid))
            jobs.write_status(self.root, jid, st)
        self.assertEqual(jobs.sweep(self.root, ttl=3600, forensic_hours=2, now=5000), 1)   # old goes; rejected kept 2 h
        self.assertEqual(sorted(n for n in os.listdir(self.root) if jobs.valid_id(n)), [new, rej])
        self.assertEqual(jobs.sweep(self.root, ttl=3600, forensic_hours=0, now=5000), 1)
        self.assertEqual([n for n in os.listdir(self.root) if jobs.valid_id(n)], [new])


class TestAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp()

        class H(api.Handler):
            token = TOKEN.encode()
            root = cls.root

            def log_message(self, *a):
                pass
        cls.server = api.ThreadingHTTPServer(("127.0.0.1", 0), H)
        cls.server.daemon_threads = True
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.root)

    def req(self, method, path, body=None, headers=None, auth=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Authorization": "Bearer " + TOKEN} if auth else {}
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def post(self, body=b"\xff\xd8\xff\xe0hello", **kw):
        return self.req("POST", "/v1/wash?type=image", body, {"Content-Type": "application/octet-stream"}, **kw)

    def test_auth(self):
        self.assertEqual(self.post(auth=False)[0].status, 401)
        r, _ = self.req("POST", "/v1/wash?type=image", b"x", {"Authorization": "Bearer " + "t" * 39 + "u",
                                                              "Content-Type": "application/octet-stream"}, auth=False)
        self.assertEqual(r.status, 401)
        self.assertEqual(self.req("GET", "/v1/jobs/" + "0" * 32, auth=False)[0].status, 401)

    def test_post_and_status(self):
        r, data = self.post()
        self.assertEqual(r.status, 202)
        body = json.loads(data)
        self.assertEqual(body["status"], "queued")
        self.assertTrue(jobs.valid_id(body["id"]))
        r, data = self.req("GET", "/v1/jobs/" + body["id"])
        self.assertEqual((r.status, json.loads(data)["status"]), (200, "queued"))
        r, data = self.req("GET", "/v1/jobs/%s/file" % body["id"])
        self.assertEqual((r.status, json.loads(data)["error"]), (409, "not_ready"))
        self.assertNotIn("Python", r.getheader("Server", ""))

    def test_rejects_before_reading(self):
        self.assertEqual(self.req("POST", "/v1/wash?type=pdf", b"x", {"Content-Type": "application/octet-stream"})[0].status, 400)
        self.assertEqual(self.req("POST", "/v1/wash?type=image", b"x", {"Content-Type": "multipart/form-data"})[0].status, 415)
        self.assertEqual(self.req("POST", "/v1/wash", b"x", {"Content-Type": "application/octet-stream"})[0].status, 400)
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.putrequest("POST", "/v1/wash?type=image")
        c.putheader("Authorization", "Bearer " + TOKEN)
        c.putheader("Content-Type", "application/octet-stream")
        c.putheader("Content-Length", str(api.limits.MAX_BYTES + 1))
        c.endheaders()
        self.assertEqual(c.getresponse().status, 413)
        c.close()

    def test_paths(self):
        for path in ("/v1/jobs/../../etc/passwd", "/v1/jobs/" + "0" * 32, "/v1/jobs/" + "Z" * 32, "/", "/v1/jobs/%2e%2e"):
            self.assertEqual(self.req("GET", path)[0].status, 404, path)

    def test_download_deletes_only_when_complete(self):
        jid = "e" * 32
        d = os.path.join(self.root, jid)
        os.mkdir(d)
        payload = os.urandom(300_000)
        self._cut_then_retry(jid, d, payload)

    def test_small_download_cut_keeps_job(self):
        """A small file fits whole in the kernel buffers: sending it is not the same as the client reading it."""
        jid = "9" * 32
        d = os.path.join(self.root, jid)
        os.mkdir(d)
        self._cut_then_retry(jid, d, os.urandom(3000))

    def _cut_then_retry(self, jid, d, payload):
        jobs.write_atomic(os.path.join(d, "clean"), payload)
        import hashlib
        jobs.write_status(self.root, jid, {"status": "clean", "created": int(time.time()), "type": "image/png",
                                           "width": 1, "height": 1, "sha256": hashlib.sha256(payload).hexdigest(),
                                           "size": len(payload)})
        # cut the download after a few bytes: the job must stay
        import socket
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        s.sendall(("GET /v1/jobs/%s/file HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer %s\r\n\r\n" % (jid, TOKEN)).encode())
        s.recv(100)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))   # reset, not a clean close
        s.close()
        time.sleep(0.5)
        self.assertTrue(os.path.isdir(d))
        r, data = self.req("GET", "/v1/jobs/%s/file" % jid)
        self.assertEqual((r.status, data), (200, payload))
        self.assertEqual(r.getheader("Content-Type"), "image/png")
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        time.sleep(0.2)
        self.assertIsNotNone(jobs.delivered_at(self.root, jid))         # marked delivered, still there for a quick retry
        self.assertEqual(jobs.sweep(self.root, ttl=3600, forensic_hours=0, grace=60), 0)
        self.assertEqual(jobs.sweep(self.root, ttl=3600, forensic_hours=0, grace=60, now=int(time.time()) + 61), 1)
        self.assertFalse(os.path.exists(d))
        self.assertEqual(self.req("GET", "/v1/jobs/%s/file" % jid)[0].status, 404)


class Texts(unittest.TestCase):
    def test_pick(self):
        from mediawash import texts
        for header, want in ((None, "en"), ("", "en"), ("fr-FR,fr;q=0.9", "en"), ("es-CL,es;q=0.9,en;q=0.8", "es"),
                             ("pt-BR", "pt-BR"), ("pt-PT,pt;q=0.9", "pt-BR"), ("de;q=0.5, es;q=0.7", "es"),
                             ("es;q=0, de", "de"), ("es;q=abc", "en"), ("x" * 600, "en"), ("<script>", "en"),
                             ("de-AT", "de"), ("EN-gb", "en")):
            self.assertEqual(texts.pick(header), want, header)

    def test_every_language_has_every_reason(self):
        from mediawash import texts
        self.assertGreaterEqual(set(texts.MESSAGES), {"en", "es", "de", "pt-BR"})
        for lang, msgs in texts.MESSAGES.items():
            self.assertEqual(set(msgs), set(texts.MESSAGES["en"]), lang)
            self.assertNotRegex("".join(msgs.values()), r"[<>]")             # plain text only

    def test_rejected_job_answers_in_the_asked_language(self):
        lang, msg = __import__("mediawash.texts", fromlist=["reason"]).reason("too_large", "es-CL")
        self.assertEqual(lang, "es")
        self.assertIn("píxeles", msg)


class CageEnv(unittest.TestCase):
    def test_cages_get_the_configured_limits(self):
        from mediawash import limits
        env = limits.cage_env()
        self.assertEqual(env["MEDIAWASH_MAX_PIXELS"], str(limits.MAX_PIXELS))
        self.assertEqual(env["MEDIAWASH_MAX_SOURCE_PIXELS"], str(limits.MAX_SOURCE_PIXELS))
        self.assertTrue(all(k.startswith("MEDIAWASH_MAX_") and v.isdigit() for k, v in env.items()))
        self.assertNotIn("MEDIAWASH_TOKEN", env)                          # only limits, never secrets


class ShrinkFactor(unittest.TestCase):
    def test_factor(self):
        from mediawash.wash_image import shrink_factor
        self.assertEqual(shrink_factor(6000, 4000, 24_000_000), 1)          # fits: kept as is
        self.assertEqual(shrink_factor(8000, 6000, 24_000_000), 2)          # 48 MP -> 4000 x 3000
        self.assertEqual(shrink_factor(12000, 8400, 24_000_000), 3)         # 100 MP -> 4000 x 2800
        self.assertEqual(shrink_factor(4001, 3001, 12_000_000), 2)          # rounding up counts the partial edge
        for w, h, cap in ((8000, 6000, 8_000_000), (19999, 3, 1000), (1, 1, 1)):
            f = shrink_factor(w, h, cap)
            self.assertLessEqual(-(-w // f) * -(-h // f), cap)
            if f > 1:
                self.assertGreater(-(-w // (f - 1)) * -(-h // (f - 1)), cap)   # and it is the smallest such factor


class StageMemory(unittest.TestCase):
    """The cage cap (RLIMIT_AS) must stay below the worker's own memory limit, or the container's OOM killer acts
    first: SIGKILL, and under gVisor possibly the whole worker instead of the one cage (security review, 05-dec-2026)."""

    def test_derived_cap_fits_under_the_worker_limit(self):
        from mediawash import limits
        for mb in (640, 288 + 256, 1024, 4096):
            w = mb * limits.MiB
            cap = limits.stage_memory_for(w, 0)
            self.assertLess(cap + limits.WORKER_RESERVE, w + 1)
            self.assertGreaterEqual(cap, limits.STAGE_MEMORY_MIN)

    def test_operator_value_that_does_not_fit_stops_the_worker(self):
        from mediawash import limits
        w = 640 * limits.MiB
        with self.assertRaises(SystemExit):
            limits.stage_memory_for(w, 1536 * limits.MiB)                 # the old default: above the limit
        with self.assertRaises(SystemExit):
            limits.stage_memory_for(limits.WORKER_RESERVE + limits.MiB, 0)  # no room for a cage at all
        small = limits.stage_memory_for(w, 200 * limits.MiB)
        self.assertEqual(small, 200 * limits.MiB)                         # a smaller value that fits is kept

    def test_unknown_limit_keeps_the_old_behaviour(self):
        from mediawash import limits
        self.assertEqual(limits.stage_memory_for(None, 0), limits.STAGE_MEMORY_NO_LIMIT)

    def test_parse_size(self):
        from mediawash import limits
        self.assertEqual(limits.parse_size("640m"), 640 * limits.MiB)
        self.assertEqual(limits.parse_size("1g"), 1024 * limits.MiB)
        for bad in ("", "640", "640mb", "-1m", "1e3m", " 640m", "640m\n"):
            self.assertIsNone(limits.parse_size(bad), bad)


class CageExit(unittest.TestCase):
    def test_reason_for(self):
        import signal
        from mediawash import jail
        self.assertEqual(jail.reason_for(-signal.SIGKILL), "memory")       # nobody here sent it: the OOM killer
        self.assertEqual(jail.reason_for(-signal.SIGXCPU), "timeout")
        self.assertEqual(jail.reason_for(jail.exit_code("too_large")), "too_large")
        self.assertEqual(jail.reason_for(1), "decode_failed")
        self.assertEqual(jail.reason_for(-signal.SIGSEGV), "decode_failed")


class WashBytes(unittest.TestCase):
    """06-dec-2026: worker.wash_bytes, the entry point another program (a photo washer in production) calls inside its own jail."""

    def setUp(self):
        from mediawash import jail, worker
        self.jail, self.worker, self.calls = jail, worker, []
        self.real_run = jail.run
        frame = ppm.header(2, 1, "RGB") + bytes(6)

        def fake(args, data, *, max_out, timeout, mem):
            self.calls.append((args[1], mem, timeout))
            out = {"decode": frame, "encode": b"\xff\xd8\xffclean", "check": b"ok"}[args[1]]
            return jail.StageResult(True, out)
        jail.run = fake

    def tearDown(self):
        self.jail.run = self.real_run

    def test_three_cages_with_the_given_memory(self):
        out, fmt, w, h = self.worker.wash_bytes(b"x" * 10, seconds=20, stage_memory=200 * 1024 * 1024)
        self.assertEqual((out, fmt, w, h), (b"\xff\xd8\xffclean", "JPEG", 2, 1))
        self.assertEqual([c[0] for c in self.calls], ["decode", "encode", "check"])
        self.assertTrue(all(c[1] == 200 * 1024 * 1024 for c in self.calls))
        self.assertTrue(all(c[2] <= 20 for c in self.calls))

    def test_too_large_never_reaches_a_cage(self):
        from mediawash import limits
        with self.assertRaises(self.worker.Rejected) as e:
            self.worker.wash_bytes(b"x" * (limits.MAX_BYTES + 1))
        self.assertEqual(str(e.exception), "too_large")
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
