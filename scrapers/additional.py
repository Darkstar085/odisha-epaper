import concurrent.futures
import hashlib
import re
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import img2pdf
import requests
from bs4 import BeautifulSoup
from PIL import Image
from pypdf import PdfReader

from .common import DEFAULT_HEADERS, build_session, matches_date, today_ist
from .image_quality import validate_image

HTML_HEADERS = {
    **DEFAULT_HEADERS,
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
}

MAX_WORKERS = 6


def _download_pdf(session, url, output, referer=None):
    headers = {
        **DEFAULT_HEADERS,
        "Accept": "application/pdf,application/octet-stream;q=0.9,*/*;q=0.8",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
    }
    if referer:
        headers["Referer"] = referer
        headers["Sec-Fetch-Site"] = "same-origin"

    response = session.get(url, headers=headers, timeout=(20, 180))
    response.raise_for_status()
    data = response.content

    if not data.startswith(b"%PDF"):
        raise RuntimeError(f"Expected PDF but received non-PDF content: {url}")

    try:
        reader = PdfReader(BytesIO(data))
        pages = len(reader.pages)
    except Exception as exc:
        raise RuntimeError(f"Invalid PDF from {url}: {exc}") from exc

    if pages < 1:
        raise RuntimeError(f"PDF contains no pages: {url}")

    output.write_bytes(data)
    print(f"   ✓ PDF: {pages} pages — {len(data) / 1048576:.2f} MB")
    print(f"   ✓ URL: {url}")
    return str(output)


def _page(session, url, referer=None):
    headers = {**HTML_HEADERS}
    if referer:
        headers["Referer"] = referer
        headers["Sec-Fetch-Site"] = "same-origin"
    response = session.get(url, headers=headers, timeout=(20, 60))
    response.raise_for_status()
    return response, BeautifulSoup(response.text, "html.parser")


def _unique_links(soup, base_url, pattern):
    seen = set()
    results = []
    for anchor in soup.find_all("a", href=True):
        href = urljoin(base_url, anchor["href"])
        if not re.search(pattern, href, re.I) or href in seen:
            continue
        seen.add(href)
        results.append((href, anchor.get_text(" ", strip=True)))
    return results


def _find_pdf_link(soup, page_url):
    for anchor in soup.find_all("a", href=True):
        href = urljoin(page_url, anchor["href"])
        if urlparse(href).path.lower().endswith(".pdf"):
            return href
    for anchor in soup.find_all("a", href=True):
        href = urljoin(page_url, anchor["href"])
        text = anchor.get_text(" ", strip=True).lower()
        if ("full pdf" in text or "download pdf" in text) and urlparse(href).scheme in {"http", "https"}:
            return href

    matches = re.findall(
        r"https?://[^\"'\s<>]+\.pdf(?:\?[^\"'\s<>]*)?",
        str(soup),
        re.I,
    )
    return matches[0] if matches else None


def _images_to_pdf(image_items, output, prefix):
    """Validate, deduplicate, convert to JPEG if needed, and assemble into a PDF."""
    files = []
    seen = set()
    try:
        for page_no, data, width, height, fmt, url in sorted(image_items, key=lambda x: x[0]):
            digest = hashlib.sha256(data).hexdigest()
            if digest in seen:
                raise RuntimeError(f"{prefix}: duplicate image detected on page {page_no}: {url}")
            seen.add(digest)

            path = Path(f".{prefix}_{page_no:03d}.jpg")
            if fmt and fmt.upper() in {"JPEG", "JPG"}:
                path.write_bytes(data)
            else:
                with Image.open(BytesIO(data)) as im:
                    im.convert("RGB").save(path, "JPEG", quality=85, optimize=True)
            files.append(str(path))
            print(f"   ✓ Page {page_no:02d} — {width}x{height} — {len(data)/1048576:.2f} MB")

        with output.open("wb") as f:
            f.write(img2pdf.convert(files))
        print(f"✅ {prefix.title()} PDF: {output} ({output.stat().st_size/1048576:.2f} MB)")
        return str(output)
    finally:
        for f in files:
            Path(f).unlink(missing_ok=True)


