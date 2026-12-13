#!/usr/bin/env bash
# Builds dist/mediawash_<version>_amd64.deb + dist/SHA256SUMS. Runs INSIDE the disposable build VM, after
# scripts/build_image.sh (vm_inside.sh deb-build does both); never on a developer machine.
#   bash scripts/build_deb.sh <version>        e.g. 0.1.0 or 0.1.0~rc1
# What goes in: the image mediawash:local (docker save, its ID recorded and checked again on load), compose.yaml,
# lite.env, the systemd unit, the maintainer scripts and debconf questions (packaging/deb), and gVisor's APT key,
# downloaded here from gvisor.dev and accepted only if it is ONE key with GVISOR_KEY_FPR from deps.lock.
# The package is NOT signed here: SHA256SUMS is signed only inside the offline key VM.
set -euo pipefail
umask 022
cd "$(dirname "$0")/.."
SRC=$PWD
set -a; . ./deps.lock; set +a

VERSION=${1:?version, e.g. 0.1.0}
MAINTAINER=${DEB_MAINTAINER:-maintainer@mediawash.invalid}
die() { echo "FAIL $*" >&2; exit 1; }
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(~[a-z]+[0-9]*)?$ ]] || die "bad version: $VERSION"
[[ "$RUNSC_MIN" =~ ^[0-9]{8}$ ]] || die "RUNSC_MIN missing or bad in deps.lock"
[[ "$GVISOR_KEY_FPR" =~ ^[0-9A-F]{40}$ ]] || die "GVISOR_KEY_FPR missing or bad in deps.lock"
[[ "$MAINTAINER" =~ ^[a-z0-9._+-]+@[a-z0-9.-]+$ ]] || die "bad DEB_MAINTAINER"
# must start with the repository's own Origin or Label: «c=main» or «a=stable» alone would also match Debian/Ubuntu,
# and the -1 rule for «Package: *» would then block the whole distribution (security review)
[[ "${GVISOR_APT_RELEASE:-}" =~ ^[ol]=[A-Za-z0-9._-]+(,[olanc]=[A-Za-z0-9._-]+)*$ ]] \
  || die "GVISOR_APT_RELEASE missing or bad in deps.lock: it must start with o= or l= (read it with: vm_inside.sh gvisor-release)"
[[ ",$GVISOR_APT_RELEASE" =~ ,[ol]=([Dd]ebian|[Uu]buntu)(,|$) ]] && die "GVISOR_APT_RELEASE names a distribution, not gVisor"
docker image inspect mediawash:local >/dev/null 2>&1 || die "no mediawash:local image: run scripts/build_image.sh first"
command -v dpkg-deb >/dev/null && command -v gpg >/dev/null || die "needs dpkg-deb and gpg"

W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
R=$W/root
install -d "$R/DEBIAN" "$R/usr/lib/mediawash" "$R/usr/lib/systemd/system" "$R/usr/sbin" \
  "$R/usr/share/mediawash" "$R/usr/share/doc/mediawash"

# shared shell functions, with the runsc floor baked in
sed -e "s/@RUNSC_MIN@/$RUNSC_MIN/" -e "s/@GVISOR_APT_RELEASE@/$GVISOR_APT_RELEASE/" packaging/deb/lib.sh \
  > "$R/usr/lib/mediawash/lib.sh"
grep -qE '@(RUNSC_MIN|GVISOR_APT_RELEASE)@' "$R/usr/lib/mediawash/lib.sh" && die "lib.sh placeholder left"
install -m 0644 docker/compose.yaml docker/lite.env "$R/usr/lib/mediawash/"
install -m 0755 packaging/deb/check-runsc "$R/usr/lib/mediawash/check-runsc"
install -m 0755 packaging/deb/mediawash "$R/usr/sbin/mediawash"
install -m 0644 packaging/deb/mediawash.service "$R/usr/lib/systemd/system/mediawash.service"

echo "→ image"
docker image inspect -f '{{.Id}}' mediawash:local > "$R/usr/lib/mediawash/image-id"
grep -qxE 'sha256:[0-9a-f]{64}' "$R/usr/lib/mediawash/image-id" || die "unexpected image id"
docker save mediawash:local | gzip -n -9 > "$R/usr/lib/mediawash/mediawash-image.tar.gz"
echo "ok   image $(cut -c8-19 "$R/usr/lib/mediawash/image-id") · $(( $(stat -c %s "$R/usr/lib/mediawash/mediawash-image.tar.gz") / 1048576 )) MiB gzip"

