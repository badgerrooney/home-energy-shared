"""python -m home_energy.web set-password | serve [--port N]   (default: [web] port in config)"""
from __future__ import annotations

import argparse
import getpass
import os
import secrets
import sys
from pathlib import Path

from ..config import INSTANCE, OUTPUT, load_config, load_secrets
from .auth import hash_password, new_totp_secret, provisioning_uri


def _update_env(path: Path, values: dict) -> None:
    """Set KEY=value lines in .env in place, keeping everything else and the file's permissions."""
    lines = path.read_text().splitlines() if path.exists() else []
    seen = set()
    for i, line in enumerate(lines):
        key = line.split("=", 1)[0].strip()
        if key in values:
            lines[i] = f"{key}={values[key]}"
            seen.add(key)
    lines += [f"{k}={v}" for k, v in values.items() if k not in seen]
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    os.chmod(tmp, mode)
    tmp.replace(path)


def set_password() -> int:
    env = INSTANCE / ".env"
    current = load_secrets()
    user = input(f"Username [{current.get('WEB_USERNAME') or 'home'}]: ").strip() or current.get("WEB_USERNAME") or "home"
    pw = getpass.getpass("New password (12+ characters): ")
    if len(pw) < 12:
        print("Too short: use at least 12 characters.")
        return 1
    if pw != getpass.getpass("Repeat it: "):
        print("They didn't match. Nothing changed.")
        return 1
    values = {"WEB_USERNAME": user, "WEB_PASSWORD_HASH": hash_password(pw)}
    if not current.get("WEB_SECRET_KEY"):
        values["WEB_SECRET_KEY"] = secrets.token_urlsafe(48)
    want_totp = input("Also ask for an authenticator-app code? [y/N]: ").strip().lower() == "y"
    values["WEB_TOTP_SECRET"] = new_totp_secret() if want_totp else ""
    _update_env(env, values)
    print(f"Saved to {env}. Restart the site (on a server: systemctl restart home-energy-web@<household>).")
    if want_totp:
        print("\nAdd this to your authenticator app (scan it as a QR code, or type the secret):")
        print("  " + provisioning_uri(values["WEB_TOTP_SECRET"], user))
        print("  Secret: " + values["WEB_TOTP_SECRET"])
    return 0


def serve(port: int) -> int:
    from waitress import serve as waitress_serve
    from .app import create_app
    cfg = load_config()
    pub = (cfg.get("report") or {}).get("publish_dir")
    report = Path(pub) / "index.html" if pub else OUTPUT / "report.html"
    port = port or int((cfg.get("web") or {}).get("port", 5003))
    app = create_app(load_secrets(), report)
    # Only nginx on this machine talks to us; trust its forwarded headers and nobody else's.
    waitress_serve(app, host="127.0.0.1", port=port, threads=4, trusted_proxy="127.0.0.1",
                   trusted_proxy_headers={"x-forwarded-proto"}, clear_untrusted_proxy_headers=True)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m home_energy.web")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("set-password", help="set the sign-in password (and optional authenticator code)")
    s = sub.add_parser("serve", help="run the site on 127.0.0.1 (behind nginx)")
    s.add_argument("--port", type=int, default=None)
    a = ap.parse_args(argv)
    return set_password() if a.cmd == "set-password" else serve(a.port)


if __name__ == "__main__":
    sys.exit(main())
