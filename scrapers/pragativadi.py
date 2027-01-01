import concurrent.futures
import re
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from .common import DEFAULT_HEADERS, build_session, today_ist
from .image_quality import choose_best_candidate, extract_candidates, images_to_pdf

BASE = "https://epaper.pragativadi.com"
MAX_WORKERS = 6
HEADERS = DEFAULT_HEADERS


def _fetch_page(session, url):
    response = session.get(
        url,
        headers={**HEADERS, "Cache-Control": "no-cache", "Pragma": "no-cache"},
        timeout=(10, 45),
    )
    response.raise_for_status()
    return response


def _find_edition(session, date):
    direct_urls = (
        f"{BASE}/edition/twin-city/{date}/page/1",
        f"{BASE}/edition/twin-city/{date}",
    )

    for url in direct_urls:
        try:
            response = _fetch_page(session, url)
        except requests.RequestException:
            continue
        low = response.text.lower()
        if date in low and "twin city" in low:
            return response.url

    legacy = _fetch_page(session, f"{BASE}/epaper?alias=bhubaneswar&id=7")
    soup = BeautifulSoup(legacy.content, "html.parser")

    for a in soup.find_all("a", href=True):
        href = urljoin(legacy.url, a["href"])
        if "/edition/" in href and date in href and "twin-city" in href.lower():
            return href

    raise RuntimeError(f"Pragativadi: today's TWIN CITY edition not found for {date}")


def _page_variants(edition, page_no):
    base = edition.rstrip("/")
    base = re.sub(r"/page/\d+$", "", base)
    return [
        f"{base}/page/{page_no}",
        f"{base}/page/{page_no}/",
    ]


def _find_total_pages(html):
    soup = BeautifulSoup(html, "html.parser")
    nums = set()

    for text in soup.stripped_strings:
        for match in re.finditer(r"\bPage\s*(?:No\.?\s*)?(\d{1,3})\b", text, re.I):
            nums.add(int(match.group(1)))

    for match in re.finditer(r"(?:/page/|pageno=)(\d{1,3})\b", html, re.I):
        nums.add(int(match.group(1)))

    return max(nums) if nums else 0


def _resolve_page(edition, page_no):
    with build_session() as session:
        for page_url in _page_variants(edition, page_no):
            try:
                response = _fetch_page(session, page_url)
                candidates = extract_candidates(
                    response.text,
                    response.url,
                    page_no=page_no,
                    reject_page_urls=True,
                )

                selected = choose_best_candidate(
                    session,
                    candidates,
                    response.url,
                    seen_digests=set(),
                    max_candidates=100,
                    verbose=False,
                )

                if selected:
                    return page_no, selected
            except requests.RequestException:
                continue

    return page_no, None


def download_pragativadi():
    d = today_ist()
    date_iso = d.strftime("%Y-%m-%d")
    date = d.strftime("%d-%m-%Y")
    out = Path(f"Pragativadi_{d:%Y%m%d}.pdf")

    print("=" * 60)
    print(f"📰 PRAGATIVADI — TWIN CITY — {date}")
    print("=" * 60)

    with build_session() as session:
        edition = _find_edition(session, date_iso)
        print(f"✓ Edition: {edition}")

        edition_response = _fetch_page(session, edition)
        total = _find_total_pages(edition_response.text)

    if not total:
        raise RuntimeError("Pragativadi: no page numbers found")

    print(f"🔎 Found {total} pages")
    print(f"⚡ Resolving up to {MAX_WORKERS} pages concurrently...")

    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        results = list(pool.map(lambda n: _resolve_page(edition, n), range(1, total + 1)))

    items = []
    for page_no, selected in sorted(results, key=lambda item: item[0]):
        if not selected:
            raise RuntimeError(f"Pragativadi: no high-quality image for page {page_no}")
        items.append((page_no, selected.data, selected.width, selected.height, selected.fmt, selected.url))

    return images_to_pdf(items, out, "pragativadi")


if __name__ == "__main__":
    download_pragativadi()
