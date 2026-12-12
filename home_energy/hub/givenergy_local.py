"""GivEnergy inverter, read on the home network through its Wi-Fi/LAN dongle (no cloud calls).

The dongle speaks Modbus wrapped in GivEnergy's "transparent" frame on TCP port 8899. This module
builds READ requests only (input or holding registers): there is no code here that can write a
register, so it can never change an inverter setting.

Frame (all big-endian), as documented by the open-source givenergy-modbus library:
  59 59 | 00 01 | length | 01 | 02 | adapter serial (10, ignored) | 00..08 (8) |
  device | function 3/4 | base register | count | CRC-16/MODBUS over device..count, low byte first
Response: same header, padding, device, function, inverter serial (10), base, count,
  count x uint16 values, CRC over device..values. Error responses set bit 0x80 on the function.

Device 0x32 is used, as recommended for frequent polling (0x11 answers are forwarded to the cloud).
Registers (input registers 0-59): see FIELDS below. Signs: grid + export, battery + discharge.
"""
from __future__ import annotations

import socket
import struct
import time

from . import Reading, Source, SourceError

READ_FUNCTIONS = (3, 4)            # read holding, read input: the only functions this code builds
ADAPTER = b"AB1234G567"
PADDING = 0x08
MAX_COUNT = 60


def crc16(data: bytes) -> int:
    c = 0xFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    return c


def _crc_bytes(data: bytes) -> bytes:
    c = crc16(data)
    return bytes([c & 0xFF, c >> 8])


def read_request(device: int, function: int, base: int, count: int) -> bytes:
    """The bytes of one read request. Refuses anything that isn't a read."""
    if function not in READ_FUNCTIONS:
        raise ValueError("only read requests (function 3 or 4) can be built")
    if not 1 <= count <= MAX_COUNT or not 0 <= base <= 0xFFFF or not 0 <= device <= 0xFF:
        raise ValueError("bad register range")
    inner = struct.pack(">BBHH", device, function, base, count)
    payload = ADAPTER + struct.pack(">Q", PADDING) + inner + _crc_bytes(inner)
    return struct.pack(">HHHBB", 0x5959, 1, len(payload) + 2, 1, 2) + payload


def parse_frames(buf: bytes) -> tuple[list[bytes], bytes]:
    """Split a byte stream into whole frames; returns (frames, leftover)."""
    frames = []
    while True:
        i = buf.find(b"\x59\x59\x00\x01")
        if i < 0:
            return frames, buf[-3:]
        buf = buf[i:]
        if len(buf) < 6:
            return frames, buf
        n = 6 + struct.unpack(">H", buf[4:6])[0]
        if n > 306:                       # not a real header: skip it
            buf = buf[1:]
            continue
        if len(buf) < n:
            return frames, buf
        frames.append(buf[:n])
        buf = buf[n:]


def parse_response(frame: bytes, function: int, base: int) -> list[int] | None:
    """Register values from a read response for (function, base); None if the frame is
    something else (e.g. the dongle's heartbeat); SourceError if it is an error or corrupt."""
    if len(frame) < 8 or frame[7] != 2 or len(frame) < 44:
        return None
    fc = frame[27]
    if fc & 0x7F != function:
        return None
    if fc & 0x80:
        raise SourceError(f"inverter returned an error for registers {base}+")
    if struct.unpack(">H", frame[38:40])[0] != base:
        return None
    count = struct.unpack(">H", frame[40:42])[0]
    if count > MAX_COUNT or len(frame) != 44 + 2 * count:
        raise SourceError("response length doesn't match its register count")
    if frame[-2:] != _crc_bytes(frame[26:-2]):
        raise SourceError("response failed its checksum")
    return list(struct.unpack(f">{count}H", frame[42:42 + 2 * count]))


def _s16(v: int) -> int:
    return v - 0x10000 if v & 0x8000 else v


def reading_from_registers(ir: list[int]) -> Reading:
    """Input registers 0-59 -> Reading (register numbers from the givenergy-modbus library)."""
    if len(ir) < 60:
        raise SourceError("too few registers")
    soc = ir[59]
    if soc > 100:
        raise SourceError(f"implausible battery level {soc}")
    return Reading(
        soc_pct=float(soc),
        solar_w=float(ir[18] + ir[20]),                 # PV1 + PV2 power
        grid_w=float(_s16(ir[30])),                     # meter clamp: + export, - import
        battery_w=float(_s16(ir[52])),                  # + discharge, - charge
        load_w=float(ir[42]),                           # home demand
        solar_today_kwh=(ir[17] + ir[19]) / 10,
        import_today_kwh=ir[26] / 10,
        export_today_kwh=ir[25] / 10,
        battery_charge_today_kwh=ir[36] / 10,
        battery_discharge_today_kwh=ir[37] / 10,
        extra={"status": ir[0], "battery_temp_c": _s16(ir[56]) / 10,
               "has_battery": ir[50] > 1000},            # battery voltage above 10 V
    )


