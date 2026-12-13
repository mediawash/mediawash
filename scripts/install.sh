#!/usr/bin/env bash
# mediawash installer for Debian 13 (trixie), amd64. Run as root from a checkout of this repo:
#   sudo bash scripts/install.sh install [--lite|--full]   install or update (keeps the existing token)
#   sudo bash scripts/install.sh status                     is it running, under gVisor, and answering?
#   sudo bash scripts/install.sh uninstall [--purge]        stop and remove it (--purge also deletes the token)
#
# What it does, in order (each step stops the install if it fails; nothing is half-enabled):
#   1. checks: root, Debian 13, amd64, RAM (>= 900 MiB full profile, >= 450 MiB lite), 3 GiB free disk
#   2. Docker and Compose from Debian's own signed APT (docker.io, docker-compose)
#   3. gVisor (runsc) from its official signed APT repo: the key is checked against the fingerprint pinned in
#      deps.lock BEFORE it is trusted, and an APT pin lets that repo provide runsc and nothing else
#   4. builds the image from this checkout (scripts/build_image.sh: base image by digest, Pillow wheel by sha256)
#   5. /etc/mediawash/mediawash.env (root, 0600) with a fresh random token; the token is never printed
#   6. /opt/mediawash/compose.yaml + the systemd unit mediawash.service (starts after Docker, on boot)
#   7. self-test: one small PNG goes through the API and must come back clean
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
SRC=$PWD
set -a; . ./deps.lock; set +a
export DEBIAN_FRONTEND=noninteractive

ETC=/etc/mediawash
ENVF=$ETC/mediawash.env
OPT=/opt/mediawash
UNIT=/etc/systemd/system/mediawash.service
GV_KEYRING=/usr/share/keyrings/gvisor-archive-keyring.gpg
GV_LIST=/etc/apt/sources.list.d/gvisor.list
GV_PIN=/etc/apt/preferences.d/gvisor-only-runsc
PORT=8088

say()  { printf '%s\n' "$*"; }
ok()   { printf 'ok   %s\n' "$*"; }
die()  { printf 'FAIL %s\n' "$*" >&2; exit 1; }
step() { printf '\n→ %s\n' "$*"; }

dc() { docker compose -p mediawash --env-file "$ENVF" -f "$OPT/compose.yaml" "$@"; }

checks() {
  local want=$1 mem_mib free_gib
  step "1/7 checks"
  [ "$(id -u)" = 0 ] || die "run as root (sudo)"
  . /etc/os-release
  [ "${ID:-}" = debian ] && [ "${VERSION_ID:-}" = 13 ] || die "this installer is for Debian 13 (found ${PRETTY_NAME:-unknown})"
  [ "$(dpkg --print-architecture)" = amd64 ] || die "amd64 only for now (the pinned Pillow wheel is x86_64)"
  mem_mib=$(awk '/^MemTotal:/{print int($2/1024)}' /proc/meminfo)
  free_gib=$(df -P --block-size=1G /var/lib 2>/dev/null | awk 'NR==2{print $4}')
  [ "${free_gib:-0}" -ge 3 ] || die "need 3 GiB free under /var/lib (found ${free_gib:-?})"
  if [ "$want" = auto ]; then
    if [ "$mem_mib" -ge 900 ]; then PROFILE=full; elif [ "$mem_mib" -ge 450 ]; then PROFILE=lite; else die "need at least 512 MB of RAM (found $mem_mib MiB)"; fi
  else
    PROFILE=$want
    [ "$PROFILE" = full ] && [ "$mem_mib" -lt 900 ] && die "--full needs 1 GB of RAM (found $mem_mib MiB); use --lite"
    [ "$mem_mib" -ge 450 ] || die "need at least 512 MB of RAM (found $mem_mib MiB)"
  fi
  ok "Debian $VERSION_ID amd64 · $mem_mib MiB RAM · $free_gib GiB free · profile $PROFILE"
  [ "$PROFILE" = lite ] && say "     lite: clean copies up to 8 MP, JPEG uploads up to 24 MP; meant for a dedicated 512 MB host"
  return 0
}

docker_pkgs() {
  step "2/7 Docker from Debian"
  apt-get update -q >/dev/null
  apt-get install -y -q --no-install-recommends docker.io docker-cli docker-compose ca-certificates curl gnupg python3 >/dev/null
  systemctl enable --now docker >/dev/null 2>&1
  ok "docker $(docker version --format '{{.Server.Version}}') · compose $(docker compose version --short)"
}

