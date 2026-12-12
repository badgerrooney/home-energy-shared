"""The report site: a sign-in page in front of output report.html (served behind nginx + Cloudflare).

One user, configured in .env: WEB_USERNAME, WEB_PASSWORD_HASH, WEB_SECRET_KEY and, optionally,
WEB_TOTP_SECRET (then an authenticator code is asked for after the password).
Rules: CSRF tokens on every form, lockout after repeated failures,
same-site-only redirects, secure session cookies, codes that can't be replayed.
"""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, abort, redirect, render_template, request, session, url_for, Response

from .auth import verify_password, verify_totp

FAILURE_WINDOW = 15 * 60      # seconds over which failures are counted
FAILURE_LIMIT = 6             # failures before a lockout
LOCKOUT_SECONDS = 15 * 60
SESSION_DAYS = 30             # stay signed in this long
IDLE_DAYS = 14                # ...unless unused for this long


class Lockout:
    """Failed sign-ins per caller, in memory (one process)."""

    def __init__(self):
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def locked(self, who: str, now: float) -> bool:
        with self._lock:
            recent = [t for t in self._fails.get(who, []) if now - t < FAILURE_WINDOW]
            self._fails[who] = recent
            return len(recent) >= FAILURE_LIMIT and now - recent[-1] < LOCKOUT_SECONDS

    def fail(self, who: str, now: float) -> None:
        with self._lock:
            self._fails.setdefault(who, []).append(now)

    def clear(self, who: str) -> None:
        with self._lock:
            self._fails.pop(who, None)


def safe_next(value: str | None) -> str | None:
    """A ?next= target only if it is a plain path on this site (no open redirects)."""
    if not value or "\\" in value:
        return None
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or not parts.path.startswith("/") or parts.path.startswith("//"):
        return None
    return value


def create_app(secrets_: dict, report_path: Path, clock=time.time) -> Flask:
    for k in ("WEB_USERNAME", "WEB_PASSWORD_HASH", "WEB_SECRET_KEY"):
        if not secrets_.get(k):
            raise SystemExit(f"{k} is not set in .env: run  python -m home_energy.web set-password")
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secrets_["WEB_SECRET_KEY"],
        SESSION_COOKIE_NAME="home_energy_session",
        SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(days=SESSION_DAYS),
    )
    user, pw_hash = secrets_["WEB_USERNAME"], secrets_["WEB_PASSWORD_HASH"]
    totp = secrets_.get("WEB_TOTP_SECRET") or ""
    lockout = Lockout()
    last_totp = {"counter": None}

    def caller() -> str:
        # nginx only accepts Cloudflare, so CF-Connecting-IP can be trusted
        return (request.headers.get("CF-Connecting-IP") or request.remote_addr or "unknown").strip()

    def csrf() -> str:
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return session["csrf"]

    def check_csrf() -> None:
        sent, expected = request.form.get("csrf", ""), session.get("csrf", "")
        if not expected or not hmac.compare_digest(sent, expected):
            abort(400, "This form has expired. Go back and try again.")

    def signed_in() -> bool:
        now = clock()
        if session.get("user") != user:
            return False
        if now - session.get("since", 0) > SESSION_DAYS * 86400 or now - session.get("last", 0) > IDLE_DAYS * 86400:
            session.clear()
            return False
        session["last"] = now
        return True

    def start(username: str) -> None:
        session.clear()
        session.update(user=username, since=clock(), last=clock())
        session.permanent = True
        csrf()

    @app.after_request
    def headers(resp):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        return resp

    @app.get("/healthz")
    def healthz():
        return Response("ok", mimetype="text/plain")

    @app.get("/")
    def report():
        if not signed_in():
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        if not report_path.exists():
            return render_template("message.html", title="Report not ready",
                                   text="The report hasn't been published yet. It appears after the monthly run.")
        html = report_path.read_text(encoding="utf-8")
        form = (f'<form method="post" action="{url_for("logout")}">'
                f'<input type="hidden" name="csrf" value="{csrf()}">'
                '<button class="btn" type="submit">Sign out</button></form>')
        if "<!--SIGNOUT-->" in html:      # the report's header has a slot, styled like its other buttons
            html = html.replace("<!--SIGNOUT-->", form, 1)
        else:                             # older report: a fixed button with its own contrasting colours
            html = html.replace("</body>", form.replace(
                '<form ', '<form style="position:fixed;top:12px;right:12px;z-index:50;margin:0" ').replace(
                'class="btn"', 'style="font:14px system-ui,sans-serif;padding:8px 14px;border-radius:8px;border:1px solid #888;'
                'background:#fff;color:#111;cursor:pointer"') + "</body>", 1)
        return Response(html, mimetype="text/html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        nxt = safe_next(request.values.get("next")) or url_for("report")
        if request.method == "GET":
            if signed_in():
                return redirect(nxt)
            return render_template("login.html", csrf=csrf(), error=None, next=nxt)
        check_csrf()
        who, now = caller(), clock()
        if lockout.locked(who, now):
            return render_template("login.html", csrf=csrf(), next=nxt,
                                   error="Too many attempts. Try again in 15 minutes."), 429
        ok_user = hmac.compare_digest(request.form.get("username", "").strip(), user)
        ok_pw = verify_password(request.form.get("password", ""), pw_hash)  # always run: same timing either way
        if not (ok_user and ok_pw):
            lockout.fail(who, now)
            return render_template("login.html", csrf=csrf(), next=nxt, error="Wrong username or password."), 401
        if totp:
            session.clear()
            session.update(pending=user, pending_at=now, next=nxt)
            return redirect(url_for("login_code"))
        lockout.clear(who)
        start(user)
        return redirect(nxt)

    @app.route("/login/code", methods=["GET", "POST"])
    def login_code():
        if not totp or session.get("pending") != user or clock() - session.get("pending_at", 0) > 300:
            session.clear()
            return redirect(url_for("login"))
        if request.method == "GET":
            return render_template("login_code.html", csrf=csrf(), error=None)
        check_csrf()
        who, now = caller(), clock()
        if lockout.locked(who, now):
            return render_template("login_code.html", csrf=csrf(), error="Too many attempts. Try again in 15 minutes."), 429
        matched = verify_totp(request.form.get("code", ""), totp, now=now, last_counter=last_totp["counter"])
        if matched is None:
            lockout.fail(who, now)
            return render_template("login_code.html", csrf=csrf(), error="That code didn't work."), 401
        last_totp["counter"] = matched
        nxt = safe_next(session.get("next")) or url_for("report")
        lockout.clear(who)
        start(user)
        return redirect(nxt)

    @app.post("/logout")
    def logout():
        check_csrf()
        session.clear()
        return redirect(url_for("login"))

    return app
