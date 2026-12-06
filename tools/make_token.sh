#!/bin/sh
# Creates the shared API token used by the gateway (and pasted into the Android app).
set -e
DEST=${1:-/etc/paxytts/token}
mkdir -p "$(dirname "$DEST")"
if command -v openssl >/dev/null 2>&1; then
  TOKEN=$(openssl rand -base64 32 | tr -d '/+=' | cut -c1-32)
else
  TOKEN=$(head -c 32 /dev/urandom | base64 | tr -d '/+=' | cut -c1-32)
fi
printf '%s\n' "$TOKEN" > "$DEST"
chmod 600 "$DEST"
echo "token written to $DEST"
echo "paste this into the app: $TOKEN"
