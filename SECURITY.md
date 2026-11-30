# Security policy

mediawash is pre-alpha and not released. This policy applies from the first release; reports about the design are
welcome before then.

## Reporting a vulnerability

- **How:** GitHub private vulnerability reporting (Security → Report a vulnerability). Never a public issue, and
  never attach a file that gets through to a public issue.
- **When:** we aim to acknowledge in 7 days and assess in 30. Small project: best effort, no SLA.
- **Disclosure:** fix first, then a GitHub Security Advisory. We ask for up to 90 days.
- **Rewards:** there is no bug bounty and no cash reward. Credit in the advisory and the changelog, if you want it.
- **Scope:** mediawash code and its container images. Bugs in gVisor, Debian or Pillow go to their projects.
- **Good faith:** test only on a deployment you own.

## How it could still fail

No sandbox is perfect. To reach your server, a file would need a bug in the decoder (Pillow), **and** a way out of
gVisor, **and** a way out of the container, with no network to call home at any step. Anything that opens the
original before mediawash does, like a preview or a thumbnail job in your app, is outside what it protects. Keep
mediawash, gVisor and the host up to date.
