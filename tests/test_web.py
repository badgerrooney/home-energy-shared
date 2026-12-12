"""The report site's sign-in: redirects, CSRF, lockout, authenticator codes, sessions."""
import hashlib
import re
import tempfile
import unittest
from pathlib import Path

if not hasattr(hashlib, "scrypt"):  # Apple's system Python 3.9 (LibreSSL) lacks it; the server and CI have it
    raise unittest.SkipTest("hashlib.scrypt not available on this Python")

from home_energy.web import app as webapp
from home_energy.web.auth import hash_password, new_totp_secret, totp_at, verify_password

PW = "correct horse battery staple"
HASH = hash_password(PW)


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def make(totp="", report=True):
    d = Path(tempfile.mkdtemp())
    rp = d / "index.html"
    if report:
        rp.write_text("<html><body><h1>Report</h1></body></html>")
    clock = Clock()
    app = webapp.create_app({"WEB_USERNAME": "home", "WEB_PASSWORD_HASH": HASH, "WEB_SECRET_KEY": "k" * 40,
                             "WEB_TOTP_SECRET": totp}, rp, clock=clock)
    app.testing = True
    return https_client(app), clock


def https_client(app):
    c = app.test_client()
    c.environ_base["wsgi.url_scheme"] = "https"   # the session cookie is Secure: only sent over HTTPS
    return c


def csrf(client, path="/login"):
    return re.search(r'name="csrf" value="([^"]+)"', client.get(path).get_data(as_text=True)).group(1)


def login(client, password=PW, user="home", nxt=None):
    data = {"csrf": csrf(client), "username": user, "password": password}
    if nxt:
        data["next"] = nxt
    return client.post("/login", data=data, headers={"CF-Connecting-IP": "203.0.113.5"})


class Auth(unittest.TestCase):
    def test_hash_roundtrip(self):
        self.assertTrue(verify_password(PW, HASH))
        self.assertFalse(verify_password("wrong", HASH))
        self.assertFalse(verify_password(PW, "not-a-hash"))


class SignIn(unittest.TestCase):
    def test_report_needs_sign_in(self):
        c, _ = make()
        r = c.get("/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])
        self.assertEqual(c.get("/healthz").status_code, 200)   # health check needs no sign-in

    def test_sign_in_shows_report_with_sign_out(self):
        c, _ = make()
        self.assertEqual(login(c).status_code, 302)
        body = c.get("/").get_data(as_text=True)
        self.assertIn("<h1>Report</h1>", body)
        self.assertIn("Sign out", body)

    def test_sign_out_goes_in_the_report_header_slot(self):
        c, _ = make()
        login(c)
        # the fake report has no slot, so the fixed fallback button is used
        self.assertIn('position:fixed', c.get("/").get_data(as_text=True))

    def test_sign_out_uses_slot_when_present(self):
        d = Path(tempfile.mkdtemp()); rp = d / "index.html"
        rp.write_text('<html><body><header><div class="acct"><!--SIGNOUT--></div></header></body></html>')
        app = webapp.create_app({"WEB_USERNAME": "home", "WEB_PASSWORD_HASH": HASH, "WEB_SECRET_KEY": "k" * 40}, rp)
        c = https_client(app)
        login(c)
        body = c.get("/").get_data(as_text=True)
        self.assertIn('<div class="acct"><form method="post" action="/logout">', body)
        self.assertIn('class="btn"', body)
        self.assertNotIn("position:fixed", body)

    def test_wrong_password_and_lockout(self):
        c, clock = make()
        for _ in range(6):
            self.assertEqual(login(c, "nope").status_code, 401)
        self.assertEqual(login(c).status_code, 429)            # locked, even with the right password
        clock.t += 16 * 60
        self.assertEqual(login(c).status_code, 302)            # lockout expires

    def test_wrong_username(self):
        c, _ = make()
        self.assertEqual(login(c, user="admin").status_code, 401)

    def test_csrf_required(self):
        c, _ = make()
        c.get("/login")
        r = c.post("/login", data={"csrf": "forged", "username": "home", "password": PW})
        self.assertEqual(r.status_code, 400)

    def test_no_open_redirect(self):
        for evil in ("https://evil.example/", "//evil.example/", "/\\evil.example"):
            c, _ = make()
            r = login(c, nxt=evil)
            self.assertEqual(r.headers["Location"], "/", evil)
        c, _ = make()
        self.assertEqual(login(c, nxt="/?tab=battery").headers["Location"], "/?tab=battery")

    def test_sign_out(self):
        c, _ = make()
        login(c)
        token = re.search(r'name="csrf" value="([^"]+)"', c.get("/").get_data(as_text=True)).group(1)
        c.post("/logout", data={"csrf": token})
        self.assertEqual(c.get("/").status_code, 302)

    def test_idle_and_absolute_expiry(self):
        c, clock = make()
        login(c)
        clock.t += 13 * 86400
        self.assertEqual(c.get("/").status_code, 200)          # used within 14 days: still signed in
        clock.t += 15 * 86400
        self.assertEqual(c.get("/").status_code, 302)          # idle > 14 days
        login(c)
        for _ in range(4):
            clock.t += 8 * 86400
            c.get("/")
        self.assertEqual(c.get("/").status_code, 302)          # 32 days > 30-day cap

    def test_report_not_published_yet(self):
        c, _ = make(report=False)
        login(c)
        self.assertIn("been published yet", c.get("/").get_data(as_text=True))


class AuthenticatorCode(unittest.TestCase):
    def test_code_required_and_not_replayable(self):
        secret = new_totp_secret()
        c, clock = make(totp=secret)
        r = login(c)
        self.assertIn("/login/code", r.headers["Location"])
        self.assertEqual(c.get("/").status_code, 302)          # password alone isn't enough
        tok = csrf(c, "/login/code")
        self.assertEqual(c.post("/login/code", data={"csrf": tok, "code": "000000"}).status_code, 401)
        code = totp_at(secret, int(clock.t // 30))
        self.assertEqual(c.post("/login/code", data={"csrf": tok, "code": code}).status_code, 302)
        self.assertEqual(c.get("/").status_code, 200)
        c2 = https_client(c.application)   # someone else, same code
        login(c2)
        self.assertEqual(c2.post("/login/code", data={"csrf": csrf(c2, "/login/code"), "code": code}).status_code, 401)


if __name__ == "__main__":
    unittest.main()
