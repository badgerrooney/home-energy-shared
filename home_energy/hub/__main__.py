"""python -m home_energy.hub read|probe <address>|serve|cast|devices (see home_energy/hub/__init__.py)."""
from __future__ import annotations

import json
import subprocess
import sys


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "help"
    if cmd == "read":
        from ..config import load_config
        from . import SourceError, get_source
        try:
            r = get_source(load_config()).read()
        except SourceError as e:
            print(f"no reading: {e}")
            return 1
        print(json.dumps(r.as_dict(), indent=1))
        return 0
    if cmd == "probe":
        # one device, by address: its reading and the raw input registers 0-59 (read-only)
        from ..config import load_config
        from . import SourceError
        from .givenergy_local import GivEnergyLocal, reading_from_registers
        if len(argv) < 2:
            print("usage: python -m home_energy.hub probe <address> [device, e.g. 0x11] [port]")
            return 2
        cfg = load_config()
        if len(argv) > 2:                       # optional device address, e.g. 0x11
            cfg["hub"]["inverter_device"] = int(argv[2], 0)
        if len(argv) > 3:                       # optional port
            cfg["hub"]["inverter_port"] = int(argv[3])
        src = GivEnergyLocal(cfg)
        print(f"asking {argv[1]}:{src.port} as device {src.device:#04x}")
        try:
            ir = src.read_registers(4, 0, 60, argv[1], src.device)
        except SourceError as e:
            print(f"no reading: {e}")
            return 1
        print("registers 0-59:", ir)
        try:
            print(json.dumps(reading_from_registers(ir).as_dict(), indent=1))
        except SourceError as e:
            print(f"(not an inverter layout: {e})")
        return 0
    if cmd == "serve":
        from .server import serve
        serve()
        return 0
    if cmd == "cast":
        from .cast import check_once
        check_once()
        return 0
    if cmd == "devices":
        from pathlib import Path
        exe = Path(sys.executable).with_name("catt")
        return subprocess.run([str(exe) if exe.exists() else "catt", "scan"]).returncode
    print(__doc__)
    return 0 if cmd == "help" else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
