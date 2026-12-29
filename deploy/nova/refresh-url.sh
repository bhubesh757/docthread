#!/bin/sh
# Run from your computer after the server or tunnel restarts: a quick tunnel gets a new address each time.
#   deploy/nova/refresh-url.sh user@server
set -eu
url=$(ssh "$1" 'cd ~/docthread/deploy/nova && docker compose logs tunnel' | grep -oE "https://[a-z0-9-]+\.trycloudflare\.com" | tail -1)
[ -n "$url" ] || { echo "no tunnel address found" >&2; exit 1; }
gh variable set DOCTHREAD_API_URL -b "$url"
gh workflow run pages
echo "$url"
