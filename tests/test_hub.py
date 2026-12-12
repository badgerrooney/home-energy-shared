"""The Nest Hub "today" page: local GivEnergy reads, costs, rates, casting decisions, the server."""
import json
import socket
import struct
import tempfile
import threading
import unittest
import urllib.request
from datetime import date, time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pandas as pd

from home_energy.config import load_config
from home_energy.hub import Reading, SourceError, get_source
from home_energy.hub import cast, givenergy_local as gl, server
from home_energy.hub.rates import rate_at, today_rates
from home_energy.hub.today import Today


def response(function, base, values, device=0x32, error=False):
    """A dongle response frame, as the inverter would send it."""
    body = bytes([device, function | (0x80 if error else 0)]) + b"XX0000X000" + struct.pack(">HH", base, len(values))
    body += struct.pack(f">{len(values)}H", *values) if not error else b""
    body += gl._crc_bytes(body)
    payload = b"WF0000G000" + struct.pack(">Q", 0x8A) + body
    return struct.pack(">HHHBB", 0x5959, 1, len(payload) + 2, 1, 2) + payload


HEARTBEAT = struct.pack(">HHHBB", 0x5959, 1, 13, 1, 1) + b"WF0000G000" + b"\x01"


def registers(soc=55, pv1=1200, pv2=300, grid=-450, batt=-800, load=950):
    ir = [0] * 60
    ir[59], ir[18], ir[20], ir[42] = soc, pv1, pv2, load
    ir[30], ir[52] = grid & 0xFFFF, batt & 0xFFFF
    ir[17], ir[19], ir[26], ir[25], ir[36], ir[37] = 52, 13, 81, 24, 40, 33
    ir[50] = 5200                       # battery 52.00 V
    return ir


class Framing(unittest.TestCase):
    def test_request_matches_the_reference_check_value(self):
        # givenergy-modbus documents ReadHolding(device 0x11, base 0, count 60) -> check 0x474b
        req = gl.read_request(0x11, 3, 0, 60)
        self.assertEqual(req[-2:], bytes.fromhex("474b"))
        self.assertEqual(req[:8], bytes.fromhex("5959 0001 001c 01 02".replace(" ", "")))
        self.assertEqual(len(req), 34)
        self.assertEqual(req[18:26], b"\x00" * 7 + b"\x08")

    def test_only_reads_can_be_built(self):
        for fc in (6, 16, 0x10, 5, 15, 0):
            with self.assertRaises(ValueError):
                gl.read_request(0x32, fc, 0, 1)
        with self.assertRaises(ValueError):
            gl.read_request(0x32, 4, 0, 61)

    def test_parse_response_and_errors(self):
        ir = registers()
        self.assertEqual(gl.parse_response(response(4, 0, ir), 4, 0), ir)
        self.assertIsNone(gl.parse_response(response(4, 180, ir), 4, 0))   # another block
        self.assertIsNone(gl.parse_response(response(3, 0, ir), 4, 0))     # holding, not input
        self.assertIsNone(gl.parse_response(HEARTBEAT, 4, 0))
        bad = bytearray(response(4, 0, ir)); bad[50] ^= 1
        with self.assertRaises(SourceError):
            gl.parse_response(bytes(bad), 4, 0)
        with self.assertRaises(SourceError):
            gl.parse_response(response(4, 0, [], error=True), 4, 0)

    def test_stream_split_into_frames(self):
        stream = b"\x00junk" + HEARTBEAT + response(4, 0, registers())
        frames, rest = gl.parse_frames(stream[:40])
        self.assertEqual(frames, [HEARTBEAT])
        frames, rest = gl.parse_frames(rest + stream[40:])
        self.assertEqual(len(frames), 1)
        self.assertEqual(rest, b"")

    def test_registers_to_reading(self):
        r = gl.reading_from_registers(registers())
        self.assertEqual((r.soc_pct, r.solar_w, r.grid_w, r.battery_w, r.load_w), (55, 1500, -450, -800, 950))
        self.assertAlmostEqual(r.solar_today_kwh, 6.5)
        self.assertAlmostEqual(r.import_today_kwh, 8.1)
        self.assertAlmostEqual(r.export_today_kwh, 2.4)
        with self.assertRaises(SourceError):
            gl.reading_from_registers(registers(soc=250))


