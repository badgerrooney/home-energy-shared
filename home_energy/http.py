"""HTTP + disk cache. Errors never include URLs (they contain MPANs/serials)."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

import requests


class FetchError(RuntimeError):
    pass


class CacheMiss(FetchError):
    pass


class RateLimited(FetchError):
    pass


class AuthError(FetchError):
    pass


def get_json(session: requests.Session, url: str, label: str, params: dict | None = None,
             retries: int = 4, retry_429: bool = True, json_body: dict | None = None) -> dict:
    """GET (or POST when json_body is given) returning JSON."""
    for attempt in range(retries + 1):
        try:
            if json_body is None:
                r = session.get(url, params=params, timeout=60)
            else:
                r = session.post(url, params=params, json=json_body, timeout=120)
        except requests.RequestException as e:
            if attempt < retries:
                time.sleep(2 ** attempt)
                continue
            raise FetchError(f"{label}: network error ({type(e).__name__})") from None
        if r.status_code in (401, 403):
            raise AuthError(f"{label}: HTTP {r.status_code} — credentials rejected, stopped "
                            "(check the token/key in .env)")
        if r.status_code == 429 and not retry_429:
            raise RateLimited(f"{label}: HTTP 429 rate limited — stopped fetching")
        if r.status_code == 429 or r.status_code >= 500:
            if attempt < retries:
                wait = float(r.headers.get("Retry-After", 2 ** (attempt + 1)))
                time.sleep(min(wait, 60))
                continue
        if r.status_code >= 400:
            detail = ""
            if r.status_code == 422:  # validation error: the API says which field it rejected
                try:
                    j = r.json()
                    detail = " — " + str(j.get("message", ""))[:200]
                    if j.get("errors"):
                        detail += " " + "; ".join(f"{k}: {' '.join(map(str, v))}" for k, v in j["errors"].items())[:400]
                except ValueError:
                    pass
            raise FetchError(f"{label}: HTTP {r.status_code}{detail}")
        try:
            return r.json()
        except ValueError:
            raise FetchError(f"{label}: response was not JSON") from None
    raise FetchError(f"{label}: gave up after {retries} retries")


def cached(path: Path, fetch: Callable[[], object], allow_fetch: bool, refresh: bool = False):
    """Return JSON from `path`; otherwise call fetch() and store it."""
    if path.exists() and not refresh:
        return json.loads(path.read_text())
    if not allow_fetch:
        raise CacheMiss(f"not in cache (run without --no-fetch first): {path.name}")
    data = fetch()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)
    return data
