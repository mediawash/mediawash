# mediawash

**0.1.0 (alpha).** Content Disarm & Reconstruction (CDR) for what your users upload:
mediawash decodes each image to raw pixels inside a cage, throws the original away and rebuilds a fresh copy.
Your app only ever opens the rebuilt copy.

## What 0.1.0 does

- **Images only:** JPEG, PNG, WebP and AVIF in; JPEG (opaque) or PNG (with transparency) out. No EXIF, GPS, ICC,
  XMP, comments, text chunks or trailing data survive, because the output is built from pixels alone. Animated
  images (APNG, animated WebP, AVIF sequences, MPO) are rejected, not flattened. HEIC/HEIF comes in 0.2: its
  decoder needs threads the cage does not allow yet, so in 0.1.0 a HEIC is `unsupported_format`.
- **Local:** two containers with `docker compose`, on Debian 13 (the first tested system), on your machine or a
  Linux VM. Planned minimum: 1 GB of RAM, plus a lite mode for 512 MB. Ubuntu comes later, once it is tested.
- **The original is not kept:** it is deleted when the job ends, clean or rejected. The job directory goes away 60 s
  after your app finishes downloading the clean copy (so a retry after a cut download still works, even behind a
  proxy), or after 1 h if nobody downloads it.

## How it works

```
your app ──POST raw bytes──▶ api ──jobs volume──▶ worker (gVisor, no network)
                              │                      ├─ cage A: decode   (the only place the upload is opened)
                              │                      ├─ cage B: encode   (from raw pixels, Image.frombytes)
your app ◀──GET clean copy─── ┘                      └─ cage C: check    (format, size, no metadata blocks)
```

- `api` never parses uploads. Bearer token compared in constant time, `Content-Length` required and capped
  (20 MB), 128-bit random job ids, fixed error codes, listens on `127.0.0.1` only.
- `worker` runs under gVisor (`runtime: runsc`) with `network_mode: none`, a read-only root and no capabilities.
  It refuses to start if it can see a network interface. If gVisor is missing, Docker refuses to start it.
- Each cage is a fresh subprocess with an empty environment and limits on memory, CPU, time, open files,
  file writes, processes and output size. Only a strictly parsed raw frame (PPM/PAM) moves forward.

## Install (Debian 13)

0.1.0 (alpha), see the [CHANGELOG](CHANGELOG.md). Use it on 127.0.0.1 or a private network. amd64 only. Ubuntu comes later, once it is tested.

Download the 3 files of the release (`mediawash_0.1.0_amd64.deb`, `SHA256SUMS`, `SHA256SUMS.asc`) and the release
key (`mediawash-release-key.asc`, in this repository). **Verify before installing:**

```sh
gpg --show-keys --with-fingerprint mediawash-release-key.asc   # must match the fingerprint below and on the website
gpg --import mediawash-release-key.asc
gpg --verify SHA256SUMS.asc SHA256SUMS && sha256sum -c SHA256SUMS   # both must say good / OK
```

Release key fingerprint: **`A6E5 19A1 9258 32A6 CB1C  F20A 0AFD CC07 41AE 5456`** (the same here and on the website;
if they differ, stop). The key never leaves an offline VM with no network: releases are signed only inside the
offline key VM, and this repository holds only the public key.

```sh
sudo apt install ./mediawash_0.1.0_amd64.deb   # asks 3 questions; Enter to all gives a working install
sudo apt update && sudo apt install runsc      # only on a machine without gVisor: mediawash starts by itself
sudo mediawash status                          # running, under gVisor, answering?
sudo mediawash selftest                        # one small PNG through the API, must come back clean
sudo dpkg-reconfigure mediawash                # change the answers later
sudo apt purge mediawash                       # remove it, its token and the gVisor repository it added
                                               # (Docker and runsc stay installed)
```

The 3 questions (debconf): the memory profile, suggested from the RAM (1 GB: full · 512 MB: lite); the API port
(8088, or the next free one); and whether to add gVisor's official APT repository. `DEBIAN_FRONTEND=noninteractive`
takes every suggestion without asking.