def download_dinalipi():
    d = today_ist()
    date_path = d.strftime("%Y-%m")
    date_name = d.strftime("%d-%m-%Y")
    output = Path(f"Dinalipi_bhubaneswar_{d:%Y-%m-%d}.pdf")
    root_url = "https://www.dinalipiepaper.com/"

    print("=" * 60)
    print(f"📰 DINALIPI — BHUBANESWAR — {d:%Y-%m-%d}")
    print("=" * 60)

    session = build_session()
    root_response, soup = _page(session, root_url)

    candidates = []
    found_pdf = _find_pdf_link(soup, root_response.url)
    if found_pdf and (date_name in found_pdf or date_path in found_pdf or matches_date(root_response.text, d)):
        candidates.append(found_pdf)
    candidates.extend([
        f"https://www.dinalipiepaper.com/media/{date_path}/{date_name}.pdf",
        f"https://www.dinalipiepaper.com/media/{date_path}/{date_name}-a.pdf",
    ])

    last_error = None
    for pdf_url in dict.fromkeys(candidates):
        try:
            return _download_pdf(session, pdf_url, output, referer=root_response.url)
        except Exception as exc:
            last_error = exc
    raise RuntimeError(f"Dinalipi: today's PDF unavailable: {last_error}") from last_error


def _unwrap_bhaskar_image(raw_url, page_url):
    u = urljoin(page_url, raw_url)
    parsed = urlparse(u)
    if "imageprocessor" in parsed.path.lower():
        inner = parse_qs(parsed.query).get("image", [None])[0]
        if inner:
            return unquote(inner)
    return u


def _bhaskar_page_image(edition_url, page_no):
    session = build_session()
    url = edition_url.rstrip("/") + f"/page/{page_no}"
    resp, soup = _page(session, url, referer=edition_url)

    raw_urls = []
    for match in re.findall(r"https?://bhaskarepaper\.in/uploads/epaper/[^\"'\s<>]+", resp.text, re.I):
        raw_urls.append(match)
    for tag in soup.find_all(["img", "meta"]):
        val = tag.get("src") or tag.get("data-src") or tag.get("content")
        if val and "uploads/epaper" in val:
            raw_urls.append(_unwrap_bhaskar_image(val, resp.url))

    for img_url in dict.fromkeys(raw_urls):
        try:
            r = session.get(img_url, headers={"Referer": resp.url}, timeout=(20, 90))
        except requests.RequestException:
            continue
        if not r.ok:
            continue
        info = validate_image(r.content, r.headers.get("Content-Type", ""))
        if info:
            return page_no, r.content, info[0], info[1], info[2], r.url

    raise RuntimeError(f"Odisha Bhaskar: no valid image found for page {page_no}")


def download_odisha_bhaskar():
    d = today_ist()
    session = build_session()
    root_urls = (
        "https://bhaskarepaper.in/",
        "https://epaper.odishabhaskar.com/",
    )

    print("=" * 60)
    print(f"📰 ODISHA BHASKAR — BHUBANESWAR — {d:%Y-%m-%d}")
    print("=" * 60)

    last_error = None
    for root_url in root_urls:
        try:
            response, soup = _page(session, root_url)
        except requests.RequestException as exc:
            last_error = exc
            continue

        candidates = _unique_links(soup, response.url, r"/edition/\d+/")
        for href, _ in candidates:
            if "bhubaneswar" not in href.lower():
                continue
            try:
                edition_response, candidate_soup = _page(session, href, response.url)
            except requests.RequestException as exc:
                last_error = exc
                continue

            if not matches_date(edition_response.text, d):
                continue

            edition_url = edition_response.url
            print(f"✓ Edition: {edition_url}")
            output = Path(f"Odisha_Bhaskar_bhubaneswar_{d:%Y-%m-%d}.pdf")

            pdf_url = _find_pdf_link(candidate_soup, edition_url)
            if pdf_url:
                try:
                    return _download_pdf(session, pdf_url, output, referer=edition_url)
                except requests.RequestException as exc:
                    last_error = exc

            page_nums = [int(x) for x in re.findall(r"/page/(\d+)", edition_response.text)]
            if not page_nums:
                continue
            total = max(page_nums)
            print(f"🔎 Found {total} pages — downloading concurrently...")

            with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
                items = list(pool.map(lambda n: _bhaskar_page_image(edition_url, n), range(1, total + 1)))
            return _images_to_pdf(items, output, "bhaskar")

    if last_error:
        raise RuntimeError(f"Odisha Bhaskar: could not access current e-paper: {last_error}") from last_error
    raise RuntimeError(f"Odisha Bhaskar: today's Bhubaneswar edition ({d:%Y-%m-%d}) not found")


def _download_sanchar_image(page_no, img_url, referer):
    session = build_session()
    r = session.get(img_url, headers={"Referer": referer}, timeout=(20, 90))
    r.raise_for_status()
    info = validate_image(r.content, r.headers.get("Content-Type", ""))
    if not info:
        raise RuntimeError(f"Sanchar: page {page_no} image failed validation: {img_url}")
    return page_no, r.content, info[0], info[1], info[2], r.url


