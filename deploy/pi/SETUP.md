# The "today" page on a Google Nest Hub, from a Raspberry Pi

A Raspberry Pi at home reads your battery and solar straight from the inverter over your home
network, shows a one-screen "today" page, and puts it on your Nest Hub whenever the Hub is idle.

- **No cloud calls.** The Pi talks to the inverter's Wi-Fi/LAN dongle directly, so the GivEnergy
  API's daily call limit is untouched.
- **Read-only.** The Pi can only *read* the inverter. The code has no way to change a setting.
- **Home network only.** The page is not reachable from the internet.
- Supported now: **GivEnergy** inverters. EcoFlow has no local connection (its readings come only
  from EcoFlow's cloud), so it isn't supported here.

The page shows solar now, battery %, what you're importing or exporting, what the house is using,
today's totals, today's cost so far, the current rates, and a banner when an Axle event is due
(if you use Axle).

You need: a Raspberry Pi 3 or newer (a Pi 1 or 2 is too slow to install the software), a microSD
card of 16–32 GB, the Pi's power supply (2.5 A for a Pi 3), and an Ethernet cable to your router
(more reliable than Wi-Fi for something that runs all the time).

---

## 1. Prepare the SD card (on your Mac or PC, about 15 minutes)

1. Install **Raspberry Pi Imager** from <https://www.raspberrypi.com/software/> and open it.
2. **Device**: your Pi model. **OS**: *Raspberry Pi OS (other)* → **Raspberry Pi OS Lite (64-bit)**.
   **Storage**: the microSD card.
3. Click **Next** → **Edit settings**:
   - **General**: hostname `energy-pi`; choose a **username and password** of your own (keep the
     password to yourself; nobody else needs it); time zone `Europe/London`, keyboard `gb`. Leave
     Wi-Fi empty if you're using a cable.
   - **Services**: tick **Enable SSH** → *Use password authentication*.
4. **Save** → **Yes** → confirm. Writing takes 5–10 minutes.
5. Put the card in the Pi, plug the **Ethernet cable** into your router, then plug in the power.
   Wait about **3 minutes** for the first start.

## 2. Check you can reach the Pi

On your Mac open **Terminal** and type (use your own username):

```bash
ssh yourname@energy-pi.local
```

Answer `yes` to the first-time question and type your password. You'll see a prompt like
`yourname@energy-pi:~ $`. Type `exit` to leave.

If `energy-pi.local` isn't found, find the Pi's address in your router's app or web page (look for
a device called *energy-pi*) and use that instead, e.g. `ssh yourname@192.168.1.23`.

**Tip:** in your router, *reserve* (fix) the Pi's address, and the inverter dongle's, so they
never change.

## 3. Find the inverter dongle's address

In your router's list of connected devices, look for the GivEnergy dongle (often shown as
*WF…*, *ESP…* or an unnamed device made by *Espressif*). Note its address, e.g. `192.168.1.50`.
Reserve it in the router too.

## 4. Install the software (from your Mac)

In Terminal, in your `home-energy` folder:

```bash
PI=yourname@energy-pi.local deploy/pi/push.sh
```

It copies the code (never your settings or secrets) and installs it. You'll be asked for your
password (once or twice). The first install takes 10–20 minutes on a Pi 3.

## 5. Settings

Log in to the Pi (`ssh yourname@energy-pi.local`) and edit the settings file:

```bash
sudo nano /var/lib/home-energy/home/config.toml
```

Fill in the two marked lines:

```toml
[hub]
inverter_host = "192.168.1.50"       # the dongle's address from step 3
cast_device   = "Kitchen display"    # your Hub's name exactly as in the Google Home app
```

**More than one GivEnergy device** (e.g. an All-in-One plus a solar inverter, or a Gateway):
check what each one reports with `sudo hub probe <address>` (and `sudo hub probe <address> 0x11`
if it doesn't answer: All-in-Ones use device 0x11), then list them with their jobs instead of
`inverter_host`:

```toml
[[hub.devices]]
host  = "192.168.1.50"     # the All-in-One: grid meter and battery
device = 0x11
roles = ["grid", "battery"]

[[hub.devices]]
host  = "192.168.1.51"     # the solar inverter
roles = ["solar"]
```

Put these blocks **after** the `[hub]` section's own lines (`cast_device` and the rest), never
above them: every line below a `[[hub.devices]]` heading belongs to that device until the next
`[` heading, so a `cast_device` placed there is ignored and the page never casts.

A Gateway answers with zeros here and isn't needed. Also copy your tariff settings (`[tariff]`, `[tariff.fallback]`, any `import_overrides`) and
`[battery] capacity_kwh` from your own `config.toml`, so the costs and rates are yours.
Save with **Ctrl-O**, **Enter**, then **Ctrl-X**.

Optional, in the secrets file (`sudo nano /var/lib/home-energy/home/.env`):
- **Axle banner**: `AXLE_TOKEN=…`, plus `[vpp] provider = "axle"` in `config.toml`.
- **Octopus rates** straight from your account (instead of the ones in config):
  `OCTOPUS_API_KEY`, `OCTOPUS_ACCOUNT`, `IMPORT_MPAN`, `EXPORT_MPAN`.

Type these in yourself; they're never needed anywhere else. Then restart:

```bash
sudo systemctl restart home-energy-hub
```

## 6. Check it works

On the Pi:

```bash
sudo hub read
```

You should see your battery %, solar and grid figures. If it says *no answer from the inverter*,
check `inverter_host`, and that the dongle is on the same network.

Find the Hub's exact name:

```bash
sudo hub devices
```

With more than one GivEnergy device, `sudo hub probe <address>` shows what one device reports.

Then on your Mac or phone (on the home Wi-Fi) open `http://energy-pi.local:8080/`: that's the page
the Hub will show. Within about three minutes of the Hub being idle, the page appears on it.

## Everyday use

- **"Hey Google"** works as normal. When the Hub goes back to idle, the page returns after about
  two minutes (`recast_after_idle_s`).
- If you cast music or video to the Hub, the page **won't** take over while that is playing.
- **Quiet hours** (22:30–07:00 by default, `quiet_start` / `quiet_end`): the page is taken off the
  Hub and not put back until morning.
- **Pause** casting: `sudo -u homeenergy touch /var/lib/home-energy/home/data/hub/cast.off`
  (delete the file to resume).
- **Logs**: `journalctl -u home-energy-hub -u home-energy-hub-cast --since today`
- **Update** the software later: run step 4 again.

## Notes

- The costs are built up reading by reading from the inverter's own meter, at the rate of each
  half-hour. They don't include the standing charge, and the first day starts from when the Pi
  started (shown as "since HH:MM").
- Battery charge/discharge totals for today come from registers that differ between some GivEnergy
  models; if they look wrong on yours, the rest of the page is unaffected.

## Adding Pi-hole later (safe DNS / ad blocking)

Pi-hole runs happily alongside this on a Pi 3. It uses ports 53 and 80; this page uses 8080, so
they don't clash. On the Pi:

```bash
curl -sSL https://install.pi-hole.net | bash
```

Follow its prompts, then set your router's DNS server to the Pi's (reserved) address. See
<https://docs.pi-hole.net/> for details.
