#!/bin/sh
# Pull-based continuous deployment: run from a timer on the server. It pulls the images CI published
# and restarts only what changed, so GitHub never needs access to the home network.
set -eu
cd "$(dirname "$0")"
docker compose pull -q api worker
docker compose up -d --wait --wait-timeout 180
