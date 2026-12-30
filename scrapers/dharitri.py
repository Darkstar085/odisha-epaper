import concurrent.futures
import hashlib
import io
import re
from pathlib import Path
from urllib.parse import urljoin

import img2pdf
import requests
from bs4 import BeautifulSoup
from PIL import Image

from .common import DEFAULT_HEADERS, build_session, matches_date, today_ist

HEADERS = DEFAULT_HEADERS

BASE_URL = "https://dharitriepaper.in"
EDITION_URL = f"{BASE_URL}/category/4/bhubaneswar"
MIN_IMAGE_BYTES = 50_000
MIN_WIDTH = 700
MIN_HEIGHT = 900
MAX_PAGES = 120

BAD_WORDS = {
    "logo", "icon", "arrow", "download", "facebook", "twitter", "whatsapp",
    "telegram", "instagram", "youtube", "sprite", "banner", "button",
    "share", "close", "menu", "search", "calendar", "loader", "loading",
    "advert", "ads", "placeholder", "clip", "favicon"
}


def unique(items):
    seen = set()
    out = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def normalize_url(value, page_url):
    if not value:
        return None
    value = value.strip().replace("\\/", "/").replace("&amp;", "&")
    if value.startswith("data:"):
        return None
    return urljoin(page_url, value)


def find_today_edition(session, today_dt):
    r = session.get(EDITION_URL, timeout=(10, 30))
    r.raise_for_status()
    links = unique(
        normalize_url(x, r.url)
        for x in re.findall(r"(?:https?://[^\"' ]+)?/edition/\d+/bhubaneswar[^\"' <]*", r.text, re.I)
    )
    if not links:
        raise RuntimeError("Dharitri: no Bhubaneswar edition links found")

    for link in links[:5]:
        er = session.get(link, timeout=(10, 30))
        er.raise_for_status()
        if matches_date(er.text, today_dt):
            return er.url, er.text

    raise RuntimeError(f"Dharitri: today's Bhubaneswar edition ({today_dt:%Y-%m-%d}) not published yet")


def edition_id(edition_url):
    m = re.search(r"/edition/(\d+)/", edition_url)
    if not m:
        raise RuntimeError(f"Could not extract edition id from {edition_url}")
    return m.group(1)


def page_url(edition_url, page_no):
    return edition_url.rstrip("/") + f"/page/{page_no}"


def image_candidates(html, page_url_value, page_no):
    soup = BeautifulSoup(html, "html.parser")
    found = []

    def add(url, score=0, reason=""):
        u = normalize_url(url, page_url_value)
        if not u or not re.search(r"\.(?:jpe?g|png|webp)(?:\?|$)", u, re.I):
            return
        low = u.lower()
        penalty = sum(50 for word in BAD_WORDS if word in low)
        page_bonus = 0
        if re.search(rf"(?:page|pg)[_-]?0*{page_no}(?:\D|$)", low, re.I):
            page_bonus += 150
        if str(page_no) in low:
            page_bonus += 20
        if "/uploads/" in low or "/epaper/" in low:
            page_bonus += 40
        found.append((score + page_bonus - penalty, u, reason))

    for tag in soup.find_all(["img", "source"]):
        attrs = tag.attrs
        urls = []
        for key in ("src", "data-src", "data-original", "data-image", "data-img", "data-url"):
            if attrs.get(key):
                urls.append(attrs[key])
        if attrs.get("srcset"):
            for item in attrs["srcset"].split(","):
                parts = item.strip().split()
                if parts:
                    urls.append(parts[0])

        try:
            w = int(attrs.get("width", 0) or 0)
            h = int(attrs.get("height", 0) or 0)
        except (TypeError, ValueError):
            w = h = 0
        area_score = min((w * h) / 10000, 500) if w and h else 0
        for u in urls:
            add(u, area_score, f"img {w}x{h}")

    for meta in soup.find_all("meta"):
        prop = (meta.get("property") or meta.get("name") or "").lower()
        if prop in {"og:image", "twitter:image"}:
            add(meta.get("content"), 80, prop)

    for script in soup.find_all("script"):
        text = script.string or script.get_text() or ""
        for match in re.findall(r"(?:https?:)?//[^\"'\s]+\.(?:jpe?g|png|webp)(?:\?[^\"'\s]+)?", text, re.I):
            add(match, 60, "script")
        for match in re.findall(r"[\"']([^\"']+\.(?:jpe?g|png|webp)(?:\?[^\"']*)?)[\"']", text, re.I):
            add(match, 50, "script")

    return unique(sorted(found, key=lambda x: x[0], reverse=True))


