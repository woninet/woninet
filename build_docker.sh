#!/usr/bin/env bash
set -euo pipefail

if ! grep -Eq '^WONINET_PASSWORD=.{12,}' .env 2>/dev/null; then
    echo "Add WONINET_PASSWORD=<at least 12 characters> to .env first." >&2
    exit 1
fi

docker compose up -d --build

echo
echo "Woninet dashboard (this machine only): http://127.0.0.1:8080"
echo "User name: admin"
