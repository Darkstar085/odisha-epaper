import concurrent.futures
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import pymupdf
import requests
from bs4 import BeautifulSoup

from .common import DEFAULT_HEADERS, build_session, matches_date, today_ist
from .image_quality import images_to_pdf, validate_image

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
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            pages = doc.page_count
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


def download_dinalipi():
    d = today_ist()
    date_path = d.strftime("%Y-%m")
    prev_path = (d - timedelta(days=1)).strftime("%Y-%m")
    date_name = d.strftime("%d-%m-%Y")
    output = Path(f"Dinalipi_bhubaneswar_{d:%Y-%m-%d}.pdf")
    root_url = "https://www.dinalipiepaper.com/"

    print("=" * 60)
    print(f"📰 DINALIPI — BHUBANESWAR — {d:%Y-%m-%d}")
    print("=" * 60)

    with build_session() as session:
        root_response, soup = _page(session, root_url)

        candidates = []
        found_pdf = _find_pdf_link(soup, root_response.url)
        if found_pdf and (date_name in found_pdf or matches_date(found_pdf, d)):
            candidates.append(found_pdf)
        for folder in dict.fromkeys((date_path, prev_path)):
            candidates.extend([
                f"https://www.dinalipiepaper.com/media/{folder}/{date_name}.pdf",
                f"https://www.dinalipiepaper.com/media/{folder}/{date_name}-a.pdf",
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
    with build_session() as session:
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
            return images_to_pdf(items, output, "bhaskar")

    if last_error:
        raise RuntimeError(f"Odisha Bhaskar: could not access current e-paper: {last_error}") from last_error
    raise RuntimeError(f"Odisha Bhaskar: today's Bhubaneswar edition ({d:%Y-%m-%d}) not found")


def _download_sanchar_image(page_no, img_url, referer):
    with build_session() as session:
        r = session.get(img_url, headers={"Referer": referer}, timeout=(20, 90))
        r.raise_for_status()
        info = validate_image(r.content, r.headers.get("Content-Type", ""))
        if not info:
            raise RuntimeError(f"Sanchar: page {page_no} image failed validation: {img_url}")
        return page_no, r.content, info[0], info[1], info[2], r.url


def _extract_sanchar_pages(session, soup, page_url, raw_text):
    master_re = re.compile(r"/epaper/edition/[^\"'\s<>]+_page_master\.(?:png|jpe?g|webp)$", re.I)
    edition_img_re = re.compile(r"/epaper/edition/[^\"'\s<>]+\.(?:png|jpe?g|webp)$", re.I)
    base_edition = re.sub(r"/page/\d+/?$", "", page_url.rstrip("/"))
    pages = {}
    all_page_nums = set()

    for anchor in soup.select("a.pagethumb[href]"):
        href_path = urlparse(urljoin(page_url, anchor["href"])).path.rstrip("/")
        match = re.search(r"/page/(\d+)$", href_path)
        page_no = int(match.group(1)) if match else 1
        all_page_nums.add(page_no)
        img = anchor.find("img")
        src = (img.get("src") or img.get("data-src") or "") if img else ""
        full_img = urljoin(page_url, src)
        if master_re.search(urlparse(full_img).path):
            pages.setdefault(page_no, full_img)

    if all_page_nums or pages:
        current_match = re.search(r"/page/(\d+)$", urlparse(page_url).path.rstrip("/"))
        current_page = int(current_match.group(1)) if current_match else 1
        all_page_nums.add(current_page)
        if current_page not in pages:
            og = soup.find("meta", attrs={"property": "og:image"})
            og_url = urljoin(page_url, og["content"]) if og and og.get("content") else ""
            if og_url and edition_img_re.search(urlparse(og_url).path):
                pages[current_page] = og_url

        expected = list(range(1, max(all_page_nums) + 1))
        for page_no in expected:
            if page_no in pages:
                continue
            try:
                _, page_soup = _page(session, f"{base_edition}/page/{page_no}", referer=page_url)
            except requests.RequestException:
                continue
            og = page_soup.find("meta", attrs={"property": "og:image"})
            og_url = urljoin(base_edition, og["content"]) if og and og.get("content") else ""
            if og_url and edition_img_re.search(urlparse(og_url).path):
                pages[page_no] = og_url

        missing = [n for n in expected if n not in pages]
        if missing:
            raise RuntimeError(f"Sanchar: missing page(s) in thumbnail map: {missing}")
        return sorted(pages.items())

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
    root_url = "https://epaper.sanchar.live/"

    print("=" * 60)
    print(f"📰 SANCHAR — {date_iso}")
    print("=" * 60)

    with build_session() as session:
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

        master_imgs = _extract_sanchar_pages(session, soup, response.url, response.text)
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
    return images_to_pdf(items, output, "sanchar")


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
