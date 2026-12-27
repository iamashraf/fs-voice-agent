#!/bin/sh
# Build a shared base image. No argument: localhost/fs-base:1.11.5. Argument 3248: localhost/fs-base:1.11.5-3248.
# Pass --if-missing first to skip the build when that tag already exists.
# ENGINE=docker works too. Podman needs --format docker to keep the HEALTHCHECK.
set -eu
cd "$(dirname "$0")"
E=${ENGINE:-podman}
FMT=
[ "$E" = podman ] && FMT="--format docker"
IF_MISSING=
if [ "${1:-}" = --if-missing ]; then IF_MISSING=1; shift; fi
if [ "${1:-}" = 3248 ]; then TAG=1.11.5-3248; TARGET=fs-base-3248; else TAG=1.11.5; TARGET=fs-base; fi
if [ -n "$IF_MISSING" ] && "$E" image inspect "localhost/fs-base:$TAG" >/dev/null 2>&1; then exit 0; fi
"$E" build $FMT -f Containerfile --target "$TARGET" -t "localhost/fs-base:$TAG" .
