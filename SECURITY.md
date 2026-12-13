# Security policy

mediawash 0.1.0 is an alpha. Use it on `127.0.0.1` or a private network. Reports are welcome from today.

## Reporting a vulnerability

- **How:** GitHub private vulnerability reporting (Security → Report a vulnerability). Never a public issue, and
  never attach a file that gets through to a public issue.
- **When:** we aim to acknowledge in 7 days and assess in 30. Small project: best effort, no SLA.
- **Disclosure:** fix first, then a GitHub Security Advisory. We ask for up to 90 days.
- **Rewards:** there is no bug bounty and no cash reward. Credit in the advisory and the changelog, if you want it.
- **Scope:** mediawash code, its package and its container image. Bugs in gVisor, Debian or Pillow go to their
  projects.
- **Good faith:** test only on a deployment you own.

## Threat model in one paragraph

Uploads are hostile. Only cage A ever opens one, inside a fresh subprocess with hard limits, inside a gVisor
container with no network and a read-only root. What leaves cage A is a raw frame whose size the worker checks
against width x height x channels; the encoder never sees the original bytes. The API never parses uploads and
holds the token; the worker never sees the token or a network.

## Rules that are tested

- Multi-frame images (APNG, MPO, animated WebP) are rejected before decoding.
- Never `seek()`, `draft()` or `thumbnail()` on an upload. Only the EXIF orientation is read.
- The clean copy is saved from `Image.frombytes`, with `icc_profile=None` and an empty comment.
- The original is deleted when the job ends; the job directory when the clean copy is fully downloaded or the
  TTL expires.

## How it could still fail

No sandbox is perfect. To reach your server, a file would need a bug in the decoder (Pillow), **and** a way out of
gVisor, **and** a way out of the container, with no network to call home at any step. Anything that opens the
original before mediawash does, like a preview or a thumbnail job in your app, is outside what it protects. Keep
mediawash, gVisor and the host up to date.
