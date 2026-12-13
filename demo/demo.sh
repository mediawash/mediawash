#!/usr/bin/env bash
# Wash one image through a running stack: upload, wait, download the clean copy.
#   MEDIAWASH_TOKEN=... demo/demo.sh <image> [port]
set -euo pipefail
IMG=${1:?image file}
PORT=${2:-8088}
: "${MEDIAWASH_TOKEN:?set MEDIAWASH_TOKEN}"
URL="http://127.0.0.1:$PORT"
AUTH="Authorization: Bearer $MEDIAWASH_TOKEN"
id=$(curl -sf -H "$AUTH" -H 'Content-Type: application/octet-stream' --data-binary "@$IMG" "$URL/v1/wash?type=image" \
     | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["id"])')
echo "queued $id"
for _ in $(seq 1 120); do
  st=$(curl -sf -H "$AUTH" "$URL/v1/jobs/$id")
  case "$st" in *'"queued"'*) sleep 0.5 ;; *) break ;; esac
done
echo "$st"
case "$st" in
  *'"clean"'*) curl -sf -H "$AUTH" -o "clean-$id" "$URL/v1/jobs/$id/file" && echo "saved clean-$id" ;;
esac
