#!/bin/sh
# Create .env from .env.example and fill each blank secret with a random value, then write roster.json.
# Safe to re-run: an existing .env keeps every line it has; only a missing worker key is added.
# roster.json lists every worker service with the sha256 of its key (never the key). Only this script writes it.
set -eu
cd "$(dirname "$0")/.."
rand() { od -An -tx1 -N24 /dev/urandom | tr -d ' \n'; }
sha() { if command -v sha256sum >/dev/null 2>&1; then printf %s "$1" | sha256sum; else printf %s "$1" | shasum -a 256; fi | cut -d' ' -f1; }
umask 077
tmp=$(mktemp .env.XXXXXX)  # same dir, so mv is an atomic rename: a crash never leaves a partial .env
rtmp=$(mktemp roster.XXXXXX)
trap 'rm -f "$tmp" "$rtmp"' EXIT
added=0
if [ -f .env ]; then
  cp .env "$tmp"
  for name in FSVA_WORKER_KEY_FAKE FSVA_WORKER_KEY_REAL; do
    grep -q "^$name=." "$tmp" && continue
    grep -v "^$name=\$" "$tmp" > "$tmp.n" && mv "$tmp.n" "$tmp"  # drop a blank line, then add a key
    printf '%s=%s\n' "$name" "$(rand)" >> "$tmp"
    added=1
  done
  cmp -s .env "$tmp" && echo ".env exists, leaving it alone" || { mv "$tmp" .env; echo "added worker keys to .env"; }
else
  while IFS= read -r line; do
    case "$line" in
      FSVA_ESL_PASSWORD=|FSVA_ESL_KEY=|FSVA_DISPATCHER_KEY=|FSVA_WORKER_TOKEN=|FSVA_WORKER_KEY_FAKE=|FSVA_WORKER_KEY_REAL=)
        printf '%s%s\n' "$line" "$(rand)" >> "$tmp" ;;
      *) printf '%s\n' "$line" >> "$tmp" ;;
    esac
  done < .env.example
  mv "$tmp" .env
  echo "wrote .env (mode 600) with fresh secrets"
fi
value() { sed -n "s/^$1=//p" .env | head -n 1; }
fail() {
  echo "$1" >&2
  [ "$added" = 0 ] || echo "(missing worker keys were already added to .env before this check)" >&2
  exit 1
}
fake=$(value FSVA_WORKER_KEY_FAKE)
real=$(value FSVA_WORKER_KEY_REAL)
# Every secret: only A-Z a-z 0-9 . _ ~ - (a quote, space, CR or slash would be hashed but cut by compose or XML).
names="FSVA_ESL_PASSWORD FSVA_ESL_KEY FSVA_DISPATCHER_KEY FSVA_WORKER_TOKEN FSVA_WORKER_KEY_FAKE FSVA_WORKER_KEY_REAL"
for n in $names; do
  v=$(value "$n")
  case "$v" in *[!A-Za-z0-9._~-]*) fail "$n in .env has a character outside A-Z a-z 0-9 . _ ~ - (a quote, space, CRLF line end or slash)" ;; esac
done
for k in "$fake" "$real"; do
  [ "${#k}" -ge 32 ] || fail "worker keys in .env must be at least 32 characters"
done
# No two secrets may be equal: a worker key equal to the FreeSWITCH key would open both doors.
for a in $names; do
  va=$(value "$a")
  [ -n "$va" ] || continue
  for b in $names; do
    [ "$a" != "$b" ] || continue
    [ "$va" != "$(value "$b")" ] || fail "$a and $b in .env are equal: every secret needs its own value"
  done
done
printf '{"workers":[\n{"worker_id":"worker","key_sha256":"%s","address":"ws://worker:8765/earshot","agents":["support"],"max_capacity":64},\n{"worker_id":"worker-real","key_sha256":"%s","address":"ws://worker:8765/earshot","agents":["support"],"max_capacity":64}\n]}\n' \
  "$(sha "$fake")" "$(sha "$real")" > "$rtmp"
chmod 644 "$rtmp"  # hashes only; the dispatcher container reads it
mv "$rtmp" roster.json
echo "wrote roster.json (hashes only)"
