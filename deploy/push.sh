#!/bin/bash
# Run on your own computer: copy the committed code (never settings, secrets or data) to the server
# and install it.  HOST=root@your-server deploy/push.sh
set -euo pipefail
HOST=${HOST:?set HOST, e.g. HOST=root@your-server deploy/push.sh}
cd "$(dirname "$0")/.."
[ -z "$(git status --porcelain)" ] || { echo "commit your changes first"; exit 1; }
rev=$(git rev-parse --short HEAD)
git archive --format=tar HEAD | ssh "$HOST" "mkdir -p /opt/home-energy && tar -x -C /opt/home-energy && echo $rev > /opt/home-energy/REVISION"
ssh "$HOST" 'bash /opt/home-energy/deploy/install.sh'