gvisor() {
  local tmp=$TMPD/gvisor fprs n
  step "3/7 gVisor (runsc)"
  [[ "${GVISOR_KEY_FPR:-}" =~ ^[0-9A-F]{40}$ ]] || die "GVISOR_KEY_FPR is missing in deps.lock: refusing to trust an unchecked key"
  mkdir -m 0700 "$tmp"
  curl -fsSL --proto '=https' -o "$tmp/key" https://gvisor.dev/archive.key
  fprs=$(gpg --batch --no-default-keyring --homedir "$tmp" --show-keys --with-colons "$tmp/key" 2>/dev/null | awk -F: '/^pub:/{p=1;next} p&&/^fpr:/{print $10;p=0}')
  n=$(printf '%s\n' "$fprs" | grep -c . || true)
  [ "$n" = 1 ] || die "the gVisor key file holds $n primary keys, expected 1"
  [ "$fprs" = "$GVISOR_KEY_FPR" ] || die "gVisor key fingerprint does not match deps.lock"
  gpg --batch --yes --homedir "$tmp" --dearmor -o "$tmp/keyring" "$tmp/key"
  install -m 0644 "$tmp/keyring" "$GV_KEYRING"
  printf 'deb [arch=amd64 signed-by=%s] https://storage.googleapis.com/gvisor/releases release main\n' "$GV_KEYRING" > "$GV_LIST.tmp"
  chmod 0644 "$GV_LIST.tmp" && mv "$GV_LIST.tmp" "$GV_LIST"
  # that repo may provide runsc and nothing else
  printf 'Package: *\nPin: origin storage.googleapis.com\nPin-Priority: -1\n\nPackage: runsc\nPin: origin storage.googleapis.com\nPin-Priority: 500\n' > "$GV_PIN.tmp"
  chmod 0644 "$GV_PIN.tmp" && mv "$GV_PIN.tmp" "$GV_PIN"
  apt-get update -q >/dev/null
  apt-get install -y -q runsc >/dev/null
  if ! docker info --format '{{json .Runtimes}}' | grep -q '"runsc"'; then
    runsc install >/dev/null
  fi
  systemctl restart docker
  docker info --format '{{json .Runtimes}}' | grep -q '"runsc"' || die "runsc is not registered as a Docker runtime"
  ok "$(runsc --version 2>/dev/null | head -1) · fingerprint checked · repo pinned to runsc only"
}

image() {
  step "4/7 image"
  bash "$SRC/scripts/build_image.sh"
}

config() {
  local token
  step "5/7 configuration"
  install -d -m 0700 -o root -g root "$ETC"
  if [ -f "$ENVF" ] && grep -qE '^MEDIAWASH_TOKEN=[0-9a-f]{64}$' "$ENVF"; then
    token=$(grep -m1 '^MEDIAWASH_TOKEN=' "$ENVF" | cut -d= -f2)
    say "     keeping the existing token"
  else
    token=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
    say "     new token (64 hex characters)"
  fi
  {
    echo "# mediawash settings, written by scripts/install.sh. Profile: $PROFILE. Keep this file 0600."
    echo "MEDIAWASH_TOKEN=$token"
    echo "MEDIAWASH_PORT=$PORT"
    if [ "$PROFILE" = lite ]; then grep -E '^MEDIAWASH_[A-Z_]+=[0-9a-z]+$' "$SRC/docker/lite.env"; fi
  } > "$ENVF.tmp"
  unset token
  chmod 0600 "$ENVF.tmp" && mv "$ENVF.tmp" "$ENVF"
  ok "$ENVF (root, 0600)"
}

service() {
  step "6/7 service"
  install -d -m 0755 "$OPT"
  install -m 0644 "$SRC/docker/compose.yaml" "$OPT/compose.yaml"
  cat > "$UNIT.tmp" <<EOF
[Unit]
Description=mediawash (CDR for uploaded images: api + worker under gVisor)
Requires=docker.service
After=docker.service network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/docker compose -p mediawash --env-file $ENVF -f $OPT/compose.yaml up -d --remove-orphans
ExecStop=/usr/bin/docker compose -p mediawash --env-file $ENVF -f $OPT/compose.yaml down
TimeoutStartSec=120

[Install]
WantedBy=multi-user.target
EOF
  chmod 0644 "$UNIT.tmp" && mv "$UNIT.tmp" "$UNIT"
  systemctl daemon-reload
  systemctl enable mediawash.service >/dev/null 2>&1
  systemctl restart mediawash.service
  local _
  for _ in $(seq 1 60); do curl -s -o /dev/null "http://127.0.0.1:$PORT/" && break; sleep 1; done
  [ "$(docker inspect -f '{{.HostConfig.Runtime}}' mediawash-worker-1 2>/dev/null)" = runsc ] || die "the worker is not running under runsc"
  ok "mediawash.service enabled and running · api on 127.0.0.1:$PORT · worker under runsc, no network"
}

