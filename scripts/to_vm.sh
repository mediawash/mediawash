#!/usr/bin/env bash
# From the developer machine: send the committed code to the disposable build VM and run one step there.
# Only code goes in (git-tracked files, by pipe); only short text comes back. Nothing is built or run here.
#   scripts/to_vm.sh <vm ssh host> setup|build|test|ram
set -euo pipefail
cd "$(dirname "$0")/.."
VM=${1:?vm host}
STEP=${2:?setup|build|test|ram}
[[ "$VM" =~ ^[a-z][a-z0-9-]{1,19}$ ]] || { echo "bad vm name"; exit 2; }
[[ "$STEP" =~ ^(setup|build|test|ram|perfil-1gb|perfil-lite|peor-1gb|peor-lite|jaula|lite512-prep|lite512|gvisor-fpr|install|install-again|uninstall|deb-build|gvisor-release)$ ]] || { echo "bad step"; exit 2; }
git ls-files -z | tar --null -T - -c --owner=0 --group=0 \
  | ssh -o BatchMode=yes "$VM" 'mkdir -p /root/mw && find /root/mw -mindepth 1 -maxdepth 1 ! -name vendor -exec rm -rf {} + && tar -x -C /root/mw --no-same-owner'
# ram only: RAM_OUT (clean-copy pixel cap) and RAM_SIZES (e.g. "12mp 24mp") pass through, checked here first
RAM_OUT=${RAM_OUT:-24000000}
RAM_SIZES=${RAM_SIZES:-12mp 24mp 40mp 48mp 64mp 100mp}
[[ "$RAM_OUT" =~ ^[0-9]{1,9}$ ]] || { echo "bad RAM_OUT"; exit 2; }
[[ "$RAM_SIZES" =~ ^[0-9]{1,3}mp( [0-9]{1,3}mp){0,7}$ ]] || { echo "bad RAM_SIZES"; exit 2; }
DEB_VERSION=${DEB_VERSION:-0.1.0~rc1}
[[ "$DEB_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(~[a-z]+[0-9]*)?$ ]] || { echo "bad DEB_VERSION"; exit 2; }
ssh -o BatchMode=yes "$VM" "RAM_OUT=$RAM_OUT RAM_SIZES='$RAM_SIZES' DEB_VERSION='$DEB_VERSION' bash /root/mw/scripts/vm_inside.sh $STEP"
