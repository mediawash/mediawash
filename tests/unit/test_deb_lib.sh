#!/bin/sh
# Tests for packaging/deb/lib.sh: the pure checks (port numbers, the runsc floor). POSIX sh, no root, no network.
#   sh tests/unit/test_deb_lib.sh
set -e
cd "$(dirname "$0")/../.."
t=$(mktemp -d); trap 'rm -rf "$t"' EXIT
sed 's/@RUNSC_MIN@/20261012/' packaging/deb/lib.sh > "$t/lib.sh"
. "$t/lib.sh"
fails=0; n=0
check() { n=$((n + 1)); if [ "$2" = "$3" ]; then :; else echo "FAIL $1: got [$2], want [$3]"; fails=$((fails + 1)); fi; }
valid() { if mw_port_valid "$1"; then echo yes; else echo no; fi; }
floor() { if dpkg --compare-versions "$1" ge "$MW_RUNSC_MIN"; then echo ok; else echo old; fi; }

check "port 8088" "$(valid 8088)" yes
check "port 1024" "$(valid 1024)" yes
check "port 65535" "$(valid 65535)" yes
check "port 1023" "$(valid 1023)" no
check "port 65536" "$(valid 65536)" no
check "port 99999" "$(valid 99999)" no
check "leading zero" "$(valid 08088)" no
check "letters" "$(valid 80a8)" no
check "empty" "$(valid '')" no
check "shell" "$(valid '8088;id')" no
check "negative" "$(valid -1)" no
check "debian 13 runsc" "$(floor 0.0~20240729.0-4+b7)" old
check "ubuntu 24.04 runsc" "$(floor 0.0~20230807.0-4ubuntu0.24.04.3)" old
check "one day before the floor" "$(floor 20261011.0)" old
check "the floor" "$(floor 20261012.0)" ok
check "newer" "$(floor 20261130.0)" ok
collide() { if mw_google_release_collision "$1"; then echo yes; else echo no; fi; }
mkdir "$t/lists"
printf 'Origin: Google\nSuite: release\nComponents: main\n' > "$t/lists/storage.googleapis.com_gvisor_releases_dists_release_InRelease"
printf 'Origin: Debian\nSuite: stable\n' > "$t/lists/deb.debian.org_debian_dists_trixie_InRelease"
printf 'Origin: Google LLC\nLabel: Google\nSuite: stable\n' > "$t/lists/dl.google.com_linux_chrome_deb_dists_stable_InRelease"
check "gVisor + Debian + Chrome: no collision" "$(collide "$t/lists")" no
printf -- '-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA512\n\nOrigin: Google\nSuite: release\n' > "$t/lists/packages.cloud.google.com_apt_dists_release_InRelease"
check "another Origin Google + Suite release: collision" "$(collide "$t/lists")" yes
rm "$t/lists/packages.cloud.google.com_apt_dists_release_InRelease"
printf 'Origin: Google\nSuite: stable\n' > "$t/lists/example.com_dists_stable_Release"
check "Origin Google, other suite: no collision" "$(collide "$t/lists")" no
check "empty lists dir" "$(collide "$t/nothing")" no
check "baked floor" "$MW_RUNSC_MIN" 20261012
check "floor matches deps.lock" "$(sed -n 's/^RUNSC_MIN=//p' deps.lock)" 20261012
echo "$((n - fails))/$n ok"
[ "$fails" = 0 ]
