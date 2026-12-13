# Changelog

## 0.1.0 · first public release (alpha) · 2026-12-13

Clean copies of uploaded images, rebuilt from their pixels inside gVisor with no network.

- **Formats.** JPEG, PNG, WebP and AVIF in; JPEG (opaque) or PNG (with alpha) out. Animated images (APNG, animated
  WebP, MPO, AVIF and HEIF sequences) are rejected as `multi_frame`, never flattened. HEIC/HEIF is refused as
  `unsupported_format` before any decoder runs (it comes in 0.2).
- **Metadata.** Always removed: the copy is built only from pixels. Only the EXIF orientation is read, and applied
  before the rest is dropped. The ICC profile is dropped without conversion.
- **Isolation.** The worker runs under gVisor (`runsc`) with no network, a read-only root and no capabilities, and
  refuses to start if it sees a network interface. Three cages per job (decode, encode, check), each a fresh process
  with an empty environment and limits on memory, CPU, time, open files, writes, processes and output. Only a strictly
  parsed raw frame moves between cages.
- **Memory profiles, measured.** full (1 GB) and lite (512 MB), picked from the machine's RAM.
- **API.** Local HTTP on `127.0.0.1` with a token: submit, poll, download. Refusals come with a closed list of reasons,
  translated (en, es, de, pt-BR). The original is deleted after every job. A download that looked complete keeps the
  job 60 s more (a proxy can hide a cut download).
- **Embedding without HTTP.** `worker.wash_bytes` + `cage_memory` for programs that run their own jail.
- **Install on Debian 13.** A signed `.deb`: `apt install`, 3 debconf questions (memory profile, port, gVisor's
  repository), starts by itself once `runsc` ≥ 20261012 is present. gVisor's official repository is pinned to `runsc`
  only, with its key shipped in the package. `mediawash status`, `mediawash selftest`, `dpkg-reconfigure`, `apt purge`.
- **Verification.** `SHA256SUMS` signed with the mediawash release key (fingerprint in the README and on the website);
  the key lives in an offline machine with no network.
- **Tested.** Staging on a clean Debian 13 VM: install interactive and unattended, no runsc = stays stopped and never
  runs without gVisor, repository pin, only 127.0.0.1 listens, upgrade keeps the token, purge leaves nothing. End to
  end with 16 generated hostile files: 6 come out clean, 10 are rejected with the right reason.
- **Known limits.** `http.server`: keep the API on 127.0.0.1 or a private network. amd64 and Debian 13 only. No PDF,
  HEIC, video or audio yet.
- License: AGPL-3.0-only from the start, with a commercial license planned (dual licensing). Open source, closed
  contribution: no third-party code, issues and security reports welcome (CONTRIBUTING.md).
