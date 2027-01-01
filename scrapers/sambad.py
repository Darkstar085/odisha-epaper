import concurrent.futures
import re
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup

from .common import build_session, matches_date, today_ist
from .image_quality import download_image, images_to_pdf

BASE = "https://sambadepaper.com"
MAX_WORKERS = 6


def _find_bhubaneswar_ced(session, date_slash):
    r = session.get(BASE + "/", timeout=(15, 45))
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    for a in soup.find_all("a", href=True):
        text = a.get_text(" ", strip=True).lower()
        href = a["href"]
        if "bhubaneswar" in text and "ced=" in href:
            qs = parse_qs(urlparse(href).query)
            ced = qs.get("ced", [None])[0]
            if ced and (date_slash in href or "date=" not in href):
                return ced

    raise RuntimeError("Sambad: Bhubaneswar edition id (ced) not found")


def _page_url(date_slash, page_no, ced):
    return f"{BASE}/?date={date_slash}&page={page_no}&url=home&ced={ced}"


def _extract_page_count(html):
    nums = [int(n) for n in re.findall(r"[?&]page=(\d+)", html)]
    if not nums:
        raise RuntimeError("Sambad: no page count found")
    return max(nums)


def _extract_page_image_url(html, page_url):
    soup = BeautifulSoup(html, "html.parser")
    candidates = []

    for tag in soup.find_all(["img", "source"]):
        for attr in ("src", "data-src", "data-original", "data-full", "data-zoom-image"):
            val = tag.get(attr)
            if val and "epaper/edition/" in val:
                candidates.append(urljoin(page_url, val))

    for raw in re.findall(
        r'https?://[^"\'\s<>]+/epaper/edition/[^"\'\s<>]+\.(?:png|jpe?g|webp)(?:\?[^"\'\s<>]*)?',
        html,
        re.I,
    ):
        candidates.append(raw)

    for u in candidates:
        clean = u.split("?", 1)[0]
        if "thumb" not in clean.lower():
            return clean
    return None


def _download_page(page_no, date_slash, ced):
    with build_session() as session:
        url = _page_url(date_slash, page_no, ced)
        r = session.get(url, timeout=(15, 45))
        r.raise_for_status()

        img_url = _extract_page_image_url(r.text, r.url)
        if not img_url:
            raise RuntimeError(f"Sambad: page {page_no} image URL not found")

        result = download_image(session, img_url, referer=r.url)
        if not result:
            raise RuntimeError(f"Sambad: page {page_no} image failed validation ({img_url})")

        return page_no, result.data, result.width, result.height, result.fmt, result.url


def download_sambad():
    d = today_ist()
    date_iso = d.strftime("%Y-%m-%d")
    date_slash = d.strftime("%d/%m/%Y")
    out = Path(f"Sambad_bhubaneswar_{d:%Y%m%d}.pdf")

    print("=" * 60)
    print(f"📰 SAMBAD — BHUBANESWAR — {date_iso}")
    print("=" * 60)

    with build_session() as session:
        ced = _find_bhubaneswar_ced(session, date_slash)
        first_url = _page_url(date_slash, 1, ced)
        first = session.get(first_url, timeout=(15, 45))
        first.raise_for_status()

    if not matches_date(first.text, d):
        raise RuntimeError(f"Sambad: today's Bhubaneswar edition ({date_iso}) is not published yet")

    total = _extract_page_count(first.text)
    print(f"✓ Edition: {first.url} (ced={ced})")
    print(f"🔎 Found {total} pages")
    print(f"⚡ Downloading up to {MAX_WORKERS} pages concurrently...")

    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        results = list(pool.map(lambda n: _download_page(n, date_slash, ced), range(1, total + 1)))

    return images_to_pdf(results, out, "sambad")


if __name__ == "__main__":
    download_sambad()
