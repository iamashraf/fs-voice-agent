#!/bin/sh
# Create .env from .env.example and fill each blank secret with a random value.
# Safe to re-run: an existing .env is left alone.
set -eu
cd "$(dirname "$0")/.."
if [ -f .env ]; then
  echo ".env exists, leaving it alone"
  exit 0
fi
rand() { od -An -tx1 -N24 /dev/urandom | tr -d ' \n'; }
umask 077
tmp=$(mktemp .env.XXXXXX)  # same dir, so mv is an atomic rename: a crash never leaves a partial .env
trap 'rm -f "$tmp"' EXIT
while IFS= read -r line; do
  case "$line" in
    FSVA_ESL_PASSWORD=|FSVA_ESL_KEY=|FSVA_DISPATCHER_KEY=|FSVA_WORKER_TOKEN=) printf '%s%s\n' "$line" "$(rand)" >> "$tmp" ;;
    *) printf '%s\n' "$line" >> "$tmp" ;;
  esac
done < .env.example
mv "$tmp" .env
echo "wrote .env (mode 600) with fresh secrets"
