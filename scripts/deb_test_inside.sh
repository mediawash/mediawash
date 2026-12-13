#!/usr/bin/env bash
# Staging test of the .deb, INSIDE a clean disposable Debian VM, as root. Never on a developer machine or prod.
#   bash deb_test_inside.sh <rc1.deb> <rc2.deb>
# Covers the security review's checklist (06-dec-2026): (a) clean install, interactive (Enter to all) and noninteractive;
# (b) without runsc it stays stopped and never runs on runc; (c) gVisor's repo provides runsc only; (d) only
# 127.0.0.1:PORT listens; (e) docker reload keeps other containers running; (f) purge leaves nothing of ours;
# (g) upgrade rc1 -> rc2 keeps the token. (h) lintian runs in the build VM. Prints only short text; the token is
# compared by hash, never printed.
set -uo pipefail
RC1=${1:?rc1.deb}; RC2=${2:?rc2.deb}
export LC_ALL=C.UTF-8
L=$(mktemp -d); fails=0
ok()   { echo "ok   $*"; }
bad()  { echo "FAIL $*"; fails=$((fails + 1)); }
sec()  { echo; echo "== $*"; }
tokh() { sed -n 's/^MEDIAWASH_TOKEN=//p' /etc/mediawash/mediawash.env 2>/dev/null | sha256sum | cut -c1-12; }
port() { sed -n 's/^MEDIAWASH_PORT=//p' /etc/mediawash/mediawash.env 2>/dev/null; }
no_worker() { [ -z "$(docker ps -aq --filter name=mediawash-worker 2>/dev/null)" ]; }

stopped_never_runc() {   # (b)
  if systemctl is-active --quiet mediawash.service; then bad "(b) service active without runsc"; else ok "(b) service not active"; fi
  if no_worker; then ok "(b) no worker container exists"; else bad "(b) a worker container exists without runsc"; fi
  if systemctl start mediawash.service 2>/dev/null; then bad "(b) manual start succeeded without runsc"; else ok "(b) manual start refused (check-runsc)"; fi
  no_worker && ok "(b) still no worker after the manual start" || bad "(b) worker appeared after manual start"
  grep -q 'is NOT running' "$1" && ok "(b) the install said it is not running" || bad "(b) no 'NOT running' message"
}

clean_after_purge() {   # (f)
  local left
  left=$(find /etc /var/lib /usr/lib /usr/share /usr/sbin -name '*mediawash*' -not -path '/var/lib/dpkg/*' 2>/dev/null | grep -v '^/var/lib/docker' || true)
  [ -z "$left" ] && ok "(f) no mediawash files in /etc /var/lib /usr" || bad "(f) left: $(echo $left)"
  [ -z "$(docker volume ls -q | grep -i mediawash)" ] && ok "(f) no volume" || bad "(f) volume left"
  [ -z "$(docker image ls -q mediawash:local)" ] && ok "(f) no image" || bad "(f) image left"
  [ -z "$(docker ps -aq --filter name=mediawash)" ] && ok "(f) no containers" || bad "(f) containers left"
  [ -z "$(debconf-show mediawash 2>/dev/null)" ] && ok "(f) debconf answers purged" || bad "(f) debconf answers left"
  grep -rqs 'gvisor' /etc/apt/sources.list.d/ /etc/apt/preferences.d/ && bad "(f) gVisor apt source/pin left" || ok "(f) no gVisor apt source or pin"
  dpkg -s mediawash >/dev/null 2>&1 && bad "(f) package still known" || ok "(f) package gone"
}

up_checks() {   # after runsc arrives: running, (d)
  local p; p=$(port)
  mediawash status > "$L/status" 2>&1 && ok "status: $(tr '\n' ' ' < "$L/status" | sed 's/ok   //g')" || { bad "status"; cat "$L/status"; }
  mediawash selftest >/dev/null 2>&1 && ok "selftest clean" || bad "selftest"
  local listen; listen=$(ss -Hltn "sport = :$p" | awk '{print $4}' | sort -u | tr '\n' ' ')
  [ "$listen" = "127.0.0.1:$p " ] && ok "(d) only 127.0.0.1:$p listens" || bad "(d) listening on: $listen"
}

