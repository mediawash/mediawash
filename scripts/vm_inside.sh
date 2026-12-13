#!/usr/bin/env bash
# Runs INSIDE the disposable build VM (never on a developer machine). Prints only short text.
#   vm_inside.sh setup   Docker from Debian's signed APT + gVisor from its official signed APT repo
#   vm_inside.sh build   base image by digest, Pillow wheel by sha256, docker build -> mediawash:local
#   vm_inside.sh test    unit tests in the image, hostile set (made offline), compose up, e2e, isolation checks
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./deps.lock; set +a
export DEBIAN_FRONTEND=noninteractive

setup() {
  apt-get update -q
  apt-get install -y -q --no-install-recommends docker.io docker-cli docker-compose ca-certificates curl gnupg >/dev/null
  # gVisor: exactly the official path (gvisor.dev/docs/user_guide/install, read 30-nov-2026)
  rm -f /usr/share/keyrings/gvisor-archive-keyring.gpg   # re-run safe: gpg would ask before overwriting
  curl -fsSL https://gvisor.dev/archive.key | gpg --dearmor -o /usr/share/keyrings/gvisor-archive-keyring.gpg
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/gvisor-archive-keyring.gpg] https://storage.googleapis.com/gvisor/releases release main" > /etc/apt/sources.list.d/gvisor.list
  apt-get update -q
  apt-get install -y -q runsc >/dev/null
  systemctl restart docker
  if ! docker info --format '{{json .Runtimes}}' | grep -q runsc; then
    # the package configures Docker only if Docker was already there when it installed; otherwise the official command
    runsc install >/dev/null && systemctl restart docker
  fi
  docker info --format '{{json .Runtimes}}' | grep -q runsc || { echo "FAIL runsc is not a Docker runtime"; exit 1; }
  echo "setup ok: docker $(docker version --format '{{.Server.Version}}'), $(runsc --version 2>/dev/null | head -1), compose $(docker compose version --short)"
}

build() {
  bash scripts/build_image.sh
}

test_all() {
  local T token rc=0
  T=$(mktemp -d)
  trap 'docker compose -f docker/compose.yaml down -v >/dev/null 2>&1 || true; rm -rf "$T"' RETURN
  echo "→ unit tests (inside the image, no network)"
  docker run --rm --network none -v "$PWD/tests/unit:/t:ro" -e MEDIAWASH_JOBS_DIR=/tmp mediawash:local \
    sh -c 'python3 -I -B /t/test_core.py 2>&1 | tail -3'
  echo "→ hostile set (generated offline, inside the image)"
  cp tests/hostile/generate.py "$T/" && chmod 777 "$T"
  docker run --rm --network none -v "$T:/out" mediawash:local python3 -I -B /out/generate.py /out
  echo "→ the worker refuses to start with a network (fail closed)"
  out=$(docker run --rm mediawash:local python3 -I -B -m mediawash.worker 2>&1 || true)   # capture first: grep -q + pipefail = false FAIL
  case "$out" in *"refuses to start"*) echo "ok   worker refuses a networked container" ;; *) echo "FAIL worker started with a network"; rc=1 ;; esac
  echo "→ compose up"
  token=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
  export MEDIAWASH_TOKEN="$token" MEDIAWASH_STAGE_MEMORY_MB="${STAGE_MB:-768}" MEDIAWASH_WORKER_MEMORY=1g MEDIAWASH_DELIVERED_GRACE_SECONDS=5
  docker compose -f docker/compose.yaml up -d --quiet-pull >/dev/null 2>&1
  for _ in $(seq 1 30); do curl -s -o /dev/null http://127.0.0.1:8088/ && break; sleep 1; done
  [ "$(docker inspect -f '{{.HostConfig.Runtime}}' mediawash-worker-1)" = runsc ] && echo "ok   worker runtime is runsc" || { echo "FAIL worker runtime"; rc=1; }
  ifs=$(docker compose -f docker/compose.yaml exec -T worker python3 -I -c "print(open('/proc/net/dev').read().count(':'))")
  [ "$ifs" = 1 ] && echo "ok   worker sees only loopback" || { echo "FAIL worker interfaces: $ifs"; rc=1; }
  echo "→ e2e"
  python3 -I tests/e2e.py "$T" 8088 || rc=1
  echo "→ TTL: a clean job nobody downloads is gone after the TTL"
  docker compose -f docker/compose.yaml down >/dev/null 2>&1
  MEDIAWASH_TTL_SECONDS=3 docker compose -f docker/compose.yaml up -d >/dev/null 2>&1
  for _ in $(seq 1 30); do curl -s -o /dev/null http://127.0.0.1:8088/ && break; sleep 1; done
  id=$(curl -s -H "Authorization: Bearer $token" -H 'Content-Type: application/octet-stream' --data-binary "@$T/ok_palette.png" 'http://127.0.0.1:8088/v1/wash?type=image' | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  sleep 12
  code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $token" "http://127.0.0.1:8088/v1/jobs/$id")
  [ "$code" = 404 ] && echo "ok   expired job answers 404" || { echo "FAIL expired job answered $code"; rc=1; }
  echo "→ result: $([ $rc = 0 ] && echo PASS || echo FAIL)"
  return $rc
}

