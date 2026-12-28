#!/usr/bin/env bash
set -euo pipefail

docker compose build

if [ ! -f data/auth.db ]; then
    echo "Create the password for the dashboard user 'admin' (at least 15 characters)."
    docker compose run --rm woninet --config /data/config.json --set-password
fi

docker compose up -d

echo
echo "Woninet dashboard (this machine only): http://127.0.0.1:8080"
echo "User name: admin"
