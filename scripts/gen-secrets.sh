#!/usr/bin/env bash
# Fills the empty secrets in .env with freshly generated values.
# Creates .env from .env.example when missing. Existing values are never overwritten
# (rotating COMMAND_SIGNING_KEY would break every paired agent). Values are never printed.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${1:-$ROOT/.env}"
EXAMPLE="$ROOT/.env.example"

rand_bytes() { head -c "$1" /dev/urandom; }
b64url() { base64 | tr -d '\n=' | tr '+/' '-_'; }
hex() { rand_bytes "$1" | od -An -vtx1 | tr -d ' \n'; }

p256_scalar() {
  # Any 32 bytes with a first byte below 0xff and not all zero are below the P-256 order.
  local tmp
  tmp="$(mktemp)"
  while true; do
    rand_bytes 32 > "$tmp"
    local first
    first="$(head -c 1 "$tmp" | od -An -tu1 | tr -d ' ')"
    if [ "$first" -lt 255 ] && [ -n "$(tr -d '\0' < "$tmp" | head -c 1)" ]; then
      b64url < "$tmp"
      rm -f "$tmp"
      return
    fi
  done
}

generate() {
  case "$1" in
    POSTGRES_PASSWORD) hex 24 ;;
    SECRET_KEY) rand_bytes 48 | b64url ;;
    COMMAND_SIGNING_KEY) rand_bytes 32 | b64url ;;
    VAPID_PRIVATE_KEY) p256_scalar ;;
    ALERTMANAGER_WEBHOOK_TOKEN | SIMULATOR_TOKEN) rand_bytes 32 | b64url ;;
    GRAFANA_ADMIN_PASSWORD) hex 16 ;;
  esac
}

KEYS="POSTGRES_PASSWORD SECRET_KEY COMMAND_SIGNING_KEY VAPID_PRIVATE_KEY ALERTMANAGER_WEBHOOK_TOKEN SIMULATOR_TOKEN GRAFANA_ADMIN_PASSWORD"

if [ ! -f "$ENV_FILE" ]; then
  cp "$EXAMPLE" "$ENV_FILE"
  echo "Created $ENV_FILE from .env.example"
fi
chmod 600 "$ENV_FILE" 2>/dev/null || true

filled=""
for key in $KEYS; do
  if grep -qE "^[[:space:]]*${key}[[:space:]]*=" "$ENV_FILE"; then
    current="$(grep -E "^[[:space:]]*${key}[[:space:]]*=" "$ENV_FILE" | head -n1 | cut -d= -f2- | tr -d '[:space:]')"
    [ -n "$current" ] && continue
    value="$(generate "$key")"
    tmp="$(mktemp)"
    awk -v k="$key" -v v="$value" 'BEGIN{done=0} {
      if (!done && $0 ~ "^[[:space:]]*" k "[[:space:]]*=") { print k "=" v; done=1 } else { print }
    }' "$ENV_FILE" > "$tmp"
    cat "$tmp" > "$ENV_FILE"
    rm -f "$tmp"
  else
    printf '%s=%s\n' "$key" "$(generate "$key")" >> "$ENV_FILE"
  fi
  filled="$filled $key"
done

if [ -n "$filled" ]; then
  echo "Generated:$filled"
else
  echo "All secrets already set; nothing changed."
fi
