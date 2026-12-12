# Running home-energy on a server, for one or more households

One copy of the code serves every household. Each household has its own folder, settings,
secrets, timers and (optionally) its own report site.

| Piece | Where |
|---|---|
| Code | `/opt/home-energy` (copied by `deploy/push.sh`; `REVISION` holds the commit) |
| Household | `/var/lib/home-energy/<name>/`: `config.toml`, `.env` (mode 600), `cache/`, `data/`, `output/` |
| System user | `homeenergy` (owns the household folders; reads the code) |
| VPP guard | `home-energy-guard@<name>.timer`, every 30 minutes (Axle households) |
| EcoFlow logger | `home-energy-ecoflow@<name>.timer`, every 5 minutes (EcoFlow households) |
| Monthly refresh + email | `home-energy-monthly@<name>.timer`, 01:00 UK time on the 2nd |
| Report site | `home-energy-web@<name>.service` on `127.0.0.1:<[web] port>`, behind nginx |
| Logs | `<household>/output/` and `journalctl -u 'home-energy-*@<name>*'` |

Tested on Ubuntu with Python 3.11+, nginx, and Cloudflare in front (origin certificate).

## Installing or updating the code

From your own computer, with the changes committed:

```bash
HOST=root@your-server deploy/push.sh
```

It copies the code, creates the `homeenergy` user and the venv, installs the systemd template
units, restarts running report sites and runs the tests. It never touches a household's folder.

## Adding a household

On the server, as root:

```bash
/opt/home-energy/deploy/add-household.sh NAME [DOMAIN PORT]
```

1. Fill in `/var/lib/home-energy/NAME/.env` (see `.env.example`) and `config.toml` (the provider,
   battery size and limits, tariff overrides; every setting is in `config.default.toml`).
   Give each household its own `[web] port`.
2. Check it: `cd /opt/home-energy && sudo -u homeenergy HOME_ENERGY_DIR=/var/lib/home-energy/NAME .venv/bin/python -m home_energy probe`
3. First full run (GivEnergy Premium via Axle allows 48 calls/day, so history can take a few days; rerun daily until done):
   `sudo -u homeenergy HOME_ENERGY_DIR=/var/lib/home-energy/NAME .venv/bin/python -m home_energy run`
4. Timers:
   - everyone: `systemctl enable --now home-energy-monthly@NAME.timer`
   - EcoFlow: `systemctl enable --now home-energy-ecoflow@NAME.timer`
   - Axle with a GivEnergy battery: `systemctl enable --now home-energy-guard@NAME.timer`
     (starts in dry run; set `[axle_guard] dry_run = false` once its log looks right)
5. Report site (optional):
   - DNS: a proxied Cloudflare record for DOMAIN → this server.
   - Password: `sudo -u homeenergy HOME_ENERGY_DIR=/var/lib/home-energy/NAME /opt/home-energy/.venv/bin/python -m home_energy.web set-password`
   - `systemctl enable --now home-energy-web@NAME`
   - Enable the nginx file that `add-household.sh` wrote. If the server has no HTTPS default
     site, nginx uses the first enabled site alphabetically for unknown names, so pick a link name
     that sorts after your main site: `ln -s /etc/nginx/sites-available/home-energy-NAME /etc/nginx/sites-enabled/zz-home-energy-NAME && nginx -t && systemctl reload nginx`
   - Set `[report] url` so the email links to it.

## Stopping

One household: `systemctl disable --now 'home-energy-*@NAME.timer' home-energy-web@NAME`.
Guard only: `touch /var/lib/home-energy/NAME/data/axle_guard.off`.