sec "0. machine"
. /etc/os-release; echo "$PRETTY_NAME · $(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo) MiB · runsc: $(command -v runsc || echo none) · docker: $(command -v docker || echo none)"
apt-get update -qq

sec "1. (a) interactive, Enter to all, clean machine (rc1)"
# debconf's teletype frontend needs a terminal: script(1) gives it one; Enter to every question
# (a finite number of Enters and a timeout: a question that never accepts Enter shows up as repeated prompts, not a hang)
# Debian's default frontend (dialog = whiptail) in a terminal from script(1), one Enter every 4 s. (The teletype
# frontend is not used here: its select question gets an empty default and re-asks on Enter; known, to look at.)
# 13-dec-2026: Enters for up to 280 s, inside the 300 s timeout. On a brand-new VM apt downloads everything first and the
# questions came after the old 12 Enters (48 s) had run out: the run stopped at «Add gVisor's official APT repository?».
(for _ in $(seq 70); do sleep 4; printf '\r'; done) \
  | TERM=xterm timeout 300 script -qec "DEBIAN_FRONTEND=dialog apt-get install -y -q $RC1" /dev/null > "$L/i1" 2>&1
rc=${PIPESTATUS[1]}
[ $rc = 0 ] && ok "(a) apt exit 0" || { bad "(a) apt exit $rc"; tail -c 2000 "$L/i1"; }
ans=$(debconf-show mediawash | tr -d '* ' | sort | tr '\n' ' ')
case "$ans" in *add-gvisor-source:true*next-step:*port:8088*profile:full*) ok "(a) Enter to all: $ans" ;; *) bad "(a) answers: $ans" ;; esac
grep -aq "one more step" "$L/i1" && ok "(a) it said the one step left" || bad "(a) no 'one more step' message"
# preinst warns outside Debian 13 (69393ae); on this Debian 13 it must stay quiet
grep -aq "not tested here" "$L/i1" && bad "(a) preinst warned on Debian 13" || ok "(a) preinst quiet on Debian 13"
echo "     profile=$(debconf-show mediawash | sed -n 's/.*mediawash\/profile: //p') port=$(port)"
stopped_never_runc "$L/i1"

sec "2. (c) gVisor repository pinned to runsc"
apt-get update -qq
apt-cache policy | grep -B1 -A1 gvisor | sed 's/^/     /' | head -6
apt-cache policy runsc | sed 's/^/     /' | head -8
cand=$(apt-cache policy runsc | sed -n 's/^ *Candidate: //p')
dpkg --compare-versions "$cand" ge 20261012 && ok "(c) runsc candidate $cand comes from gVisor" || bad "(c) runsc candidate: $cand"
# (outputs captured first: grep -q + pipefail would report a false FAIL)
pol=$(apt-cache policy); polr=$(apt-cache policy runsc)
grep -qE -- '-1 +https://storage.googleapis.com/gvisor' <<< "$pol" \
  && ok "(c) gVisor's repo as a whole is at -1" || bad "(c) gVisor's repo as a whole is not at -1"
pr=$(awk '/Version table/{t=1; next} t && $1 ~ /^2026/ {print $2; exit}' <<< "$polr")
[ "$pr" = 500 ] && ok "(c) only runsc (pinned on its own) comes from it, at 500" || bad "(c) runsc from gVisor at ${pr:-?}"
grep -E '^Pin:' /etc/apt/preferences.d/mediawash-gvisor-only-runsc | sort -u | sed 's/^/     /'

sec "3. (e) another container keeps running through docker reload"
docker load -q -i /usr/lib/mediawash/mediawash-image.tar.gz >/dev/null
docker run -d --name other --network none mediawash:local python3 -I -c 'import time; time.sleep(10**9)' >/dev/null
t0=$(docker inspect -f '{{.State.StartedAt}}' other)

