import os
import socket
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlparse

import requests
import urllib3.util.connection
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Force IPv4 so GitHub Actions runners without IPv6 routing never hit Errno 101.
urllib3.util.connection.allowed_gai_family = lambda: socket.AF_INET

IST = timezone(timedelta(hours=5, minutes=30))
RELAY_HOSTS = frozenset({"epaper.pragativadi.com", "epaper.sanchar.live"})

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


class _RelayAdapter(HTTPAdapter):
    def __init__(self, relay_url, relay_token, *args, **kwargs):
        self.relay_url = relay_url.rstrip("/")
        self.relay_token = relay_token
        super().__init__(*args, **kwargs)

    def send(self, request, **kwargs):
        original_url = request.url
        parsed = urlparse(original_url)
        if parsed.hostname in RELAY_HOSTS:
            request = request.copy()
            request.url = f"{self.relay_url}/?url={quote(original_url, safe='')}"
            request.headers["Authorization"] = f"Bearer {self.relay_token}"
            resp = super().send(request, **kwargs)
            resp.url = resp.headers.get("X-Final-URL") or original_url
            return resp
        return super().send(request, **kwargs)


def today_ist():
    return datetime.now(IST)


def configure_utf8_stdio():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def build_session(retries=3, backoff_factor=0.8, headers=None):
    session = requests.Session()
    retry = Retry(
        total=retries,
        connect=retries,
        read=retries,
        status=retries,
        backoff_factor=backoff_factor,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "HEAD"}),
        raise_on_status=False,
    )
    relay_url = os.getenv("EPAPER_RELAY_URL", "").strip()
    relay_token = os.getenv("EPAPER_RELAY_TOKEN", "").strip()
    if relay_url and relay_token:
        adapter = _RelayAdapter(
            relay_url, relay_token, max_retries=retry, pool_connections=16, pool_maxsize=16
        )
    else:
        adapter = HTTPAdapter(max_retries=retry, pool_connections=16, pool_maxsize=16)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(headers or DEFAULT_HEADERS)
    return session


def matches_date(text, dt):
    low = text.lower()
    month_full = dt.strftime("%B").lower()
    month_abbr = dt.strftime("%b").lower()
    day_pad = dt.strftime("%d")
    day_nopad = str(dt.day)
    year = dt.strftime("%Y")
    tokens = (
        dt.strftime("%Y-%m-%d"),
        dt.strftime("%d-%m-%Y"),
        dt.strftime("%d/%m/%Y"),
        f"{day_pad} {month_abbr}, {year}",
        f"{day_nopad} {month_abbr}, {year}",
        f"{day_pad} {month_full}, {year}",
        f"{day_nopad} {month_full}, {year}",
        f"{month_full} {day_pad}, {year}",
        f"{month_full} {day_nopad}, {year}",
        f"{month_abbr} {day_pad}, {year}",
        f"{month_abbr} {day_nopad}, {year}",
    )
    return any(tok in low for tok in tokens)
