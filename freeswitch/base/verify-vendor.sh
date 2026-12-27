#!/bin/sh
# verify-vendor.sh <copy-dir>: check a vendored copy against VENDOR.sha256 (one "sha256  path" per file).
set -eu
[ $# -eq 1 ] || { echo "usage: $0 <copy-dir>" >&2; exit 2; }
list=$(cd "$(dirname "$0")" && pwd)/VENDOR.sha256
cd "$1" && shasum -a 256 -c "$list"