selftest() {
  local tmp=$TMPD/selftest id st i
  step "7/7 self-test"
  mkdir -m 0700 "$tmp"
  docker run --rm --network none mediawash:local python3 -I -B -c \
    "import sys; from PIL import Image; Image.new('RGB', (64, 48), (200, 30, 30)).save(sys.stdout.buffer, 'PNG')" > "$tmp/in.png"
  # the token goes to curl in a 0600 header file, never on a command line
  printf 'Authorization: Bearer %s\n' "$(grep -m1 '^MEDIAWASH_TOKEN=' "$ENVF" | cut -d= -f2)" > "$tmp/h"
  id=$(curl -s -H @"$tmp/h" -H 'Content-Type: application/octet-stream' --data-binary @"$tmp/in.png" \
    "http://127.0.0.1:$PORT/v1/wash?type=image" | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["id"])') \
    || die "the API did not accept the test image"
  [[ "$id" =~ ^[0-9a-f]{32}$ ]] || die "unexpected job id"
  for i in $(seq 1 60); do
    st=$(curl -s -H @"$tmp/h" "http://127.0.0.1:$PORT/v1/jobs/$id" | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["status"])' || true)
    [ "$st" = queued ] || break
    sleep 1
  done
  [ "$st" = clean ] || die "the test image came back '$st', expected clean (see: docker logs mediawash-worker-1)"
  curl -sf -H @"$tmp/h" -o "$tmp/out" "http://127.0.0.1:$PORT/v1/jobs/$id/file" || die "could not download the clean copy"
  # an opaque image always comes back as JPEG
  head -c 3 "$tmp/out" | od -An -tx1 | tr -d ' \n' | grep -q '^ffd8ff$' || die "the clean copy is not a JPEG"
  ok "an opaque test PNG went in and a clean JPEG came out"
}

install_all() {
  local want=auto
  case "${1:-}" in --lite) want=lite ;; --full) want=full ;; "") ;; *) die "unknown option: $1" ;; esac
  TMPD=$(mktemp -d); trap 'rm -rf "$TMPD"' EXIT   # one temp dir (key, test image, token header), gone on any exit
  checks "$want"; docker_pkgs; gvisor; image; config; service; selftest
  say ""
  say "mediawash is installed. API: http://127.0.0.1:$PORT (local only)."
  say "Your app needs the token from $ENVF (MEDIAWASH_TOKEN). Read it as root; don't paste it in chats or logs."
}

status() {
  systemctl is-active --quiet mediawash.service && ok "mediawash.service active" || say "FAIL mediawash.service not active"
  [ "$(docker inspect -f '{{.HostConfig.Runtime}}' mediawash-worker-1 2>/dev/null)" = runsc ] && ok "worker under runsc" || say "FAIL worker not under runsc"
  curl -s -o /dev/null "http://127.0.0.1:$PORT/" && ok "api answers on 127.0.0.1:$PORT" || say "FAIL api does not answer"
}

uninstall() {
  [ "$(id -u)" = 0 ] || die "run as root (sudo)"
  systemctl disable --now mediawash.service >/dev/null 2>&1 || true
  [ -f "$OPT/compose.yaml" ] && [ -f "$ENVF" ] && dc down -v >/dev/null 2>&1 || true
  rm -f "$UNIT"; systemctl daemon-reload
  rm -rf "$OPT"
  docker image rm mediawash:local >/dev/null 2>&1 || true
  if [ "${1:-}" = --purge ]; then rm -rf "$ETC"; ok "removed, token included"; else ok "removed (token kept in $ENVF; --purge deletes it)"; fi
  say "     Docker and gVisor stay installed: other software may use them."
}

case "${1:-}" in
  install) shift; install_all "$@" ;;
  status) status ;;
  uninstall) shift; uninstall "$@" ;;
  *) say "usage: sudo bash scripts/install.sh install [--lite|--full] | status | uninstall [--purge]"; exit 2 ;;
esac