# RAM: peak memory of the worker container (the kernel's cgroup memory.peak, page cache and tmpfs included) for one job
# at a time, 12/24/40 MP as JPEG and PNG. The worker gets a fresh container per file, generous limits so nothing is
# rejected for memory, and the number printed is what a mem_limit has to cover.
ram() {
  local T token rc=0
  T=$(mktemp -d)
  trap 'docker compose -f docker/compose.yaml down -v >/dev/null 2>&1 || true; rm -rf "$T"' RETURN
  cp tests/ram_gen.py "$T/" && chmod 777 "$T"
  local sizes="${RAM_SIZES:-12mp 24mp 40mp 48mp 64mp 100mp}" files="" s
  docker run --rm --network none -v "$T:/out" mediawash:local python3 -I -B /out/ram_gen.py /out $sizes
  for s in $sizes; do files="$files $s.jpg $s.png"; done
  token=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
  # clean copies up to RAM_OUT pixels (default: the 1 GB proposal, 24 MP); uploads up to 200 MP are opened and shrunk
  export MEDIAWASH_TOKEN="$token" MEDIAWASH_STAGE_MEMORY_MB=4096 MEDIAWASH_WORKER_MEMORY=4g \
    MEDIAWASH_MAX_PIXELS="${RAM_OUT:-24000000}" MEDIAWASH_MAX_SOURCE_PIXELS=200000000
  echo "ram: clean copies up to $MEDIAWASH_MAX_PIXELS pixels"
  for f in $files; do
    docker compose -f docker/compose.yaml up -d --force-recreate --quiet-pull >/dev/null 2>&1
    for _ in $(seq 1 30); do curl -s -o /dev/null http://127.0.0.1:8088/ && break; sleep 1; done
    cid=$(docker inspect -f '{{.Id}}' mediawash-worker-1)
    cg=$(find /sys/fs/cgroup -maxdepth 4 -type d -name "*$cid*" | head -1)
    [ -n "$cg" ] && [ -r "$cg/memory.peak" ] || { echo "FAIL no cgroup memory.peak for the worker"; return 1; }
    t0=$(date +%s)
    id=$(curl -s -H "Authorization: Bearer $token" -H 'Content-Type: application/octet-stream' --data-binary "@$T/$f" \
      'http://127.0.0.1:8088/v1/wash?type=image' | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["id"])')
    st=queued
    for _ in $(seq 1 120); do
      st=$(curl -s -H "Authorization: Bearer $token" "http://127.0.0.1:8088/v1/jobs/$id" \
        | python3 -I -c 'import json,sys; d=json.load(sys.stdin); print(d["status"] + ("/" + d["reason"] if "reason" in d else ""))')
      [ "$st" = queued ] || break
      sleep 1
    done
    echo "ram $f: $st · peak $(( $(cat "$cg/memory.peak") / 1048576 )) MiB · $(( $(date +%s) - t0 )) s"
  done
}

