# home-energy

Analysis and automation for a home with solar, a home battery and an Octopus Energy smart meter.
Three parts:

| Part | What it does | Runs |
|---|---|---|
| **Battery & tariff analysis** | Rebuilds the last 12 months half-hour by half-hour from your Octopus meter and your battery's data, replays the battery under different settings, and says what to change and what it is worth | on demand / monthly |
| **Roof turbine model** | Estimates what a small roof turbine would have earned against your real import/export, battery and tariffs | on demand |
| **VPP event guard** | On days with an evening Axle VPP export event, switches off the battery's forced export so it goes into the event full, then switches it back on | every 30 minutes (Axle + a battery that supports it) |
| **"Today" page for a Nest Hub** | A Raspberry Pi at home reads the inverter over your home network (no cloud calls, read-only), shows a one-screen page of today's power, totals, cost and rates, and casts it to a Google Nest Hub when it's idle | always on (GivEnergy; see `deploy/pi/SETUP.md`) |

Everything ends up in one self-contained HTML report (two tabs), a monthly check, and optionally a
monthly email and a password-protected report site.

## Supported batteries / inverters

Set `[inverter] provider` in your `config.toml`:

| Provider | Data | Forced-export control (for the guard) |
|---|---|---|
| `givenergy` | GivEnergy cloud API (needs GivEnergy Premium, bought directly or included with Axle VPP): half-hourly energy flows and battery readings, back to installation | yes (a configurable inverter setting) |
| `ecoflow` | EcoFlow Open API (PowerOcean, STREAM): current readings only, so a logger records them every 5 minutes; history starts when you start logging | no (the Open API has none for these) |
| `csv` | Any brand: half-hourly (or finer) CSV exports in `data/inverter/` | no |

Grid import and export always come from your Octopus meter. Adding a brand means one file in
`home_energy/inverters/` implementing `Inverter` (see `inverters/__init__.py`).

## Settings, secrets and data: never in this repository

Each household has its own folder (the **instance**), outside the code:

```
<instance>/
  config.toml    your settings: only what differs from config.default.toml
  .env           your secrets (API keys, meter numbers, serials, location), mode 600
  cache/         API responses
  data/          your own files (Axle events, CSV exports, EcoFlow logs, guard state)
  output/        report.html, monthly_check.md, logs
```

On your own computer it's `instance/` in this folder (git-ignored). Set `HOME_ENERGY_DIR` to use
another folder; on a server each household is `/var/lib/home-energy/<name>`.
`config.default.toml` documents every setting with generic values.

## Setup (your own computer)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
mkdir -p instance && cp .env.example instance/.env && chmod 600 instance/.env   # fill it in
cp config.default.toml instance/config.toml     # then trim to what you change
```

Python 3.11+ (3.9/3.10 work with `pip install tomli`).

## Use

```bash
.venv/bin/python -m home_energy probe                     # yesterday from each source, parsed fields
.venv/bin/python -m home_energy run                        # fetch what's missing, rebuild everything
.venv/bin/python -m home_energy run --no-fetch             # rebuild from the cache only
.venv/bin/python scripts/monthly_check.py                  # findings and actions
.venv/bin/python scripts/axle_guard.py                     # one pass of the guard
.venv/bin/python -m home_energy.inverters.ecoflow probe    # EcoFlow: check keys and signs
.venv/bin/python -m unittest discover -s tests             # tests (no secrets, no API calls)
```

Running it for several households on one server: `deploy/SETUP.md`.
The Nest Hub "today" page on a Raspberry Pi: `deploy/pi/SETUP.md`.

## Layout

```
home_energy/          the package
  config.py           config.default.toml + <instance>/config.toml, <instance>/.env
  http.py             HTTP with caching; errors never include URLs (they contain MPANs/serials)
  octopus.py          consumption, tariffs, standing charges
  inverters/          battery/inverter plug-ins: givenergy, ecoflow, csv_import
  givenergy.py, gedata.py   GivEnergy client (call budget) and fetch planning
  weather.py          Open-Meteo wind and sunlight
  battery.py          battery strategies, hindsight optimiser, VPP events
  model.py, pipeline.py     roof turbine model
  report.py, mail_html.py   the HTML report and monthly email
  web/                the sign-in site for the report
  axle.py             Axle VPP: the next announced event
  hub/                the Nest Hub "today" page: local GivEnergy reads, page server, caster
scripts/              axle_guard.py, monthly_check.py, monthly_run.sh
deploy/               server install, per-household systemd units, nginx template; pi/ for the Hub page
tests/
```

## Things worth knowing before changing the data code

- **The GivEnergy API needs GivEnergy Premium**, either paid for directly or included with an Axle
  VPP subscription. **Premium through Axle is limited to 48 API calls a day** (resets at midnight UK
  time); Premium bought directly doesn't have that limit, so raise `[givenergy] daily_call_limit`.
  Every call is logged in `cache/givenergy/_calls.json`; fetching stops on 401/403, 429, two failures
  in a row, or the budget in `[givenergy]`. Prefer `--no-fetch` while developing.
- **GivEnergy energy flows** return at most 1000 half-hours per request (HTTP 422 otherwise) and
  `end_time` is exclusive, so they are fetched in half-months.
- **Some inverters' home-load figure leaves out an EV charger.** Load is taken from the meter
  balance: import − export + solar + battery discharge − battery charge.
- **Battery level between measured readings is rebuilt from flows** and drifts over weeks. Savings
  never depend on it.
- **Some Octopus tariffs have no published unit rates.** Put rates from your bills in
  `[[tariff.import_overrides]]`.
- **Local time must stay time-zone aware** (see `tests/test_timezone.py`).
- **EcoFlow's PowerOcean sign convention is undocumented.** Check with `probe` and set
  `[ecoflow] grid_positive` / `battery_positive` if needed.
- **Axle's Home Assistant token gives the next event only**; past events (for the report) are
  pasted from the Axle app into `data/axle_events.csv` (`date,start,end,earned_gbp`).

## VPP guard safety

Starts in `dry_run = true` (logs and notifies, writes nothing). Changes one setting only, and only
if it was on; saves the original, reads back every write, restores after the event, retries a
failed restore, caps its own API calls per day, and stops completely if `data/axle_guard.off`
exists. Logged to `output/axle_guard.log`.
