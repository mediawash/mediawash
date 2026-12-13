# mediawash: shared shell functions for the Debian package. POSIX sh, run as root.
# Installed as /usr/lib/mediawash/lib.sh (postinst, the unit's start check and /usr/sbin/mediawash source it) and
# also pasted at the top of DEBIAN/config, which runs before the package is unpacked. build_deb.sh replaces
# @RUNSC_MIN@ with RUNSC_MIN from deps.lock.

MW_RUNSC_MIN=@RUNSC_MIN@
MW_ETC=/etc/mediawash
MW_ENV=/etc/mediawash/mediawash.env
MW_LIB=/usr/lib/mediawash
MW_COMPOSE=/usr/lib/mediawash/compose.yaml
MW_STATE=/var/lib/mediawash
MW_UNIT=mediawash.service
# gVisor's official APT repository (https://gvisor.dev/docs/user_guide/install/), added only when runsc is missing or
# too old and no gVisor source exists yet. The key ships inside this package (its fingerprint was checked against
# deps.lock when the package was built); apt never downloads it. The pin lets that repository provide runsc only.
MW_GV_KEY_SHIPPED=/usr/share/mediawash/gvisor-archive-keyring.gpg
MW_GV_KEY=/etc/apt/keyrings/mediawash-gvisor.gpg
MW_GV_SOURCES=/etc/apt/sources.list.d/mediawash-gvisor.sources
MW_GV_PIN=/etc/apt/preferences.d/mediawash-gvisor-only-runsc
MW_GV_MARK=/var/lib/mediawash/gvisor-source-added
# apt-preferences «release» match for gVisor's repository (GVISOR_APT_RELEASE in deps.lock, read from its Release file)
MW_GV_RELEASE='@GVISOR_APT_RELEASE@'

mw_say() { printf 'mediawash: %s\n' "$*"; }

mw_ram_mib() { awk '/^MemTotal:/{print int($2/1024); exit}' /proc/meminfo; }

# 1 GB profile from 900 MiB of RAM up, lite below (preinst refuses less than 450 MiB)
mw_profile_default() {
  if [ "$(mw_ram_mib)" -ge 900 ]; then echo full; else echo lite; fi
}

# 1024-65535, digits only, no leading zero
mw_port_valid() {
  case "$1" in ''|0*|*[!0-9]*) return 1 ;; esac
  [ "${#1}" -le 5 ] && [ "$1" -ge 1024 ] && [ "$1" -le 65535 ]
}

# Is anything listening on this TCP port (any address, IPv4 or IPv6)? Reads /proc, so it needs no package.
mw_port_free() {
  _hex=$(printf '%04X' "$1"); _files=
  for _f in /proc/net/tcp /proc/net/tcp6; do [ -r "$_f" ] && _files="$_files $_f"; done
  [ -n "$_files" ] || return 1   # can't tell: treat as taken
  # shellcheck disable=SC2086
  ! awk -v p="$_hex" '$4 == "0A" { n = split($2, a, ":"); if (a[n] == p) found = 1 } END { exit !found }' $_files
}

# First free port from $1 on, 100 tries; empty if none
mw_free_port() {
  _p=$1; _i=0
  while [ "$_i" -lt 100 ]; do
    if mw_port_free "$_p"; then echo "$_p"; return 0; fi
    _p=$((_p + 1)); _i=$((_i + 1))
  done
  return 1
}

# The port written in mediawash.env, if any
mw_env_port() {
  [ -r "$MW_ENV" ] || return 0
  sed -n 's/^MEDIAWASH_PORT=\([1-9][0-9]\{3,4\}\)$/\1/p' "$MW_ENV" | head -n 1
}

# Installed runsc version: the dpkg package if there is one, else the binary on PATH; empty if none
mw_runsc_version() {
  _v=$(dpkg-query -W -f '${db:Status-Status} ${Version}\n' runsc 2>/dev/null | awk '$1 == "installed" {print $2}')
  if [ -z "$_v" ] && command -v runsc >/dev/null 2>&1; then
    _v=$(runsc --version 2>/dev/null | sed -n '1s/^runsc version release-\([0-9][0-9.]*\)$/\1/p')
  fi
  printf '%s' "$_v"
}

# runsc present and >= MW_RUNSC_MIN. The Debian/Ubuntu builds (0.0~2023…, 0.0~2024…) never pass.
mw_runsc_ok() {
  _v=$(mw_runsc_version)
  [ -n "$_v" ] && dpkg --compare-versions "$_v" ge "$MW_RUNSC_MIN"
}

# Any APT source for gVisor's repository already configured (by the admin or by us)?
mw_gvisor_source_present() {
  grep -rqsE 'storage\.googleapis\.com/gvisor' /etc/apt/sources.list /etc/apt/sources.list.d/
}