def download_and_validate_image(session, url):
    r = session.get(url, headers=HEADERS, timeout=(15, 90))
    r.raise_for_status()
    data = r.content
    if len(data) < MIN_IMAGE_BYTES:
        raise RuntimeError(f"too small ({len(data) / 1024:.1f} KB)")

    try:
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            width, height = im.size
            fmt = im.format
    except Exception as exc:
        raise RuntimeError(f"not a readable image: {exc}") from exc

    if width < MIN_WIDTH or height < MIN_HEIGHT:
        raise RuntimeError(f"too small dimensions ({width}x{height})")

    ratio = width / height
    if ratio > 1.85 or ratio < 0.45:
        raise RuntimeError(f"unlikely newspaper page ratio ({width}x{height})")

    return data, width, height, fmt


def _fetch_dharitri_page(edition_url, page_no):
    session = build_session()
    url = page_url(edition_url, page_no)
    r = session.get(url, timeout=(15, 45))
    if r.status_code == 404:
        return page_no, None
    r.raise_for_status()

    candidates = image_candidates(r.text, r.url, page_no)
    last_error = None
    for _, candidate, _ in candidates[:20]:
        try:
            data, width, height, fmt = download_and_validate_image(session, candidate)
            return page_no, (candidate, data, width, height, fmt)
        except Exception as exc:
            last_error = exc

    raise RuntimeError(f"Dharitri page {page_no} has no valid newspaper image ({last_error})")


def find_page_images(session, edition_url, edition_html):
    pages = []
    seen = set()
    print("🔎 Discovering Dharitri page list...")

    page_nums = [int(x) for x in re.findall(r"/page/(\d+)", edition_html)]
    if page_nums:
        total = max(page_nums)
        print(f"⚡ Found {total} pages — downloading concurrently...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda n: _fetch_dharitri_page(edition_url, n), range(1, total + 1)))
    else:
        results = []
        for page_no in range(1, MAX_PAGES + 1):
            res = _fetch_dharitri_page(edition_url, page_no)
            if res[1] is None:
                if page_no == 1:
                    raise RuntimeError("Dharitri: page 1 returned 404")
                break
            results.append(res)

    for page_no, accepted in sorted(results, key=lambda x: x[0]):
        if accepted is None:
            raise RuntimeError(f"Dharitri: page {page_no} returned 404 unexpectedly")
        candidate, data, width, height, fmt = accepted
        digest = hashlib.sha256(data).hexdigest()
        if digest in seen:
            raise RuntimeError(f"Dharitri: duplicate image detected on page {page_no}: {candidate}")
        seen.add(digest)
        pages.append((page_no, candidate, data, width, height, fmt))
        print(f"   ✓ Page {page_no:02d}  {width}x{height}  {len(data)/1048576:.2f} MB")

    if not pages:
        raise RuntimeError("No Dharitri newspaper pages found")

    return pages


def make_pdf(pages, output_pdf):
    ordered = []
    for _, _, data, _, _, fmt in sorted(pages, key=lambda x: x[0]):
        if fmt and fmt.upper() in {"JPEG", "JPG"}:
            ordered.append(data)
        else:
            buf = io.BytesIO()
            with Image.open(io.BytesIO(data)) as im:
                im.convert("RGB").save(buf, "JPEG", quality=85, optimize=True)
            ordered.append(buf.getvalue())
    with output_pdf.open("wb") as f:
        f.write(img2pdf.convert(ordered))


def download_dharitri() -> str | None:
    d = today_ist()
    today = d.strftime("%Y-%m-%d")
    output_pdf = Path(f"Dharitri_bhubaneswar_{today}.pdf")
    session = build_session()

    print("=" * 60)
    print(f"📰 DHARITRI — BHUBANESWAR — {today}")
    print("=" * 60)

    try:
        print("🔎 Finding today's edition...")
        edition, edition_html = find_today_edition(session, d)
        print(f"✓ Edition: {edition}")

        pages = find_page_images(session, edition, edition_html)
        page_numbers = [p[0] for p in pages]
        expected = list(range(1, max(page_numbers) + 1))
        if page_numbers != expected:
            raise RuntimeError(
                f"incomplete page sequence: got {page_numbers}, expected 1..{max(page_numbers)}"
            )

        print(f"📚 Found complete sequence: {len(pages)} pages")
        print("🧩 Building PDF...")
        make_pdf(pages, output_pdf)

        size = output_pdf.stat().st_size
        if size < 100_000:
            raise RuntimeError(f"assembled PDF is suspiciously small: {size/1024:.1f} KB")
        with output_pdf.open("rb") as f:
            if f.read(5) != b"%PDF-":
                raise RuntimeError("assembled file is not a PDF")

        print("-" * 60)
        print("✅ Dharitri PDF ready")
        print(f"   Pages: {len(pages)}")
        print(f"   Size : {size / 1048576:.2f} MB")
        print(f"   File : {output_pdf}")
        print("-" * 60)
        return str(output_pdf)

    except Exception as exc:
        output_pdf.unlink(missing_ok=True)
        print(f"❌ Dharitri scraper failed: {type(exc).__name__}: {exc}")
        raise


if __name__ == "__main__":
    download_dharitri()
