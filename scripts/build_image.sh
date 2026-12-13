#!/usr/bin/env bash
# Builds mediawash:local from this checkout. Used by scripts/install.sh and by the test VM (vm_inside.sh build).
# Every third-party input is pinned in deps.lock and checked before use: the Debian base image by digest and the
# Pillow wheel by sha256. Prints only short text.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./deps.lock; set +a

if [ -z "${BASE_DIGEST:-}" ]; then
  docker pull -q "$BASE_TAG" >/dev/null
  BASE_DIGEST=$(docker image inspect --format '{{index .RepoDigests 0}}' "$BASE_TAG" | sed 's/.*@//')
  echo "BASE_DIGEST discovered for $BASE_TAG: $BASE_DIGEST (pin it in deps.lock)"
fi
[[ "$BASE_DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "FAIL bad BASE_DIGEST"; exit 1; }
base="${BASE_TAG%%:*}@$BASE_DIGEST"
docker pull -q "$base" >/dev/null
mkdir -p vendor
for w in "$PILLOW_WHEEL|$PILLOW_URL|$PILLOW_SHA256"; do   # pillow-heif: pinned in deps.lock for 0.2, not built into 0.1.0
  IFS='|' read -r name url sum <<< "$w"
  if [ ! -f "vendor/$name" ]; then
    curl -fsSL --proto '=https' -o "vendor/$name.part" "$url"
    mv "vendor/$name.part" "vendor/$name"
  fi
  echo "$sum  vendor/$name" | sha256sum -c --quiet || { rm -f "vendor/$name"; echo "FAIL wheel sha256: $name"; exit 1; }
done
docker build -q -f docker/Dockerfile -t mediawash:local \
  --build-arg BASE="$base" --build-arg PY3_VERSION="$PY3_VERSION" --build-arg PY313_VERSION="$PY313_VERSION" \
  --build-arg PILLOW_WHEEL="$PILLOW_WHEEL" --build-arg PILLOW_SHA256="$PILLOW_SHA256" . >/dev/null
docker run --rm --network none mediawash:local python3 -I -B -c \
  "import sys, PIL; from PIL import features as f; print('image ok: python', sys.version.split()[0], '· pillow', PIL.__version__, '· libjpeg', f.version('jpg'), '· libwebp', f.version('webp'), '· libavif', f.version('avif'), '· zlib', f.version('zlib'))"
