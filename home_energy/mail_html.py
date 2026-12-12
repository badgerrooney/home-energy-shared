"""The monthly email, as a 640px card, dark header
with an accent rule, a verdict banner, tinted "needs attention" cards, a grid of solid
status tiles (icon + colour, never colour alone), detail sections and a link to the report.
Tables and inline styles only (what Yahoo, Gmail and Outlook keep); no images, no script;
every value escaped.
"""
from __future__ import annotations

import html

TOKENS = {"ok": "#12996b", "warn": "#b7791f", "bad": "#d64550"}
INK, DIM = "#14171d", "#566072"
ACCENT = "#12996b"            # home-energy green
FONT = "-apple-system,'Segoe UI',Inter,Helvetica,Arial,sans-serif"
ICON = {"ok": "&#10003;", "warn": "&#9888;", "bad": "&#10005;"}


def _mix(hexc: str, p: float, base: str = "#ffffff") -> str:
    a = [int(hexc[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(base[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x * p + y * (1 - p)):02x}" for x, y in zip(a, b))


TINT = {k: (_mix(v, .10), _mix(v, .40), v) for k, v in TOKENS.items()}   # fill, border, icon
PAGE, CARD, BORDER, HEAD, LINK = "#f5f6f8", "#ffffff", "#e4e7ee", "#111827", "#2f6bd6"


def _e(s) -> str:
    return html.escape(str(s), quote=True)


def subject(model: dict) -> str:
    n = len(model["actions"])
    return f"Home energy · {'⚠ ' + str(n) + ' to look at' if n else 'all clear'} · {model['month']}"


def text(model: dict) -> str:
    mark = {"ok": "ok", "warn": "!!", "bad": "XX"}
    out = [f"Home energy: monthly check, {model['month']}", ""]
    if model["actions"]:
        out.append("NEEDS ATTENTION")
        out += [f"  !!  {a}" for a in model["actions"]] + [""]
    else:
        out += ["Nothing to change this month.", ""]
    out.append("AT A GLANCE")
    out += [f"  {mark[t['state']]}  {t['label']}: {t['value']}" for t in model["tiles"]] + [""]
    for title, lines in model["sections"]:
        out.append(title.upper())
        out += [f"  - {l}" for l in lines] + [""]
    if model.get("url"):
        out.append(f"Full report: {model['url']}")
    return "\n".join(out)


def _title(s: str) -> str:
    return (f'<tr><td style="padding:20px 24px 8px;font-size:11px;font-weight:700;letter-spacing:.08em;'
            f'text-transform:uppercase;color:{DIM}">{_e(s)}</td></tr>')


def _tile(t: dict) -> str:
    st = t["state"] if t["state"] in TOKENS else "ok"
    fill = TOKENS[st]
    return (f'<td width="25%" valign="top" style="padding:0 4px 8px">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="{fill}" '
            f'style="border-radius:12px;background:{fill}"><tr><td style="padding:10px 11px 11px">'
            f'<div style="font-size:11.5px;color:{INK}">{ICON[st]} {_e(t["label"])}</div>'
            f'<div style="font-size:18px;font-weight:600;letter-spacing:-.02em;color:{INK};margin-top:5px;white-space:nowrap">'
            f'{_e(t["value"])}</div></td></tr></table></td>')


def email_html(model: dict) -> str:
    out = ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
           '<meta name="viewport" content="width=device-width, initial-scale=1">'
           '<meta name="color-scheme" content="light"><title>Home energy: monthly check</title></head>'
           f'<body style="margin:0;padding:0;background:{PAGE}">',
           f'<div style="background:{PAGE};padding:20px 0;font-family:{FONT}">'
           f'<table role="presentation" width="640" align="center" cellpadding="0" cellspacing="0" '
           f'style="width:640px;max-width:100%;background:{CARD};border:1px solid {BORDER};border-radius:12px;border-collapse:separate">',
           f'<tr><td style="background:{HEAD};padding:16px 24px;border-radius:12px 12px 0 0;border-bottom:3px solid {ACCENT}">'
           f'<span style="font-size:17px;font-weight:700;color:#ffffff">Home energy</span>'
           f'<span style="font-size:13px;color:#9ca3af;margin-left:8px">Monthly check</span>'
           f'<span style="float:right;font-size:12.5px;color:#9ca3af;line-height:22px">{_e(model["month"])}</span></td></tr>']
    # verdict banner
    vs = "warn" if model["actions"] else "ok"
    bg, bd, dot = TINT[vs]
    n = len(model["actions"])
    headline = (f"{n} thing{'s' if n != 1 else ''} to look at" if n else "Nothing to change this month")
    out.append(f'<tr><td style="padding:18px 24px 6px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
               f'style="background:{bg};border:1px solid {bd};border-radius:10px"><tr><td style="padding:12px 14px;font-size:16px;font-weight:700;color:{INK}">'
               f'<span style="color:{dot}">{ICON[vs]}</span>&nbsp; {_e(headline)}</td></tr></table></td></tr>')
    if model["actions"]:
        out.append(_title("Needs attention"))
        abg, abd, adot = TINT["warn"]
        for a in model["actions"]:
            out.append(f'<tr><td style="padding:0 24px 8px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
                       f'style="background:{abg};border:1px solid {abd};border-radius:10px"><tr><td style="padding:10px 12px;color:{INK};font-size:14px;line-height:1.45">'
                       f'<span style="color:{adot};font-weight:700;margin-right:6px">{ICON["warn"]}</span>{_e(a)}</td></tr></table></td></tr>')
    if model["tiles"]:
        out.append(_title("At a glance"))
        tiles = model["tiles"]
        rows = "".join("<tr>" + "".join(_tile(t) for t in tiles[i:i + 4]) + "</tr>" for i in range(0, len(tiles), 4))
        out.append(f'<tr><td style="padding:0 20px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0">{rows}</table></td></tr>')
    for title, lines in model["sections"]:
        out.append(_title(title))
        items = "".join(f'<tr><td style="padding:3px 0;font-size:13.5px;line-height:1.5;color:{INK}">{_e(l)}</td></tr>' for l in lines)
        out.append(f'<tr><td style="padding:0 24px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0">{items}</table></td></tr>')
    if model.get("url"):
        out.append(f'<tr><td style="padding:18px 24px 22px"><table role="presentation" cellpadding="0" cellspacing="0"><tr>'
                   f'<td bgcolor="{ACCENT}" style="border-radius:8px;background:{ACCENT}">'
                   f'<a href="{_e(model["url"])}" style="display:inline-block;padding:10px 18px;font-size:14px;font-weight:600;color:#ffffff;text-decoration:none">'
                   f'Open the report &rarr;</a></td></tr></table></td></tr>')
    out.append(f'<tr><td style="padding:0 24px 18px;font-size:11.5px;color:{DIM}">Sent by the home-energy service on your server. '
               f'Battery readings are measured; savings are modelled from your meter data.</td></tr>')
    out.append("</table></div></body></html>")
    return "".join(out)
