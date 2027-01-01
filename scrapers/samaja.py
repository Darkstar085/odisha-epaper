
import concurrent.futures
import re
from pathlib import Path
from urllib.parse import urljoin

import pymupdf
import requests
from bs4 import BeautifulSoup

from .common import DEFAULT_HEADERS, build_session, today_ist

BASE = "https://www.samajaepaper.in"
HEADERS = DEFAULT_HEADERS
MAX_WORKERS = 6

def fetch(session, url):
    r = session.get(url, headers=HEADERS, timeout=(20, 60))
    r.raise_for_status()
    return r

def discover_edition(session, date_iso):
    base_urls = [
        f"{BASE}/indexnext.php?mod=1&pagedate={date_iso}&pgnum=1",
        f"https://m.samajaepaper.in/indexnext.php?mod=1&pagedate={date_iso}&pgnum=1",
        BASE,
        "https://m.samajaepaper.in/",
    ]

    for index_url in base_urls:
        try:
            r = fetch(session, index_url)
        except requests.RequestException:
            continue

        # Explicit menu/option entries for Bhubaneswar are the primary source.
        direct_codes = re.findall(
            rf"gotoedition_menu\(\s*['\"]?(\d+)['\"]?\s*,\s*['\"]?{re.escape(date_iso)}['\"]?\s*\)[^>]*>\s*Bhubaneswar\s*<",
            r.text, re.I
        )
        direct_codes.extend(re.findall(
            rf"<option[^>]*value=['\"]?[^'\"\s>]*~~(\d+)~~{re.escape(date_iso)}[^'\"\s>]*['\"]?[^>]*>\s*Bhubaneswar\s*</option>",
            r.text, re.I
        ))
        for code in dict.fromkeys(direct_codes):
            host = "https://m.samajaepaper.in" if "m.samajaepaper.in" in r.url else BASE
            u = f"{host}/indexnext.php?edcode={code}&mod=1&pagedate={date_iso}&pgnum=1"
            try:
                vr = fetch(session, u)
                if "epaperimages" in vr.text.lower():
                    return u, code, vr.text
            except requests.RequestException:
                pass

        # Explicit viewer links are the best fallback.
        matches = re.findall(
            rf'(?:href|data-url|data-href)=["\']([^"\']*edcode=\d+[^"\']*pagedate={re.escape(date_iso)}[^"\']*)["\']',
            r.text, re.I
        )
        for href in matches:
            u = urljoin(r.url, href)
            if re.search(r"(?:^|[?&])edcode=\d+", u, re.I):
                # Confirm that this is actually the Bhubaneswar edition.
                try:
                    vr = fetch(session, u)
                    soup = BeautifulSoup(vr.text, "html.parser")
                    title = soup.title.get_text(" ", strip=True).lower() if soup.title else ""
                    if "bhubaneswar" in title or "bhubaneswar samaja" in vr.text.lower():
                        return u, re.search(r"(?:^|[?&])edcode=(\d+)", u, re.I).group(1), vr.text
                except requests.RequestException:
                    pass

    def probe(code):
        u = (
            f"https://m.samajaepaper.in/indexnext.php?"
            f"edcode={code}&mod=1&pagedate={date_iso}&pgnum=1"
        )
        try:
            with build_session() as worker_session:
                r = worker_session.get(u, headers=HEADERS, timeout=(10, 25))
            if not r.ok:
                return None
            low = r.text.lower()
            if "bhubaneswar" not in low:
                return None

            soup = BeautifulSoup(r.text, "html.parser")
            title = soup.title.get_text(" ", strip=True).lower() if soup.title else ""
            body = soup.get_text(" ", strip=True).lower()
            if "bhubaneswar" not in title and "bhubaneswar" not in body:
                return None
            score = 0
            if "bhubaneswar" in title:
                score += 100
            if "bhubaneswar samaja" in low:
                score += 50
            return score, int(code), u, str(code), r.text
        except requests.RequestException:
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        valid = [x for x in pool.map(probe, range(1, 121)) if x]

    if valid:
        valid.sort(reverse=True)
        _, _, u, code, html = valid[0]
        return u, code, html

    raise RuntimeError(f"Samaja Bhubaneswar edition not found for {date_iso}")

def extract_page_base(html):
    m = re.search(r'https?://[^"\']*epaperimages[^"\']+?\.jpg', html, re.I)
    if not m:
        m = re.search(r'(?:https?:)?//[^"\']*epaperimages[^"\']+?\.jpg', html, re.I)
    if not m:
        raise RuntimeError("Samaja page image base not found")
    base_url = m.group(0).replace("\\/", "/")
    return f"https:{base_url}" if base_url.startswith("//") else base_url

def make_pdf_url(image_url, page_no):
    u = re.sub(r'-(\d+)\.jpg(?:\?.*)?$', f"-{page_no}.pdf", image_url, flags=re.I)
    if u.lower().endswith(".pdf"):
        return u
    return re.sub(r'\.(?:jpe?g|png|webp)(?:\?.*)?$', ".pdf", image_url, flags=re.I)

def _download_samaja_page(n, base):
    with build_session() as session:
        image_url = base.replace("{PAGE}", str(n))
        pdf_url = make_pdf_url(image_url, n)
        r = session.get(pdf_url, timeout=(20, 120))
        if not r.ok or not r.content.startswith(b"%PDF"):
            raise RuntimeError(f"Samaja native PDF unavailable for page {n}: {pdf_url}")
        return n, r.content, len(r.content), pdf_url

def download_samaja():
    d = today_ist()
    date_iso = d.strftime("%Y-%m-%d")
    out = Path(f"Samaja_bhubaneswar_{d:%Y%m%d}.pdf")

    print("=" * 60)
    print(f"📰 SAMAJA — BHUBANESWAR — {date_iso}")
    print("=" * 60)

    with build_session() as session:
        edition, edition_id, edition_html = discover_edition(session, date_iso)
    print(f"✓ Edition: {edition}")

    soup = BeautifulSoup(edition_html, "html.parser")
    nums = [
        int(m.group(1))
        for text in soup.stripped_strings
        for m in [re.search(r"\bPage\s*(?:No\.?\s*)?(\d{1,3})\b", text, re.I)]
        if m
    ]
    nums.extend(int(x) for x in re.findall(r"pageno=(\d{1,3})\b", edition_html, re.I))
    if not nums:
        raise RuntimeError(f"Samaja: no page count found for {date_iso}")
    total = max(nums)
    print(f"🔎 Found {total} pages")

    base = extract_page_base(edition_html)
    print(f"🔗 Page-image base: {base}")

    base = re.sub(r"-\d+\.jpg$", "-{PAGE}.jpg", base, flags=re.I)
    print(f"⚡ Downloading up to {MAX_WORKERS} pages concurrently...")

    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        results = list(pool.map(lambda n: _download_samaja_page(n, base), range(1, total + 1)))

    with pymupdf.open() as merged:
        for n, data, size_bytes, pdf_url in sorted(results, key=lambda x: x[0]):
            with pymupdf.open(stream=data, filetype="pdf") as page_doc:
                merged.insert_pdf(page_doc)
            print(f"   ✓ Native PDF page {n:02d} — {size_bytes/1048576:.2f} MB — {pdf_url}")
        merged.save(out)
    print(f"✅ Samaja PDF: {out} ({out.stat().st_size/1048576:.2f} MB)")
    return str(out)

if __name__ == "__main__":
    download_samaja()