def _extract_sanchar_pages(soup, page_url, raw_text):
    pattern = re.compile(r"/epaper/edition/[^\"'\s<>]+_page_master\.(?:png|jpe?g|webp)$", re.I)
    pages = {}

    for anchor in soup.select("a.pagethumb[href]"):
        img = anchor.find("img")
        src = (img.get("src") or img.get("data-src") or "") if img else ""
        full_img = urljoin(page_url, src)
        if not pattern.search(urlparse(full_img).path):
            continue
        href_path = urlparse(urljoin(page_url, anchor["href"])).path.rstrip("/")
        match = re.search(r"/page/(\d+)$", href_path)
        page_no = int(match.group(1)) if match else 1
        pages.setdefault(page_no, full_img)

    if pages:
        current_match = re.search(r"/page/(\d+)$", urlparse(page_url).path.rstrip("/"))
        current_page = int(current_match.group(1)) if current_match else 1
        if current_page not in pages:
            og = soup.find("meta", attrs={"property": "og:image"})
            og_url = urljoin(page_url, og["content"]) if og and og.get("content") else ""
            if og_url and pattern.search(urlparse(og_url).path):
                pages[current_page] = og_url
        ordered = sorted(pages.items())
        expected = list(range(1, ordered[-1][0] + 1))
        if [n for n, _ in ordered] != expected:
            missing = sorted(set(expected) - set(pages))
            raise RuntimeError(f"Sanchar: missing page(s) in thumbnail map: {missing}")
        return ordered

    return list(enumerate(dict.fromkeys(
        urljoin(page_url, m)
        for m in re.findall(
            r'https?://[^"\'\s<>]+/epaper/edition/[^"\'\s<>]+_page_master\.(?:png|jpe?g|webp)',
            raw_text,
            re.I,
        )
    ), 1))


def download_sanchar():
    d = today_ist()
    date_iso = d.strftime("%Y-%m-%d")
    session = build_session()
    root_url = "https://epaper.sanchar.live/"

    print("=" * 60)
    print(f"📰 SANCHAR — {date_iso}")
    print("=" * 60)

    response, soup = _page(session, root_url)
    edition_links = _unique_links(soup, response.url, rf"/edition/[^/]+/{re.escape(date_iso)}(?:$|/page/\d+)")
    if edition_links:
        base_links = [link for link, _ in edition_links if "/page/" not in urlparse(link).path]
        edition_url = base_links[0] if base_links else edition_links[0][0]
        response, soup = _page(session, edition_url, response.url)
    elif not matches_date(response.text, d):
        raise RuntimeError(f"Sanchar: today's edition ({date_iso}) not found")

    print(f"✓ Edition: {response.url}")

    pdf_url = _find_pdf_link(soup, response.url)
    output = Path(f"Sanchar_{date_iso}.pdf")
    if pdf_url:
        return _download_pdf(session, pdf_url, output, referer=response.url)

    master_imgs = _extract_sanchar_pages(soup, response.url, response.text)
    if not master_imgs:
        raise RuntimeError("Sanchar: no page images or PDF link found")

    print(f"🔎 Found {len(master_imgs)} pages — downloading concurrently...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        items = list(
            pool.map(
                lambda pair: _download_sanchar_image(pair[0], pair[1], response.url),
                master_imgs,
            )
        )
    return _images_to_pdf(items, output, "sanchar")


def download_swadhikar():
    d = today_ist()
    session = build_session()
    root_url = "https://www.swadhikar.in/epaper/"

    print("=" * 60)
    print(f"📰 SWADHIKAR — {d:%Y-%m-%d}")
    print("=" * 60)

    response, soup = _page(session, root_url)
    pdf_url = _find_pdf_link(soup, response.url)
    if not pdf_url:
        raise RuntimeError("Swadhikar: Full PDF link not found (publisher /epaper/ directory is empty)")

    if not matches_date(pdf_url, d) and not matches_date(response.text, d):
        raise RuntimeError(f"Swadhikar: PDF does not match today's date ({d:%Y-%m-%d})")

    output = Path(f"Swadhikar_{d:%Y-%m-%d}.pdf")
    return _download_pdf(session, pdf_url, output, referer=response.url)


if __name__ == "__main__":
    for scraper in (
        download_dinalipi,
        download_odisha_bhaskar,
        download_sanchar,
        download_swadhikar,
    ):
        scraper()