# --- runtime --- (everything above only reads this machine and is pasted into DEBIAN/config; below: postinst & co.)

# Another repository whose Release says «Origin: Google» + «Suite: release» (not gVisor's) would also fall under the pin's
# -1 rule. Looks only at the Release files apt already downloaded (no network). $1 = lists dir (tests).
mw_google_release_collision() {
  for _f in "${1:-/var/lib/apt/lists}"/*Release; do
    [ -f "$_f" ] || continue
    case "${_f##*/}" in storage.googleapis.com_gvisor_releases_dists_*) continue ;; esac
    if grep -qx 'Origin: Google' "$_f" && grep -qx 'Suite: release' "$_f"; then return 0; fi
  done
  return 1
}

mw_add_gvisor_source() {
  [ -s "$MW_GV_KEY_SHIPPED" ] || { mw_say "the shipped gVisor key is missing; not adding the repository"; return 1; }
  if mw_google_release_collision; then
    mw_say "another APT repository says «Origin: Google, Suite: release», so the runsc-only pin could block it."
    mw_say "not adding gVisor's repository; add it by hand: https://gvisor.dev/docs/user_guide/install/ (runsc >= $MW_RUNSC_MIN)"
    return 0
  fi
  install -d -m 0755 /etc/apt/keyrings "$MW_STATE"
  install -m 0644 "$MW_GV_KEY_SHIPPED" "$MW_GV_KEY.tmp" && mv -f "$MW_GV_KEY.tmp" "$MW_GV_KEY"
  printf '%s\n' \
    '# Added by the mediawash package: gVisor (runsc) from its official repository,' \
    '# https://gvisor.dev/docs/user_guide/install/ . Removed by "apt purge mediawash".' \
    'Types: deb' \
    'URIs: https://storage.googleapis.com/gvisor/releases' \
    'Suites: release' \
    'Components: main' \
    'Architectures: amd64' \
    "Signed-By: $MW_GV_KEY" > "$MW_GV_SOURCES.tmp"
  # matched by the fields of gVisor's own Release file (not by the host name, which other repositories share)
  printf '%s\n' \
    '# Added by the mediawash package: gVisor'"'"'s repository may provide runsc and nothing else.' \
    'Package: *' \
    "Pin: release $MW_GV_RELEASE" \
    'Pin-Priority: -1' \
    '' \
    'Package: runsc' \
    "Pin: release $MW_GV_RELEASE" \
    'Pin-Priority: 500' > "$MW_GV_PIN.tmp"
  chmod 0644 "$MW_GV_SOURCES.tmp" "$MW_GV_PIN.tmp"
  mv -f "$MW_GV_PIN.tmp" "$MW_GV_PIN"
  mv -f "$MW_GV_SOURCES.tmp" "$MW_GV_SOURCES"
  : > "$MW_GV_MARK"
  mw_say "added gVisor's official APT repository (key shipped in this package, pinned to runsc only)"
}

# Writes /etc/mediawash/mediawash.env (root, 0600). Keeps an existing token; a new one never leaves this machine
# and is never printed. Never stored in debconf.
mw_write_env() {
  _profile=$1; _port=$2
  ( umask 077
    install -d -m 0700 -o root -g root "$MW_ETC"
    _tok=$(sed -n 's/^MEDIAWASH_TOKEN=\([0-9a-f]\{64\}\)$/\1/p' "$MW_ENV" 2>/dev/null | head -n 1)
    [ -n "$_tok" ] || _tok=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
    case "$_tok" in *[!0-9a-f]*) exit 1 ;; esac
    [ "${#_tok}" = 64 ] || exit 1
    {
      echo "# mediawash settings, written by the package (dpkg-reconfigure mediawash). Profile: $_profile. Keep it 0600."
      echo "MEDIAWASH_TOKEN=$_tok"
      echo "MEDIAWASH_PORT=$_port"
      [ "$_profile" = lite ] && grep -E '^MEDIAWASH_[A-Z_]+=[0-9a-z]+$' "$MW_LIB/lite.env"
      true
    } > "$MW_ENV.tmp"
    chmod 0600 "$MW_ENV.tmp" && mv -f "$MW_ENV.tmp" "$MW_ENV"
  )
}

mw_dc() { docker compose -p mediawash --env-file "$MW_ENV" -f "$MW_COMPOSE" "$@"; }

mw_runtime_registered() { docker info --format '{{json .Runtimes}}' 2>/dev/null | grep -q '"runsc"'; }

# Registers runsc with Docker if it isn't yet. reload (SIGHUP) picks up runtimes without restarting other containers.
mw_ensure_runtime() {
  mw_runtime_registered && return 0
  runsc install >/dev/null 2>&1 || return 1
  systemctl reload docker
  _i=0
  while [ "$_i" -lt 10 ]; do mw_runtime_registered && return 0; sleep 1; _i=$((_i + 1)); done
  return 1
}