class FakeDongle:
    """A TCP server on localhost that answers like the dongle and records what it was sent."""

    def __init__(self, reply):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.got = b""
        self.reply = reply
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        c, _ = self.sock.accept()
        with c:
            self.got = c.recv(1024)
            for part in self.reply:
                c.sendall(part)

    def close(self):
        self.sock.close()


class LocalSource(unittest.TestCase):
    def cfg(self, port):
        cfg = load_config(Path(tempfile.mkdtemp()) / "none.toml")
        cfg["hub"].update(inverter_host="127.0.0.1", inverter_port=port, timeout_s=3)
        return cfg

    def test_reads_input_registers_over_tcp(self):
        resp = response(4, 0, registers())
        d = FakeDongle([HEARTBEAT, resp[:30], resp[30:]])
        try:
            r = get_source(self.cfg(d.port)).read()
        finally:
            d.close()
        self.assertEqual(r.soc_pct, 55)
        self.assertEqual(d.got[27], 4)            # read input registers, and nothing else
        self.assertEqual(d.got, gl.read_request(0x32, 4, 0, 60))

    def test_two_inverters_add_up(self):
        a = gl.reading_from_registers(registers(soc=60, pv1=1000, pv2=0, batt=-500))
        b = gl.reading_from_registers(registers(soc=40, pv1=200, pv2=0, batt=300, grid=999))
        r = gl.combine([a, b])
        self.assertEqual((r.soc_pct, r.solar_w, r.battery_w, r.grid_w), (50, 1200, -200, -450))
        self.assertAlmostEqual(r.solar_today_kwh, 13.0)
        self.assertEqual(r.import_today_kwh, a.import_today_kwh)

    def test_roles_all_in_one_plus_solar_inverter(self):
        aio = registers(soc=25, pv1=0, pv2=0, grid=2, batt=531, load=430)
        aio[17] = 24                                       # its own (duplicate) solar figure
        pv = registers(soc=0, pv1=900, pv2=100, grid=0, batt=0, load=0)
        pv[50] = 17                                        # no battery
        r = gl.combine([(gl.reading_from_registers(aio), ["grid", "battery"]),
                        (gl.reading_from_registers(pv), ["solar"])])
        self.assertEqual((r.soc_pct, r.solar_w, r.battery_w, r.grid_w, r.load_w), (25, 1000, 531, 2, 1529))
        self.assertAlmostEqual(r.solar_today_kwh, 6.5)     # the solar inverter's only
        self.assertAlmostEqual(r.import_today_kwh, 8.1)

    def test_devices_config_and_retry(self):
        resp = response(4, 0, registers(), device=0x11)
        d = FakeDongle([resp])
        try:
            cfg = self.cfg(d.port)
            cfg["hub"]["devices"] = [{"host": "127.0.0.1", "device": 0x11, "roles": ["grid", "battery", "solar"]}]
            r = get_source(cfg).read()
        finally:
            d.close()
        self.assertEqual(d.got, gl.read_request(0x11, 4, 0, 60))
        self.assertEqual(r.soc_pct, 55)

    def test_unreachable_inverter_is_a_source_error(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        with self.assertRaises(SourceError):
            get_source(self.cfg(port)).read()

    def test_ecoflow_is_explained(self):
        cfg = load_config(Path(tempfile.mkdtemp()) / "none.toml")
        cfg["hub"]["source"] = "ecoflow"
        with self.assertRaises(SystemExit) as e:
            get_source(cfg)
        self.assertIn("no local API", str(e.exception))


def reading(imp, exp, **k):
    base = dict(soc_pct=50, solar_w=0, grid_w=0, battery_w=0, load_w=0, solar_today_kwh=0,
                import_today_kwh=imp, export_today_kwh=exp)
    base.update(k)
    return Reading(**base)


class Costs(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "today.json"

    def t(self, s):
        return pd.Timestamp(s, tz="Europe/London")

    def test_first_run_starts_from_now_then_prices_each_kwh(self):
        t = Today(self.path)
        c = t.update(reading(5.0, 1.0), self.t("2026-12-12 10:00"), 30, 15)
        self.assertEqual((c["net_gbp"], c["since"]), (0, "10:00"))
        c = t.update(reading(6.0, 3.0), self.t("2026-12-12 10:30"), 30, 15)
        self.assertEqual((c["import_cost_gbp"], c["export_earned_gbp"], c["net_gbp"]), (0.30, 0.30, 0.0))
        c = Today(self.path).update(reading(7.0, 3.0), self.t("2026-12-12 23:40"), 7, 15)   # survives restart
        self.assertEqual(c["import_cost_gbp"], 0.37)

    def test_new_day_and_late_inverter_reset(self):
        t = Today(self.path)
        t.update(reading(9.0, 2.0), self.t("2026-12-12 23:50"), 7, 15)
        c = t.update(reading(9.2, 2.0), self.t("2026-12-13 00:01"), 7, 15)   # inverter not reset yet
        self.assertEqual((c["net_gbp"], c["since"]), (0, None))
        c = t.update(reading(0.3, 0.0), self.t("2026-12-13 00:05"), 7, 15)   # now it has
        self.assertAlmostEqual(c["import_cost_gbp"], 0.02)
        c = t.update(reading(1.3, 0.0), self.t("2026-12-13 01:00"), 7, 15)
        self.assertAlmostEqual(c["import_cost_gbp"], 0.09)


class Rates(unittest.TestCase):
    def cfg(self):
        cfg = load_config(Path(tempfile.mkdtemp()) / "none.toml")
        cfg["tariff"]["use_api_rates"] = False
        return cfg

    def test_fallback_and_next_change(self):
        cfg = self.cfg()
        r = today_rates(cfg, {}, date(2026, 12, 12))
        self.assertEqual(len(r), 48)
        now = rate_at(r, pd.Timestamp("2026-12-12 15:10", tz="Europe/London"))
        fb = cfg["tariff"]["fallback"]
        self.assertEqual((now["import_p"], now["export_p"], now["offpeak"]), (fb["import_peak"], fb["export_day"], False))
        self.assertEqual(now["next"]["at"], "16:00")
        night = rate_at(r, pd.Timestamp("2026-12-12 23:45", tz="Europe/London"))
        self.assertEqual((night["import_p"], night["offpeak"]), (fb["import_offpeak"], True))

    def test_bill_override_applies_today(self):
        cfg = self.cfg()
        cfg["tariff"]["import_overrides"] = [{"from": "2026-12-01", "to": "", "cheap": 6.6, "peak": 33.3}]
        r = today_rates(cfg, {}, date(2026, 12, 12))
        self.assertEqual(rate_at(r, pd.Timestamp("2026-12-12 12:00", tz="Europe/London"))["import_p"], 33.3)
        self.assertEqual(rate_at(r, pd.Timestamp("2026-12-12 02:00", tz="Europe/London"))["import_p"], 6.6)

    def test_dst_day_has_46_slots(self):
        self.assertEqual(len(today_rates(self.cfg(), {}, date(2027, 3, 28))), 46)


class Casting(unittest.TestCase):
    DASH = {"app_id": cast.DASHCAST, "display_name": "DashCast"}
    IDLE = {"app_id": None, "display_name": None}
    BACKDROP = {"app_id": "E8C28D3C", "display_name": "Backdrop"}
    SPOTIFY = {"app_id": "CC32E753", "display_name": "Spotify"}

    def test_quiet_hours(self):
        self.assertTrue(cast.in_quiet(time(23, 0), "22:30", "07:00"))
        self.assertTrue(cast.in_quiet(time(6, 59), "22:30", "07:00"))
        self.assertFalse(cast.in_quiet(time(7, 0), "22:30", "07:00"))
        self.assertFalse(cast.in_quiet(time(3, 0), "", ""))
        self.assertTrue(cast.in_quiet(time(13, 0), "12:00", "14:00"))

    def test_decisions(self):
        d = cast.decide
        self.assertEqual(d(self.IDLE, False, 300, 120), "cast")
        self.assertEqual(d(self.BACKDROP, False, 300, 120), "cast")
        self.assertEqual(d(self.BACKDROP, False, 30, 120), "leave")      # e.g. just after "Hey Google"
        self.assertEqual(d(self.SPOTIFY, False, 999, 120), "leave")      # someone else is casting
        self.assertEqual(d(self.DASH, False, 999, 120), "leave")         # already showing
        self.assertEqual(d(self.DASH, True, None, 120), "stop")          # quiet hours: take it off
        self.assertEqual(d(self.SPOTIFY, True, None, 120), "leave")
        self.assertEqual(d(None, False, None, 120), "leave")             # Hub not found

    def test_check_once_waits_for_idle_then_casts(self):
        tmp = Path(tempfile.mkdtemp())
        old = cast.STATE, cast.OFF
        cast.STATE, cast.OFF = tmp / "cast.json", tmp / "cast.off"
        try:
            cfg = load_config(tmp / "none.toml")
            cfg["hub"].update(cast_device="Kitchen display", cast_url="http://pi.example:8080/")
            ran = []
            run = lambda dev, *a: ran.append((dev, *a)) or 0
            t0 = pd.Timestamp("2026-12-12 12:00", tz="Europe/London")
            status = lambda dev: self.BACKDROP
            self.assertEqual(cast.check_once(cfg, status, run, t0), "leave")
            self.assertEqual(cast.check_once(cfg, status, run, t0 + pd.Timedelta("3min")), "cast")
            self.assertEqual(ran, [("Kitchen display", "cast_site", "http://pi.example:8080/")])
            # someone casts music: left alone, and the idle clock restarts afterwards
            self.assertEqual(cast.check_once(cfg, lambda d: self.SPOTIFY, run, t0 + pd.Timedelta("4min")), "leave")
            self.assertEqual(cast.check_once(cfg, status, run, t0 + pd.Timedelta("5min")), "leave")
            cast.OFF.touch()
            self.assertEqual(cast.check_once(cfg, status, run, t0 + pd.Timedelta("9min")), "leave")
            self.assertEqual(len(ran), 1)
        finally:
            cast.STATE, cast.OFF = old


class FakeSource:
    def __init__(self):
        self.fail = False

    def read(self):
        if self.fail:
            raise SourceError("no answer from the inverter")
        return gl.reading_from_registers(registers())


class Server(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.old = server.DATA
        server.DATA = self.tmp
        self.cfg = load_config(self.tmp / "none.toml")
        self.cfg["tariff"]["use_api_rates"] = False
        self.src = FakeSource()
        now = pd.Timestamp("2026-12-12 17:05", tz="Europe/London")
        self.hub = server.Hub(self.cfg, {}, source=self.src, clock=lambda: now)

    def tearDown(self):
        server.DATA = self.old

    def test_poll_makes_no_web_calls_without_axle(self):
        import requests
        orig = requests.Session.request
        requests.Session.request = lambda *a, **k: self.fail("no web calls expected")
        try:
            snap = self.hub.poll()
        finally:
            requests.Session.request = orig
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["reading"]["soc_pct"], 55)
        self.assertEqual(snap["rate"]["export_p"], self.cfg["tariff"]["fallback"]["export_peak"])
        self.assertIsNone(snap["axle"])

    def test_failure_keeps_last_reading_and_says_so(self):
        self.hub.poll()
        self.src.fail = True
        snap = self.hub.poll()
        self.assertFalse(snap["ok"])
        self.assertEqual(snap["reading"]["soc_pct"], 55)
        self.assertIn("inverter", snap["error"])

    def test_axle_banner(self):
        from home_energy import axle
        self.cfg["vpp"] = {"provider": "axle"}
        self.hub.secrets = {"AXLE_TOKEN": "x"}
        orig = axle.next_event
        tz = "Europe/London"
        axle.next_event = lambda tok, tz_: {"start": pd.Timestamp("2026-12-12 17:00", tz=tz).to_pydatetime(),
                                            "end": pd.Timestamp("2026-12-12 18:00", tz=tz).to_pydatetime(),
                                            "direction": "export"}
        try:
            a = self.hub.poll()["axle"]
        finally:
            axle.next_event = orig
        self.assertEqual((a["direction"], a["when"], a["start"], a["end"], a["now"]), ("export", "today", "17:00", "18:00", True))

    def test_http_page_and_data(self):
        self.hub.poll()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.handler_for(self.hub, server.PAGE.read_bytes()))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            page = urllib.request.urlopen(base + "/").read()
            data = json.loads(urllib.request.urlopen(base + "/data.json").read())
        finally:
            srv.shutdown(); srv.server_close()
        self.assertLess(len(page), 20000)
        self.assertNotIn(b"http://", page.replace(b'"http://"', b""))   # no external files
        self.assertNotIn(b"https://", page)
        self.assertEqual(data["reading"]["solar_w"], 1500)


if __name__ == "__main__":
    unittest.main()