sec "4. runsc arrives -> mediawash starts by itself (trigger)"
DEBIAN_FRONTEND=noninteractive apt-get install -y -q runsc > "$L/r1" 2>&1 && ok "runsc $(dpkg-query -W -f '${Version}' runsc) installed" || { bad "runsc install"; tail -20 "$L/r1"; }
grep -q 'running · API' "$L/r1" && ok "trigger brought it up" || { bad "trigger did not bring it up"; grep mediawash "$L/r1" | tail -8; }
t1=$(docker inspect -f '{{.State.StartedAt}} {{.State.Running}}' other)
[ "$t1" = "$t0 true" ] && ok "(e) the other container was not restarted" || bad "(e) other container: $t0 -> $t1"
docker rm -f other >/dev/null
up_checks

sec "5. (g) upgrade rc1 -> rc2 keeps the token"
h1=$(tokh)
DEBIAN_FRONTEND=noninteractive apt-get install -y -q "$RC2" > "$L/u" 2>&1 && ok "upgrade to $(dpkg-query -W -f '${Version}' mediawash)" || { bad "upgrade"; tail -20 "$L/u"; }
[ "$(tokh)" = "$h1" ] && ok "(g) same token after upgrade" || bad "(g) token changed"
up_checks

sec "6. reconfigure: another port without questions"
echo "mediawash mediawash/port string 8099" | debconf-set-selections
DEBIAN_FRONTEND=noninteractive dpkg-reconfigure mediawash > "$L/rc" 2>&1 && ok "reconfigured" || { bad "reconfigure"; tail -20 "$L/rc"; }
[ "$(port)" = 8099 ] && ok "port is 8099" || bad "port is $(port)"
[ "$(tokh)" = "$h1" ] && ok "token kept" || bad "token changed on reconfigure"
up_checks

sec "7. (f) purge"
apt-get purge -y -q mediawash > "$L/p1" 2>&1 && ok "purged" || { bad "purge"; tail -20 "$L/p1"; }
clean_after_purge

sec "8. (c) another repo with Origin Google + Suite release: no source, no pin"
apt-get purge -y -q runsc >/dev/null 2>&1; apt-get update -qq
fake=/var/lib/apt/lists/example.invalid_apt_dists_release_InRelease
printf 'Origin: Google\nSuite: release\nComponents: main\n' > "$fake"
DEBIAN_FRONTEND=noninteractive apt-get install -y -q "$RC2" > "$L/k1" 2>&1 || bad "(c) install with the fake Release"
grep -q 'add it by hand' "$L/k1" && ok "(c) it said to add gVisor's repo by hand" || bad "(c) no 'add it by hand' message"
[ -e /etc/apt/sources.list.d/mediawash-gvisor.sources ] || [ -e /etc/apt/preferences.d/mediawash-gvisor-only-runsc ] \
  && bad "(c) wrote the source or the pin despite the collision" || ok "(c) no source and no pin written"
apt-get purge -y -q mediawash >/dev/null 2>&1; rm -f "$fake"
clean_after_purge

sec "9. (a) noninteractive, clean again (runsc purged too)"
DEBIAN_FRONTEND=noninteractive apt-get install -y -q "$RC2" > "$L/n1" 2>&1; rc=$?
[ $rc = 0 ] && ok "(a) noninteractive apt exit 0" || { bad "(a) apt exit $rc"; tail -20 "$L/n1"; }
stopped_never_runc "$L/n1"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -q runsc > "$L/r2" 2>&1
grep -q 'running · API' "$L/r2" && ok "trigger brought it up" || bad "trigger did not bring it up"
up_checks
apt-get purge -y -q mediawash >/dev/null 2>&1
clean_after_purge

rm -rf "$L"
echo; echo "== result: $([ $fails = 0 ] && echo PASS || echo "FAIL ($fails)")"
exit $([ $fails = 0 ] && echo 0 || echo 1)