- **gVisor (`runsc`) must be 20261012 or newer.** The `runsc` in Debian and Ubuntu is older and misses security
  fixes, so the package offers gVisor's own repository: its key ships inside the package (fingerprint pinned in
  `deps.lock`), and an APT pin (`/etc/apt/preferences.d/mediawash-gvisor-only-runsc`) lets that repository provide
  `runsc` and nothing else. Answer no and mediawash stays stopped until a new enough `runsc` is installed; it never
  falls back to running without gVisor.
- The package never touches the network itself: `apt` does the downloads.
- A random token is written to `/etc/mediawash/mediawash.env` (root, 0600). It is never printed and never stored in
  debconf. Updates keep it.
- The API listens on `127.0.0.1` only.

From a checkout, for development: `sudo bash scripts/install.sh install|status|uninstall` does the same with Docker
from Debian and builds the image locally (every input checked by hash).

## API

| Request | Answer |
| --- | --- |
| `POST /v1/wash?type=image` with the raw file as `application/octet-stream` | `202 {"id", "status": "queued"}` |
| `GET /v1/jobs/<id>` | `queued` · `clean` with type, width, height, sha256, size · `rejected` with a reason |
| `GET /v1/jobs/<id>/file` | `200` the clean copy (`409` while queued or if rejected) |

Every request needs `Authorization: Bearer <MEDIAWASH_TOKEN>`. Rejection reasons are a closed list:
`unsupported_format`, `too_large`, `multi_frame`, `decode_failed`, `timeout`, `memory`, `invalid_output`, `internal`.
Send `Accept-Language` to get `lang` and a `message` you can show to the person who uploaded the file.

```sh
TOKEN=...   # from /etc/mediawash/mediawash.env; keep it out of shell history and logs
id=$(curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/octet-stream' \
       --data-binary @photo.jpg 'http://127.0.0.1:8088/v1/wash?type=image' | jq -r .id)
curl -s -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:8088/v1/jobs/$id"          # poll until not "queued"
curl -s -H "Authorization: Bearer $TOKEN" -o clean "http://127.0.0.1:8088/v1/jobs/$id/file"
```

What your app should do with each answer:

| Answer | Meaning | Do |
| --- | --- | --- |
| `clean` | the rebuilt copy is ready | download it; store and serve **only** that copy |
| `rejected` + `unsupported_format`, `multi_frame`, `too_large` | the file is not something we open | tell the person (use `message`); never store the original |
| `rejected` + `decode_failed`, `invalid_output` | the file is broken or built to attack a decoder | same: reject it, never fall back to another decoder |
| `rejected` + `timeout`, `memory` | it did not fit in the limits | reject it; if real photos hit this, raise the profile (see below) |
| `401` · `400` · `413` · `404` | bad token · bad request · body over the limit · unknown or expired id | fix the call; `404` after the TTL is normal |

## Limits (environment variables)

| Variable | Default |
| --- | --- |
| `MEDIAWASH_MAX_BYTES` | 20 MB |
| `MEDIAWASH_MAX_PIXELS` | 24 MP: largest clean copy; a bigger upload is shrunk to fit |
| `MEDIAWASH_MAX_SOURCE_PIXELS` / `MEDIAWASH_MAX_SIDE` | 50 MP / 20000 px: largest upload opened at all |
| `MEDIAWASH_WORKER_MEMORY` | 640m: the worker container's memory limit |
| `MEDIAWASH_STAGE_MEMORY_MB` | empty = derived: the worker limit minus what the worker holds itself (432 MiB at 640m). A value above that stops the worker |
| `MEDIAWASH_JOB_SECONDS` / `MEDIAWASH_STAGE_SECONDS` | 60 / 30 |
| `MEDIAWASH_TTL_SECONDS` | 3600 |
| `MEDIAWASH_DELIVERED_GRACE_SECONDS` | 60: how long a downloaded job stays for retries |
| `MEDIAWASH_FORENSIC_HOURS` | 0 (off): keep rejected originals this many hours |

### Memory profiles (measured under gVisor, 05-dec-2026)

| Profile | Worker | Clean copy up to | Opens | Rejected as `memory` |
| --- | --- | --- | --- | --- |
| 1 GB (default) | 640m | 24 MP | phone JPEGs up to 50 MP, also 4:4:4 or with EXIF rotation (needs 290 of 432 MiB) | 48 MP PNG with alpha; 50 MP progressive, CMYK or palette images |
| lite (`--env-file docker/lite.env`) | 288m | 8 MP | JPEGs up to 24 MP (needs 164 of 169 MiB) | 24 MP PNG, progressive or palette images |