# A memory profile with its REAL limits (nothing overridden): what fits comes out clean, what does not is rejected
# as too_large, and the worker's peak stays under its mem_limit. 1gb = compose defaults; lite = docker/lite.env.
perfil() {
  local p=$1 T token rc=0 envf=() f want st peak
  local -A expect
  if [ "$p" = lite ]; then
    envf=(--env-file docker/lite.env); expect=([12mp.jpg]=clean [12mp.png]=clean [24mp.jpg]=clean [24mp.png]=rejected/memory [40mp.jpg]=rejected/too_large [40mp.png]=rejected/too_large)
  else
    expect=([12mp.jpg]=clean [24mp.png]=clean [48mp.jpg]=clean [48mp.png]=rejected/memory [64mp.jpg]=rejected/too_large [64mp.png]=rejected/too_large)
  fi
  T=$(mktemp -d)
  trap 'docker compose -f docker/compose.yaml down -v >/dev/null 2>&1 || true; rm -rf "$T"' RETURN
  cp tests/ram_gen.py "$T/" && chmod 777 "$T"
  docker run --rm --network none -v "$T:/out" mediawash:local python3 -I -B /out/ram_gen.py /out 12mp 24mp 40mp 48mp 64mp >/dev/null
  token=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
  unset MEDIAWASH_STAGE_MEMORY_MB MEDIAWASH_WORKER_MEMORY MEDIAWASH_MAX_PIXELS MEDIAWASH_MAX_SOURCE_PIXELS MEDIAWASH_MAX_BYTES
  export MEDIAWASH_TOKEN="$token"
  echo "perfil $p: worker mem_limit $(docker compose "${envf[@]}" -f docker/compose.yaml config 2>/dev/null | grep -m1 -A0 'mem_limit' | tail -1 | tr -d ' ')"
  for f in $(printf '%s\n' "${!expect[@]}" | sort -V); do
    want=${expect[$f]}
    docker compose "${envf[@]}" -f docker/compose.yaml up -d --force-recreate >/dev/null 2>&1
    for _ in $(seq 1 30); do curl -s -o /dev/null http://127.0.0.1:8088/ && break; sleep 1; done
    cid=$(docker inspect -f '{{.Id}}' mediawash-worker-1)
    cg=$(find /sys/fs/cgroup -maxdepth 4 -type d -name "*$cid*" | head -1)
    id=$(curl -s -H "Authorization: Bearer $token" -H 'Content-Type: application/octet-stream' --data-binary "@$T/$f" \
      'http://127.0.0.1:8088/v1/wash?type=image' | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["id"])')
    st=queued
    for _ in $(seq 1 120); do
      st=$(curl -s -H "Authorization: Bearer $token" "http://127.0.0.1:8088/v1/jobs/$id" \
        | python3 -I -c 'import json,sys; d=json.load(sys.stdin); print(d["status"] + ("/" + d["reason"] if "reason" in d else ""))')
      [ "$st" = queued ] || break
      sleep 1
    done
    peak=$(( $(cat "$cg/memory.peak") / 1048576 ))
    if [ "$st" = "$want" ]; then echo "ok   $f: $st · peak $peak MiB"; else echo "FAIL $f: $st (expected $want) · peak $peak MiB"; rc=1; fi
  done
  echo "→ perfil $p: $([ $rc = 0 ] && echo PASS || echo FAIL)"
  return $rc
}