echo "→ gVisor key"
G=$W/gnupg; install -d -m 0700 "$G"
curl -fsSL --proto '=https' -o "$W/gvisor.key" https://gvisor.dev/archive.key
fprs=$(gpg --batch --no-default-keyring --homedir "$G" --show-keys --with-colons "$W/gvisor.key" 2>/dev/null \
  | awk -F: '/^pub:/{p=1;next} p&&/^fpr:/{print $10;p=0}')
[ "$(printf '%s\n' "$fprs" | grep -c .)" = 1 ] || die "the gVisor key file does not hold exactly one primary key"
[ "$fprs" = "$GVISOR_KEY_FPR" ] || die "gVisor key fingerprint does not match deps.lock"
gpg --batch --yes --homedir "$G" --dearmor -o "$R/usr/share/mediawash/gvisor-archive-keyring.gpg" "$W/gvisor.key"
chmod 0644 "$R/usr/share/mediawash/gvisor-archive-keyring.gpg"
echo "ok   gVisor key $GVISOR_KEY_FPR"

echo "→ docs"
install -m 0644 README.md NOTICE SECURITY.md "$R/usr/share/doc/mediawash/"
{
  echo "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/"
  echo "Upstream-Name: mediawash"
  echo ""
  echo "Files: *"
  echo "Copyright: 2026 Eduardo"
  echo "License: AGPL-3.0-only"
  echo " The full text is in /usr/share/doc/mediawash/LICENSE. The container image in"
  echo " /usr/lib/mediawash includes third-party software under its own licenses: see NOTICE."
} > "$R/usr/share/doc/mediawash/copyright"
install -m 0644 LICENSE "$R/usr/share/doc/mediawash/LICENSE"
printf 'mediawash (%s) unstable; urgency=medium\n\n  * See /usr/share/doc/mediawash/README.md.\n\n -- mediawash <%s>  %s\n' \
  "$VERSION" "$MAINTAINER" "$(date -R)" | gzip -n -9 > "$R/usr/share/doc/mediawash/changelog.gz"   # native package

echo "→ control"
# DEBIAN/config runs before the package is unpacked, so it carries its own copy of lib.sh: only the read-only part,
# above the «--- runtime ---» line (the questions never start, stop or change anything)
grep -q '^# --- runtime ---' "$R/usr/lib/mediawash/lib.sh" || die "lib.sh has no runtime marker"
{ echo '#!/bin/sh'; sed '/^# --- runtime ---/,$d' "$R/usr/lib/mediawash/lib.sh"
  sed "s/@GVISOR_KEY_FPR@/$GVISOR_KEY_FPR/" packaging/deb/config.body; } > "$R/DEBIAN/config"
grep -qE 'systemctl|docker ' "$R/DEBIAN/config" && die "DEBIAN/config would call systemctl or docker"
for s in preinst postinst prerm postrm; do install -m 0755 "packaging/deb/$s" "$R/DEBIAN/$s"; done
chmod 0755 "$R/DEBIAN/config"
install -m 0644 packaging/deb/templates packaging/deb/triggers "$R/DEBIAN/"
size=$(du -sk --exclude=DEBIAN "$R" | cut -f1)
sed -e "s/@VERSION@/$VERSION/" -e "s/@RUNSC_MIN@/$RUNSC_MIN/" -e "s/@SIZE@/$size/" -e "s/@MAINTAINER@/$MAINTAINER/" \
  packaging/deb/control.in > "$R/DEBIAN/control"
grep -q '@' <(grep -v '^Maintainer:' "$R/DEBIAN/control") && die "control placeholder left"
(cd "$R" && find . -path ./DEBIAN -prune -o -type f -printf '%P\0' | sort -z | xargs -0 md5sum) > "$R/DEBIAN/md5sums"
for f in "$R"/DEBIAN/config "$R"/DEBIAN/p* "$R/usr/lib/mediawash/lib.sh" "$R/usr/lib/mediawash/check-runsc" "$R/usr/sbin/mediawash"; do
  sh -n "$f" || die "shell syntax: $f"
done

install -d dist
deb=dist/mediawash_${VERSION}_amd64.deb
dpkg-deb --root-owner-group -Zxz --build "$R" "$deb" >/dev/null
(cd dist && sha256sum "mediawash_${VERSION}_amd64.deb" > SHA256SUMS)
echo "ok   $deb · $(( $(stat -c %s "$deb") / 1048576 )) MiB · sha256 $(cut -c1-16 dist/SHA256SUMS)…"
if command -v lintian >/dev/null; then lintian --no-tag-display-limit "$deb" 2>&1 | tail -n 25 || true; fi
echo "     not signed yet: SHA256SUMS is signed only inside the offline key VM"
