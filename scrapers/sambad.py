import concurrent.futures
import io
import re
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import img2pdf
from bs4 import BeautifulSoup
from PIL import Image

from .common import build_session, matches_date, today_ist
from .image_quality import download_image, validate_image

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

    m = re.search(r"ced=(\d+)", r.text)
    if m and "bhubaneswar" in r.text.lower():
        return "16"
    raise RuntimeError("Sambad: Bhubaneswar edition id (ced) not found")


def _page_url(date_slash, page_no, ced):
    return f"{BASE}/?date={date_slash}&page={page_no}&url=home&ced={ced}"


def _extract_page_count(html):
    nums = [int(n) for n in re.findall(r"[?&]page=(\d+)", html)]
    return max(nums) if nums else 1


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
    session = build_session()
    url = _page_url(date_slash, page_no, ced)
    r = session.get(url, timeout=(15, 45))
    r.raise_for_status()

    img_url = _extract_page_image_url(r.text, r.url)
    if not img_url:
        raise RuntimeError(f"Sambad: page {page_no} image URL not found")

    result = download_image(session, img_url, referer=r.url)
    if not result:
        resp = session.get(img_url, headers={"Referer": r.url}, timeout=(20, 90))
        resp.raise_for_status()
        info = validate_image(resp.content, resp.headers.get("Content-Type", ""))
        if not info:
            raise RuntimeError(f"Sambad: page {page_no} image failed validation ({img_url})")
        return page_no, resp.content, info[0], info[1], info[2], resp.url

    return page_no, result.data, result.width, result.height, result.fmt, result.url


def download_sambad():
    d = today_ist()
    date_iso = d.strftime("%Y-%m-%d")
    date_slash = d.strftime("%d/%m/%Y")
    out = Path(f"Sambad_bhubaneswar_{d:%Y%m%d}.pdf")
    files = []
    seen = set()

    print("=" * 60)
    print(f"📰 SAMBAD — BHUBANESWAR — {date_iso}")
    print("=" * 60)

    session = build_session()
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

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            results = list(pool.map(lambda n: _download_page(n, date_slash, ced), range(1, total + 1)))

        for page_no, data, width, height, fmt, img_url in sorted(results, key=lambda x: x[0]):
            import hashlib

            digest = hashlib.sha256(data).hexdigest()
            if digest in seen:
                raise RuntimeError(f"Sambad: duplicate image detected on page {page_no}: {img_url}")
            seen.add(digest)

            path = Path(f".sambad_{page_no:03d}.jpg")
            if fmt and fmt.upper() in {"JPEG", "JPG"}:
                path.write_bytes(data)
            else:
                with Image.open(io.BytesIO(data)) as im:
                    im.convert("RGB").save(path, "JPEG", quality=85, optimize=True)
            files.append(str(path))
            print(f"✓ Page {page_no:02d} — {width}x{height} — {len(data)/1048576:.2f} MB — {img_url}")

        with out.open("wb") as f:
            f.write(img2pdf.convert(files))
        print(f"✅ Sambad PDF: {out} ({out.stat().st_size/1048576:.2f} MB)")
        return str(out)
    finally:
        for p in files:
            Path(p).unlink(missing_ok=True)


if __name__ == "__main__":
    download_sambad()
