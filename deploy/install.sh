#!/bin/bash
# Run on the server as root, after deploy/push.sh has copied the code to /opt/home-energy.
# Installs the shared code (venv, systemd template units, tests). Households are added with
# deploy/add-household.sh. Safe to run again; never touches any household's settings or data.
set -euo pipefail
APP=/opt/home-energy
HOMES=/var/lib/home-energy

id homeenergy >/dev/null 2>&1 || useradd --system --home-dir "$HOMES" --shell /usr/sbin/nologin homeenergy
mkdir -p "$HOMES"
chown -R root:homeenergy "$APP"
chmod -R g+rX,o-rwx "$APP"
chown homeenergy:homeenergy "$HOMES" && chmod 750 "$HOMES"

# Python environment (system Python 3.11+, for tomllib)
[ -x "$APP/.venv/bin/python" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install --quiet --upgrade pip
"$APP/.venv/bin/pip" install --quiet -r "$APP/requirements.txt"
chown -R root:homeenergy "$APP/.venv" && chmod -R g+rX "$APP/.venv"

install -m 644 "$APP"/deploy/systemd/home-energy-*@.service "$APP"/deploy/systemd/home-energy-*@.timer /etc/systemd/system/
systemctl daemon-reload

# restart running sign-in sites so they pick up the new code
for u in $(systemctl list-units --plain --no-legend 'home-energy-web@*.service' | awk '{print $1}'); do
    systemctl restart "$u"
done

echo "installed. Tests:"
sudo -u homeenergy bash -c "cd $APP && PYTHONWARNINGS=ignore HOME_ENERGY_DIR=\$(mktemp -d) .venv/bin/python -m unittest discover -s tests 2>&1 | grep -E '^Ran |^OK|FAILED'"
