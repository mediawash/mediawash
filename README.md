# mediawash

**Pre-alpha. Nothing is released yet: no package, no image, no install command.** This repository holds the
project's documents and is where you vote on what comes next. The code will be published here at the first release.

mediawash is Content Disarm & Reconstruction (CDR) for what your users upload: it decodes each image to raw pixels
inside a cage with no network, throws the original away and rebuilds a fresh copy. Your app only opens the rebuilt
copy, so whatever was hidden in the file (EXIF and GPS, scripts, trailing data, malformed structures aimed at a
decoder) doesn't reach it.

## Status

- **v1 (in development):** images in (JPEG, PNG, WebP), a clean JPEG or PNG out. Runs locally with
  `docker compose`: an API on `127.0.0.1` and a worker under gVisor with no network.
- **Next:** PDF. **Later:** video, audio, cloud deployments. See [ROADMAP.md](ROADMAP.md).
- It is **not** an antivirus and doesn't replace one. See [SECURITY.md](SECURITY.md) for how it could still fail.

## Vote for your platform

Each planned platform has one issue labelled `platform-request`. Add a 👍 to the one you need instead of opening a
new one; that's how we order the work. If yours is missing, open a **Platform request**.

## License and contributions

**AGPL-3.0-only** ([LICENSE](LICENSE), [NOTICE](NOTICE)). A commercial license, for anyone who doesn't want the AGPL's
obligations, will be offered later.

Open source, **closed contribution**: issues, votes and security reports are welcome; code from third parties is not
accepted. See [CONTRIBUTING.md](CONTRIBUTING.md).
