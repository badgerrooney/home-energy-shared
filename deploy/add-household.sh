#!/bin/bash
# Run on the server as root:  deploy/add-household.sh NAME [DOMAIN PORT]
# Creates /var/lib/home-energy/NAME (settings, secrets, data) and, with DOMAIN and PORT, an nginx
# site file for its report (installed, not enabled). Nothing is started: see deploy/SETUP.md.
set -euo pipefail
NAME=${1:?usage: add-household.sh NAME [DOMAIN PORT]}
DOMAIN=${2:-}
PORT=${3:-}
[[ "$NAME" =~ ^[a-z0-9-]+$ ]] || { echo "NAME: lower-case letters, digits and - only"; exit 1; }
APP=/opt/home-energy
DIR=/var/lib/home-energy/$NAME

mkdir -p "$DIR"/{cache,data,output}
if [ ! -f "$DIR/config.toml" ]; then
    cat > "$DIR/config.toml" <<CFG
# Settings for this household. Anything not set here comes from $APP/config.default.toml,
# which lists every setting with notes. Copy across only what differs.

[inverter]
provider = "givenergy"     # givenergy | ecoflow | csv

[vpp]
provider = "none"          # axle | none

[web]
port = ${PORT:-5003}

[report]
url = "${DOMAIN:+https://$DOMAIN/}"
CFG
fi
[ -f "$DIR/.env" ] || install -m 600 "$APP/.env.example" "$DIR/.env"
chown -R homeenergy:homeenergy "$DIR"
chmod 700 "$DIR"; chmod 600 "$DIR/.env"

if [ -n "$DOMAIN" ] && [ -n "$PORT" ]; then
    sed -e "s/__NAME__/$NAME/g" -e "s/__DOMAIN__/$DOMAIN/g" -e "s/__PORT__/$PORT/g" \
        "$APP/deploy/nginx/site.conf.template" > "/etc/nginx/sites-available/home-energy-$NAME"
    echo "nginx site written: /etc/nginx/sites-available/home-energy-$NAME (not enabled)"
fi
cat <<MSG
Household '$NAME' is in $DIR.
Next: fill in $DIR/.env and $DIR/config.toml, then follow 'Adding a household' in deploy/SETUP.md.
MSG
