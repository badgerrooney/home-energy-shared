#!/bin/bash
# Run on your own computer: copy the committed code (never settings, secrets or data) to the Pi
# and install it.  PI=you@energy-pi.local deploy/pi/push.sh
# Asks for your Pi password: once per connection, and once for sudo.
set -euo pipefail
PI=${PI:?set PI, e.g. PI=you@energy-pi.local deploy/pi/push.sh}
cd "$(dirname "$0")/../.."
[ -z "$(git status --porcelain)" ] || { echo "commit your changes first"; exit 1; }
rev=$(git rev-parse --short HEAD)
# copy first (no sudo: sudo can't ask for a password while the code is streaming in)
git archive --format=tar HEAD | ssh "$PI" "cat > /tmp/home-energy.tar"
# then unpack and install in one interactive session, so sudo can ask for the password
ssh -t "$PI" "sudo mkdir -p /opt/home-energy && sudo tar -x -C /opt/home-energy -f /tmp/home-energy.tar && rm -f /tmp/home-energy.tar && echo $rev | sudo tee /opt/home-energy/REVISION >/dev/null && sudo bash /opt/home-energy/deploy/pi/install.sh"