# Loads the image shipped in the package and checks it is exactly the one that was built (image ID = config digest)
mw_load_image() {
  _want=$(cat "$MW_LIB/image-id")
  _have=$(docker image inspect -f '{{.Id}}' mediawash:local 2>/dev/null || true)
  [ "$_have" = "$_want" ] && return 0
  docker load -q -i "$MW_LIB/mediawash-image.tar.gz" >/dev/null || return 1
  _have=$(docker image inspect -f '{{.Id}}' mediawash:local 2>/dev/null || true)
  [ "$_have" = "$_want" ] || { mw_say "FAIL the loaded image is not the one in the package"; return 1; }
}

# One small PNG goes through the API and must come back as a clean JPEG
mw_selftest() {
  _port=$(mw_env_port); _t=$(mktemp -d); _rc=1
  (
    set -e
    docker run --rm --network none --runtime runsc mediawash:local python3 -I -B -c \
      "import sys; from PIL import Image; Image.new('RGB', (64, 48), (200, 30, 30)).save(sys.stdout.buffer, 'PNG')" > "$_t/in.png"
    # the token goes to curl in a 0600 header file, never on a command line
    printf 'Authorization: Bearer %s\n' "$(sed -n 's/^MEDIAWASH_TOKEN=//p' "$MW_ENV" | head -n 1)" > "$_t/h"
    _id=$(curl -s -H @"$_t/h" -H 'Content-Type: application/octet-stream' --data-binary @"$_t/in.png" \
      "http://127.0.0.1:$_port/v1/wash?type=image" | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["id"])')
    printf '%s' "$_id" | grep -qxE '[0-9a-f]{32}'
    _st=queued; _i=0
    while [ "$_st" = queued ] && [ "$_i" -lt 60 ]; do
      sleep 1; _i=$((_i + 1))
      _st=$(curl -s -H @"$_t/h" "http://127.0.0.1:$_port/v1/jobs/$_id" | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["status"])' || true)
    done
    [ "$_st" = clean ]
    curl -sf -H @"$_t/h" -o "$_t/out" "http://127.0.0.1:$_port/v1/jobs/$_id/file"
    [ "$(head -c 3 "$_t/out" | od -An -tx1 | tr -d ' \n')" = ffd8ff ]
  ) && _rc=0
  rm -rf "$_t"
  return $_rc
}

# Start (or restart) the service and check it end to end: API answers, worker under runsc, self-test clean
mw_start_and_check() {
  _port=$(mw_env_port)
  systemctl restart "$MW_UNIT" || return 1
  _i=0
  while [ "$_i" -lt 60 ]; do curl -s -o /dev/null "http://127.0.0.1:$_port/" && break; sleep 1; _i=$((_i + 1)); done
  [ "$(docker inspect -f '{{.HostConfig.Runtime}}' mediawash-worker-1 2>/dev/null)" = runsc ] \
    || { mw_say "FAIL the worker is not running under runsc"; return 1; }
  mw_selftest || { mw_say "FAIL self-test (see: journalctl -u mediawash; docker logs mediawash-worker-1)"; return 1; }
}

mw_next_step() {
  if mw_gvisor_source_present; then
    mw_say "one more step, then it starts by itself:  sudo apt update && sudo apt install runsc"
  else
    mw_say "it stays stopped until runsc >= $MW_RUNSC_MIN is installed (dpkg-reconfigure mediawash can add gVisor's repository)"
  fi
}

# Everything after the settings are written. Fails closed: without a good runsc mediawash stays stopped.
mw_bring_up() {
  if [ ! -d /run/systemd/system ]; then mw_say "no systemd here: start mediawash.service once systemd runs"; return 0; fi
  if ! mw_runsc_ok; then
    systemctl stop "$MW_UNIT" >/dev/null 2>&1 || true
    _v=$(mw_runsc_version)
    mw_say "gVisor (runsc) >= $MW_RUNSC_MIN is required; found: ${_v:-none}. mediawash is NOT running."
    mw_next_step
    return 0
  fi
  systemctl is-active --quiet docker || systemctl start docker
  mw_ensure_runtime || { mw_say "FAIL could not register runsc as a Docker runtime"; return 1; }
  mw_load_image || return 1
  if ! mw_start_and_check; then systemctl stop "$MW_UNIT" >/dev/null 2>&1 || true; return 1; fi
  mw_say "running · API http://127.0.0.1:$(mw_env_port) (this machine only) · worker under gVisor $(mw_runsc_version), no network"
  mw_say "your app needs MEDIAWASH_TOKEN from $MW_ENV (root only); don't paste it in chats or logs"
}
