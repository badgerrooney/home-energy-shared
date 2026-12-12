"""Email through Resend (https://resend.com; the sender must be on a domain verified there).

Configured by .env: RESEND_API_KEY, MAIL_FROM (an address on a Resend-verified domain), MAIL_TO.
If any is missing, sending is skipped quietly, so local runs need no email setup.
Failures never stop the caller: the guard and the monthly check must carry on.
"""
from __future__ import annotations

import html as _html

import requests

API = "https://api.resend.com/emails"


def configured(secrets) -> bool:
    return all(secrets.get(k) for k in ("RESEND_API_KEY", "MAIL_FROM", "MAIL_TO"))


def send(secrets, subject: str, text: str, html: str | None = None, attachments: list | None = None) -> str | None:
    """Send an email. Returns the Resend message id, or None if not configured or it failed."""
    if not configured(secrets):
        return None
    body = {"from": secrets["MAIL_FROM"], "to": [a.strip() for a in secrets["MAIL_TO"].split(",") if a.strip()],
            "subject": subject, "text": text,
            "html": html or "<pre style=\"font: 14px/1.5 system-ui, sans-serif; white-space: pre-wrap\">"
                            + _html.escape(text) + "</pre>"}
    if attachments:
        body["attachments"] = attachments  # [{"filename": ..., "content": base64}]
    try:
        r = requests.post(API, headers={"Authorization": f"Bearer {secrets['RESEND_API_KEY']}"}, json=body, timeout=30)
    except requests.RequestException as e:
        print(f"email not sent: network error ({type(e).__name__})")
        return None
    if r.status_code >= 300:
        print(f"email not sent: Resend HTTP {r.status_code}")
        return None
    return (r.json() or {}).get("id")