ROLES = ("grid", "battery", "solar")


class GivEnergyLocal(Source):
    """One or more GivEnergy devices on the network, each giving some of the readings:
         grid     the meter clamp: grid power, import/export today (first such device is used)
         battery  battery power and %, charge/discharge today (added up; % averaged)
         solar    solar power and today's solar (added up)
    Set them with [[hub.devices]] (host, device, roles); or inverter_host = "a, b" for the simple
    case: the first device does everything, the others add solar and battery."""
    name = "givenergy-local"

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        h = cfg["hub"]
        self.port = int(h.get("inverter_port", 8899))
        self.device = int(h.get("inverter_device", 0x32))
        self.timeout = float(h.get("timeout_s", 10))
        devs = h.get("devices") or []
        if not devs:
            hosts = h.get("inverter_host") or ""
            hosts = [x.strip() for x in (hosts.split(",") if isinstance(hosts, str) else hosts) if x.strip()]
            devs = [{"host": x, "roles": list(ROLES) if i == 0 else ["battery", "solar"]} for i, x in enumerate(hosts)]
        self.devices = [{"host": d["host"], "device": int(d.get("device", self.device)),
                         "roles": [r for r in d.get("roles", ROLES) if r in ROLES]} for d in devs]
        self.host = self.devices[0]["host"] if self.devices else ""

    def read_registers(self, function: int, base: int, count: int, host: str | None = None,
                       device: int | None = None) -> list[int]:
        host = host or self.host
        if not host:
            raise SourceError("set [hub] inverter_host to the inverter dongle's address on your network")
        req = read_request(self.device if device is None else device, function, base, count)
        deadline = time.monotonic() + self.timeout
        try:
            with socket.create_connection((host, self.port), timeout=self.timeout) as s:
                s.sendall(req)
                buf = b""
                while time.monotonic() < deadline:
                    s.settimeout(max(0.1, deadline - time.monotonic()))
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    frames, buf = parse_frames(buf + chunk)
                    for f in frames:
                        vals = parse_response(f, function, base)
                        if vals is not None:
                            return vals
        except socket.timeout as e:
            raise SourceError(f"no reply from {host} as device {req[26]:#04x} (try another device address)") from e
        except OSError as e:
            raise SourceError(f"no answer from {host}:{self.port} ({type(e).__name__})") from e
        raise SourceError(f"no reply from {host} as device {req[26]:#04x} in {self.timeout:.0f} s")

    def read(self) -> Reading:
        if not self.devices:
            self.read_registers(4, 0, 60)      # raises the "set inverter_host" message
        parts = []
        for d in self.devices:
            for attempt in (1, 2):              # devices sometimes miss a request: try once more
                try:
                    ir = self.read_registers(4, 0, 60, d["host"], d["device"])
                    break
                except SourceError:
                    if attempt == 2:
                        raise
                    time.sleep(2)
            parts.append((reading_from_registers(ir), d["roles"]))
        return combine(parts)


def combine(parts) -> Reading:
    """Readings from several devices -> one, by role (see GivEnergyLocal). `parts` is a list of
    (Reading, roles), or of Readings (first: all roles; others: battery and solar)."""
    parts = [p if isinstance(p, tuple) else (p, list(ROLES) if i == 0 else ["battery", "solar"])
             for i, p in enumerate(parts)]
    if len(parts) == 1 and set(parts[0][1]) == set(ROLES):
        return parts[0][0]
    grid = next((r for r, roles in parts if "grid" in roles), parts[0][0])
    bats = [r for r, roles in parts if "battery" in roles and r.extra.get("has_battery", True)]
    sols = [r for r, roles in parts if "solar" in roles]
    tot = lambda rs, k: sum(getattr(r, k) or 0 for r in rs)
    solar_w, battery_w = tot(sols, "solar_w"), tot(bats, "battery_w")
    return Reading(
        soc_pct=round(sum(r.soc_pct for r in bats) / len(bats), 1) if bats else 0.0,
        solar_w=solar_w, grid_w=grid.grid_w, battery_w=battery_w,
        load_w=max(0.0, solar_w + battery_w - grid.grid_w),   # energy balance across the devices
        solar_today_kwh=round(tot(sols, "solar_today_kwh"), 1),
        import_today_kwh=grid.import_today_kwh, export_today_kwh=grid.export_today_kwh,
        battery_charge_today_kwh=round(tot(bats, "battery_charge_today_kwh"), 1),
        battery_discharge_today_kwh=round(tot(bats, "battery_discharge_today_kwh"), 1),
        extra={"devices": len(parts), "soc_each": [r.soc_pct for r in bats]})