Anything that does not fit ends as a clean rejection with its reason; the worker keeps going.

Lite is for a **dedicated** 512 MB host with nothing else running on it: the margin is thin. If such a host ever runs
out of memory, the expected failure is the kernel killing some process outside mediawash (it can cut your ssh
session); a photo still cannot get through unwashed.

## Embedding (no HTTP)

A program that already runs its own sealed container can call the three cages directly:

```python
from mediawash import worker
clean, fmt, width, height = worker.wash_bytes(data, seconds=25, stage_memory=worker.cage_memory())
# fmt is "JPEG" or "PNG"; any refusal raises worker.Rejected(reason) with the same closed list as the API
```

Rules that keep this as safe as the worker (each one learned the hard way):

- Run it in a container with **no network and no secrets** (no keys, no tokens in its environment), under gVisor.
- Tell it the container's memory: set `MEDIAWASH_WORKER_MEMORY` (for example `512m`) before importing. Under gVisor the
  cgroup limit may not be visible; without it the cage cap falls back to 1536 MiB and one large photo can take the whole
  container down instead of just its cage. `cage_memory()` raises `SystemExit` when no cage fits: treat that as
  «not available», not as a verdict on the file.
- One call at a time per container (the cap assumes a single cage).
- On a `Rejected` for `too_large`, `multi_frame`, `decode_failed`, `timeout`, `memory`, `invalid_output` or `internal`,
  **reject the file**. Falling back to another decoder adds that decoder's attack surface to ours. Only operational
  problems (mediawash not installed, no memory for a cage, out of time, `unsupported_format`) may go another way.
- The cages need `python3 -I -m mediawash.wash_image` to find the package: install it in site-packages, not next to
  your script.

## Known limits of 0.1.0

- The API uses Python's `http.server`: fine on `127.0.0.1` or a private network, **not** for the internet.
- The cages share the worker's user id (no per-cage uid yet); isolation is gVisor + no network + per-process limits.
- No PDF, HEIC, video or audio yet (HEIC is planned for 0.2). Animated images are rejected, not flattened.
- The AV1 (AVIF) decoder runs on one thread: the cages forbid new threads and processes. Large AVIF files are slower
  than JPEG of the same size.
- amd64 only for now (the pinned Pillow wheel is x86_64).
- Installer questions: with debconf's plain text frontend and no readline library, Enter does not take the
  suggested answer (debconf shows no default there), so type it: `1` or `full`, `y`. Debian's default frontend
  (whiptail) and `DEBIAN_FRONTEND=noninteractive` take the suggestions as expected.
- The installer checks for other repositories that say «Origin: Google, Suite: release» only when it adds gVisor's
  repository. If you add one of those later, the runsc-only pin will hide its packages too: give it its own pin, or
  remove `/etc/apt/preferences.d/mediawash-gvisor-only-runsc` and pin `runsc` yourself.

## Dependencies

Pinned in `deps.lock`: `debian:trixie-slim` by digest, `python3.13` from Debian's signed APT, Pillow 13.0.0 from
one wheel checked by sha256 and installed without pip (`scripts/install_wheel.py`), gVisor from its signed APT repo.
Nothing else.

## Build and test

Builds and tests run only in a disposable VM, never on a developer machine:
`scripts/to_vm.sh <vm> setup`, then `build`, then `test`. Unit tests that need no image library also run locally.

## License

**AGPL-3.0-only** (see `LICENSE` and `NOTICE`). If you modify mediawash and let others use it over a network, the AGPL
asks you to offer them the source of your modified version. Our intent: your app calling mediawash's HTTP API doesn't
make your app part of mediawash (this is not legal advice).

**Dual licensing:** a commercial license, for anyone who doesn't want the AGPL's obligations, will be offered later.

## Roadmap and votes

What comes next (PDF, then video, audio and cloud deployments) is in [ROADMAP.md](ROADMAP.md). Each planned platform
has one issue labelled `platform-request`: add a 👍 to the one you need. That vote is how we order the work.

## Contributing

Open source, closed contribution: issues, votes and security reports are welcome; code from third parties is not
accepted. See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).
