#!/bin/bash
# Run on the Pi with sudo, after deploy/pi/push.sh has copied the code to /opt/home-energy.
# Installs the Python packages and the services. Safe to run again; never touches your settings.
set -euo pipefail
APP=/opt/home-energy
HOME_DIR=/var/lib/home-energy/home

apt-get install -y -qq python3-venv >/dev/null
id homeenergy >/dev/null 2>&1 || useradd --system --home-dir /var/lib/home-energy --shell /usr/sbin/nologin homeenergy
mkdir -p "$HOME_DIR"/data "$HOME_DIR"/cache "$HOME_DIR"/output
if [ ! -f "$HOME_DIR/config.toml" ]; then
    install -m 640 "$APP/deploy/pi/config.example.toml" "$HOME_DIR/config.toml"
    echo "created $HOME_DIR/config.toml: edit it (sudo nano $HOME_DIR/config.toml)"
fi
[ -f "$HOME_DIR/.env" ] || install -m 600 /dev/null "$HOME_DIR/.env"
chown -R homeenergy:homeenergy /var/lib/home-energy
chmod 750 /var/lib/home-energy "$HOME_DIR"
chown -R root:homeenergy "$APP" && chmod -R g+rX,o-rwx "$APP"

[ -x "$APP/.venv/bin/python" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install --quiet --upgrade pip
"$APP/.venv/bin/pip" install --quiet -r "$APP/requirements-pi.txt"
chown -R root:homeenergy "$APP/.venv" && chmod -R g+rX "$APP/.venv"

# `sudo hub read`, `sudo hub probe <address>`, `sudo hub devices`: run as the service user
cat > /usr/local/bin/hub <<'SH'
#!/bin/bash
cd /opt/home-energy && exec sudo -u homeenergy env PYTHONWARNINGS=ignore HOME_ENERGY_DIR=/var/lib/home-energy/home HOME=/var/lib/home-energy/home .venv/bin/python -m home_energy.hub "$@"
SH
chmod 755 /usr/local/bin/hub

install -m 644 "$APP"/deploy/pi/home-energy-hub.service "$APP"/deploy/pi/home-energy-hub-cast.service \
    "$APP"/deploy/pi/home-energy-hub-cast.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now home-energy-hub.service home-energy-hub-cast.timer
systemctl restart home-energy-hub.service
echo "installed. Page: http://$(hostname -I | awk '{print $1}'):8080/  (port as in config.toml)"
