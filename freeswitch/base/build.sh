#!/bin/sh
# Build localhost/fs-base:1.11.5. Pass 3248 to build localhost/fs-base:1.11.5-3248 as well.
# Pass --if-missing to skip the build when localhost/fs-base:1.11.5 already exists.
# ENGINE=docker works too. --format docker keeps the HEALTHCHECK.
set -eu
cd "$(dirname "$0")"
E=${ENGINE:-podman}
if [ "${1:-}" = --if-missing ]; then
  "$E" image inspect localhost/fs-base:1.11.5 >/dev/null 2>&1 && exit 0
  shift
fi
"$E" build --format docker --target fs-base -t localhost/fs-base:1.11.5 .
if [ "${1:-}" = 3248 ]; then
  "$E" build --format docker --target fs-base-3248 -t localhost/fs-base:1.11.5-3248 .
fi