# Worst-case decodes at the profile's source cap (security review, 05-dec-2026): progressive 4:4:4 JPEG, CMYK JPEG, palette PNG
# with transparency. Each one must end clean or rejected (never «internal», never a dead worker), and the next job
# right after them, on the SAME worker (no recreate), must come out clean.
peor() {
  local p=$1 T token rc=0 envf=() size f st peak restarts cap
  if [ "$p" = lite ]; then envf=(--env-file docker/lite.env); size=24mp; else size=50mp; fi
  T=$(mktemp -d)
  trap 'docker compose -f docker/compose.yaml down -v >/dev/null 2>&1 || true; rm -rf "$T"' RETURN
  cp tests/ram_gen.py "$T/" && chmod 777 "$T"
  docker run --rm --network none -v "$T:/out" mediawash:local python3 -I -B /out/ram_gen.py /out peor "$size"
  docker run --rm --network none -v "$T:/out" mediawash:local python3 -I -B /out/ram_gen.py /out 12mp >/dev/null
  token=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
  unset MEDIAWASH_STAGE_MEMORY_MB MEDIAWASH_WORKER_MEMORY MEDIAWASH_MAX_PIXELS MEDIAWASH_MAX_SOURCE_PIXELS MEDIAWASH_MAX_BYTES
  export MEDIAWASH_TOKEN="$token"
  docker compose "${envf[@]}" -f docker/compose.yaml up -d --force-recreate >/dev/null 2>&1
  for _ in $(seq 1 30); do curl -s -o /dev/null http://127.0.0.1:8088/ && break; sleep 1; done
  cap=$(docker logs mediawash-worker-1 2>&1 | grep -m1 -o 'cage memory cap [0-9]* MiB')
  echo "peor $p ($size): $cap"
  cid=$(docker inspect -f '{{.Id}}' mediawash-worker-1)
  cg=$(find /sys/fs/cgroup -maxdepth 4 -type d -name "*$cid*" | head -1)
  for f in "$size-prog444.jpg" "$size-cmyk.jpg" "$size-p.png" 12mp.jpg; do
    id=$(curl -s -H "Authorization: Bearer $token" -H 'Content-Type: application/octet-stream' --data-binary "@$T/$f" \
      'http://127.0.0.1:8088/v1/wash?type=image' | python3 -I -c 'import json,sys; print(json.load(sys.stdin).get("id", ""))')
    st=queued
    for _ in $(seq 1 120); do
      [ -n "$id" ] || { st=no-id; break; }
      st=$(curl -s -H "Authorization: Bearer $token" "http://127.0.0.1:8088/v1/jobs/$id" \
        | python3 -I -c 'import json,sys; d=json.load(sys.stdin); print(d["status"] + ("/" + d["reason"] if "reason" in d else ""))')
      [ "$st" = queued ] || break
      sleep 1
    done
    peak=$(( $(cat "$cg/memory.peak") / 1048576 ))
    case "$f:$st" in
      12mp.jpg:clean|*-*:clean) echo "ok   $f: $st · peak so far $peak MiB" ;;
      *-*:rejected/internal|*:queued|*:no-id) echo "FAIL $f: $st · peak so far $peak MiB"; rc=1 ;;
      *-*:rejected/*) echo "ok   $f: $st · peak so far $peak MiB" ;;
      *) echo "FAIL $f: $st · peak so far $peak MiB"; rc=1 ;;
    esac
  done
  restarts=$(docker inspect -f '{{.RestartCount}} {{.State.Status}} oom={{.State.OOMKilled}}' mediawash-worker-1)
  echo "worker: restarts/estado $restarts"
  case "$restarts" in "0 running oom=false") ;; *) rc=1 ;; esac
  echo "→ peor $p: $([ $rc = 0 ] && echo PASS || echo FAIL)"
  return $rc
}

# What one decode cage really needs, with no RLIMIT_AS: VmPeak (address space) and VmHWM (resident) per file, under
# gVisor, with each profile's image limits. Used to size STAGE_MEMORY and the worker limit (05-dec-2026).
jaula() {
  local T f
  T=$(mktemp -d)
  trap 'rm -rf "$T"' RETURN
  cp tests/ram_gen.py tests/cage_peak.py "$T/" && chmod 777 "$T"
  docker run --rm --network none -v "$T:/out" mediawash:local python3 -I -B /out/ram_gen.py /out 12mp 24mp 48mp >/dev/null
  docker run --rm --network none -v "$T:/out" mediawash:local python3 -I -B /out/ram_gen.py /out peor 50mp 24mp >/dev/null
  echo "-- 1gb (salida 24 MP, origen 50 MP, 20 MiB)"
  for f in 12mp.jpg 12mp.png 24mp.jpg 24mp.png 48mp.jpg 48mp.png 50mp-444.jpg 50mp-rot6.jpg 50mp-prog444.jpg 50mp-cmyk.jpg 50mp-p.png; do
    docker run --rm --runtime=runsc --network none -v "$T:/out:ro" mediawash:local python3 -I -B /out/cage_peak.py "/out/$f" search
  done
  echo "-- lite (salida 8 MP, origen 24 MP, 10 MiB)"
  for f in 12mp.jpg 12mp.png 24mp.jpg 24mp-444.jpg 24mp-rot6.jpg 24mp.png 24mp-prog444.jpg 24mp-cmyk.jpg 24mp-p.png; do
    docker run --rm --runtime=runsc --network none -e MEDIAWASH_MAX_PIXELS=8000000 -e MEDIAWASH_MAX_SOURCE_PIXELS=24000000 \
      -e MEDIAWASH_MAX_BYTES=10485760 -v "$T:/out:ro" mediawash:local python3 -I -B /out/cage_peak.py "/out/$f" search
  done
}

# Lite on a REAL 512 MB machine (05-dec-2026): files are made beforehand (lite512-prep, with the VM still big,
# into /root/lite512, which to_vm.sh does not wipe); then, with the VM at 512 MB, lite512 sends 5 uploads AT ONCE
# (the heaviest JPEG lite admits, twice, plus the formats it rejects) and one more after them, while vmstat watches
# swap. PASS = expected results, no host OOM, no swap traffic, worker never restarted.
L512=/root/lite512
lite512_prep() {
  mkdir -p "$L512" && cp tests/ram_gen.py "$L512/" && chmod 777 "$L512"
  docker run --rm --network none -v "$L512:/out" mediawash:local python3 -I -B /out/ram_gen.py /out 12mp 24mp >/dev/null
  docker run --rm --network none -v "$L512:/out" mediawash:local python3 -I -B /out/ram_gen.py /out peor 24mp >/dev/null
  ls "$L512"
}

lite512() {
  local token rc=0 oom0 oom1 f st i restarts vm_pid= av_pid=
  local -a ids files
  # 24mp-444 (baseline 4:4:4) and 24mp-rot6 (EXIF orientation 6: transpose copies the frame), security review 05-dec: if either
  # ends «memory», lite cannot promise «JPEG up to 24 MP» without the fine print
  local -A expect=([24mp.jpg]=clean [12mp.png]=clean [24mp.png]=rejected/memory [24mp-prog444.jpg]=rejected/decode_failed [24mp-p.png]=rejected/memory [12mp.jpg]=clean [24mp-444.jpg]=clean [24mp-rot6.jpg]=clean)
  echo "memoria total: $(free -m | awk '/^Mem:/{print $2}') MiB · swap: $(free -m | awk '/^Swap:/{print $2}') MiB"
  oom0=$(journalctl -k -b --no-pager 2>/dev/null | grep -ci 'out of memory' || true)
  token=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
  unset MEDIAWASH_STAGE_MEMORY_MB MEDIAWASH_WORKER_MEMORY MEDIAWASH_MAX_PIXELS MEDIAWASH_MAX_SOURCE_PIXELS MEDIAWASH_MAX_BYTES
  export MEDIAWASH_TOKEN="$token"
  trap 'docker compose -f docker/compose.yaml down -v >/dev/null 2>&1 || true; kill $vm_pid $av_pid 2>/dev/null || true' RETURN
  docker compose --env-file docker/lite.env -f docker/compose.yaml up -d --force-recreate >/dev/null 2>&1
  for _ in $(seq 1 60); do curl -s -o /dev/null http://127.0.0.1:8088/ && break; sleep 1; done
  echo "$(docker logs mediawash-worker-1 2>&1 | grep -m1 -o 'cage memory cap [0-9]* MiB') · libre antes: $(free -m | awk '/^Mem:/{print $7}') MiB"
  vmstat -n 1 > /tmp/lite512.vmstat & vm_pid=$!
  (while :; do awk '/^MemAvailable:/{print $2}' /proc/meminfo; sleep 0.5; done) > /tmp/lite512.avail & av_pid=$!
  files=(24mp.jpg 24mp-444.jpg 24mp-rot6.jpg 24mp.png 24mp-prog444.jpg 24mp-p.png)
  for f in "${files[@]}"; do
    curl -s -H "Authorization: Bearer $token" -H 'Content-Type: application/octet-stream' --data-binary "@$L512/$f" \
      'http://127.0.0.1:8088/v1/wash?type=image' > "/tmp/lite512.$f.$RANDOM" &
  done
  wait $(jobs -p | grep -v -e "^$vm_pid$" -e "^$av_pid$") 2>/dev/null || true
  files+=(12mp.png 12mp.jpg)
  for f in 12mp.png 12mp.jpg; do
    curl -s -H "Authorization: Bearer $token" -H 'Content-Type: application/octet-stream' --data-binary "@$L512/$f" \
      'http://127.0.0.1:8088/v1/wash?type=image' > "/tmp/lite512.$f.$RANDOM"
  done
  for r in /tmp/lite512.*.*; do
    [ "$r" = /tmp/lite512.vmstat ] && continue
    f=$(basename "$r"); f=${f#lite512.}; f=${f%.*}
    i=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("id", ""))' "$r" 2>/dev/null || true)
    st=no-id
    for _ in $(seq 1 180); do
      [ -n "$i" ] || break
      st=$(curl -s -H "Authorization: Bearer $token" "http://127.0.0.1:8088/v1/jobs/$i" \
        | python3 -I -c 'import json,sys; d=json.load(sys.stdin); print(d["status"] + ("/" + d["reason"] if "reason" in d else ""))')
      [ "$st" = queued ] || break
      sleep 1
    done
    if [ "$st" = "${expect[$f]}" ]; then echo "ok   $f: $st"; else echo "FAIL $f: $st (expected ${expect[$f]})"; rc=1; fi
    rm -f "$r"
  done
  kill $vm_pid $av_pid 2>/dev/null || true
  echo "MemAvailable mín: $(sort -n /tmp/lite512.avail | head -1 | awk '{printf "%d", $1/1024}') MiB (muestras cada 0,5 s: $(wc -l < /tmp/lite512.avail))"
  rm -f /tmp/lite512.avail
  awk 'NR>2 {if ($3>s) s=$3; si+=$7; so+=$8; if (m=="" || $4<m) m=$4} END {printf "vmstat: swap usado máx %d KiB · swap in %d · swap out %d · libre mín %d MiB\n", s, si, so, m/1024}' /tmp/lite512.vmstat
  if awk 'NR>2 && ($7>0 || $8>0) {found=1} END {exit !found}' /tmp/lite512.vmstat; then echo "FAIL hubo tráfico de swap"; rc=1; fi
  rm -f /tmp/lite512.vmstat
  oom1=$(journalctl -k -b --no-pager 2>/dev/null | grep -ci 'out of memory' || true)
  echo "OOM del host: antes $oom0 · después $oom1"
  [ "$oom1" = "$oom0" ] || rc=1
  restarts=$(docker inspect -f '{{.RestartCount}} {{.State.Status}} oom={{.State.OOMKilled}}' mediawash-worker-1)
  echo "worker: restarts/estado $restarts"
  case "$restarts" in "0 running oom=false") ;; *) rc=1 ;; esac
  echo "→ lite512: $([ $rc = 0 ] && echo PASS || echo FAIL)"
  return $rc
}

case "${1:-}" in
  jaula) jaula ;;
  lite512-prep) lite512_prep ;;
  lite512) lite512 ;;
  setup) setup ;;
  # fingerprint of the gVisor key already in this VM's keyring (to pin it in deps.lock as GVISOR_KEY_FPR)
  gvisor-fpr) gpg --batch --no-default-keyring --homedir "$(mktemp -d)" --show-keys --with-colons /usr/share/keyrings/gvisor-archive-keyring.gpg 2>/dev/null | awk -F: '/^(pub|uid):/{print $1, $10} /^fpr:/{print "fpr", $10}' ;;
  # fields of gVisor's Release file, for GVISOR_APT_RELEASE in deps.lock (apt's own copy, already signature-checked)
  gvisor-release) grep -hE '^(Origin|Label|Suite|Codename):' /var/lib/apt/lists/storage.googleapis.com_gvisor_releases_dists_release_*Release ;;
  install) bash scripts/install.sh install && bash scripts/install.sh status ;;
  install-again) bash scripts/install.sh install && bash scripts/install.sh status ;;
  uninstall) bash scripts/install.sh uninstall --purge && { systemctl is-enabled mediawash.service >/dev/null 2>&1 && echo "FAIL unit still enabled" || echo "ok   unit gone"; } ;;
  build) build ;;
  # the .deb (scripts/build_deb.sh): image first, then the package; version from DEB_VERSION (checked in to_vm.sh)
  deb-build) build && bash scripts/build_deb.sh "${DEB_VERSION:-0.1.0~rc1}" ;;
  test) test_all ;;
  ram) ram ;;
  perfil-1gb) perfil 1gb ;;
  perfil-lite) perfil lite ;;
  peor-1gb) peor 1gb ;;
  peor-lite) peor lite ;;
  *) echo "usage: vm_inside.sh setup|build|test|ram|perfil-1gb|perfil-lite|peor-1gb|peor-lite"; exit 2 ;;
esac
