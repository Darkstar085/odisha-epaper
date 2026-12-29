import hashlib
import os
import sys

import pymupdf

from pdf_utils import compress_pdf_for_upload, split_pdf_for_upload
from scrapers.additional import (
    download_dinalipi,
    download_odisha_bhaskar,
    download_sanchar,
    download_swadhikar,
)
from scrapers.common import configure_utf8_stdio, today_ist
from scrapers.dharitri import download_dharitri
from scrapers.pragativadi import download_pragativadi
from scrapers.prameya import download_prameya
from scrapers.samaja import download_samaja
from scrapers.sambad import download_sambad
from state import (
    already_sent,
    edition_key,
    hash_owner,
    load_state,
    record_sent,
    save_state,
)
from telegram_uploader import build_caption, send_pdf_to_telegram


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pdf_page_count(path):
    with pymupdf.open(path) as doc:
        return doc.page_count


def main():
    configure_utf8_stdio()
    today = today_ist().strftime("%Y-%m-%d")
    state = load_state()
    succeeded, skipped, failed = [], [], []

    scrapers = [
        ("Samaja", download_samaja),
        ("Sambad", download_sambad),
        ("Dharitri", download_dharitri),
        ("Pragativadi", download_pragativadi),
        ("Prameya", download_prameya),
        ("Dinalipi", download_dinalipi),
        ("Odisha Bhaskar", download_odisha_bhaskar),
        ("Sanchar", download_sanchar),
        ("Swadhikar", download_swadhikar),
    ]

    print("=" * 64)
    print(f"📰 ODISHA E-PAPER PIPELINE — {today}")
    print("=" * 64)

    for name, scraper_fn in scrapers:
        key = edition_key(name, today)

        print()
        print("=" * 64)
        print(f"📰 {name.upper()} — {today}")
        print("=" * 64)

        if already_sent(state, name, today):
            record = state["sent"][key]
            print("⏭ Already sent — skipping download.")
            print(f"   Key: {key}")
            print(f"   SHA256: {record.get('sha256', 'unknown')}")
            skipped.append(name)
            continue

        print(f"📥 Starting download for {name}...")
        pdf_file = None
        upload_files = []

        try:
            pdf_file = scraper_fn()

            if not pdf_file or not os.path.exists(pdf_file):
                print(f"❌ Failed to generate PDF for {name}.")
                failed.append(f"{name}: no PDF generated")
                continue

            pages = _pdf_page_count(pdf_file)
            if pages < 1:
                raise RuntimeError(f"{name}: generated PDF contains no pages")
            pdf_file, _ = compress_pdf_for_upload(pdf_file)

            pdf_hash = sha256_file(pdf_file)
            size_mb = os.path.getsize(pdf_file) / (1024 * 1024)

            print(f"🔐 SHA-256: {pdf_hash}")
            print(f"📦 File size: {size_mb:.2f} MB ({pages or '?'} pages)")

            owner = hash_owner(state, pdf_hash)
            if owner:
                print(f"⏭ Exact PDF already sent under: {owner}")
                record_sent(
                    state,
                    name,
                    today,
                    pdf_hash,
                    pages=pages,
                    size_mb=size_mb,
                    uploader="duplicate-skip",
                    duplicate_of=owner,
                )
                skipped.append(name)
                continue

            upload_files = split_pdf_for_upload(pdf_file)
            total_parts = len(upload_files)

            print("📤 Uploading to Telegram...")
            all_ok = True
            for idx, part_path in enumerate(upload_files, 1):
                label = name if total_parts == 1 else f"{name} (Part {idx}/{total_parts})"
                caption = build_caption(label, today)
                if not send_pdf_to_telegram(part_path, caption):
                    all_ok = False
                    break

            if all_ok:
                record_sent(
                    state,
                    name,
                    today,
                    pdf_hash,
                    pages=pages,
                    size_mb=size_mb,
                    uploader="bot",
                )
                print(f"💾 Delivery state saved: {key}")
                succeeded.append(name)
            else:
                print("⚠ Upload failed; edition will be retried next run.")
                failed.append(f"{name}: upload failed")

        except Exception as exc:
            print(f"❌ {name} failed: {type(exc).__name__}: {exc}")
            print("   Edition is NOT marked as sent; next run can retry.")
            failed.append(f"{name}: {exc}")

        finally:
            for temp_path in set([pdf_file, *upload_files]):
                if temp_path and os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                        print(f"🧹 Removed temporary PDF: {temp_path}")
                    except OSError as exc:
                        print(f"⚠ Could not remove {temp_path}: {exc}")

    print()
    print("=" * 64)
    print(f"📊 SUMMARY — Succeeded: {len(succeeded)} | Skipped: {len(skipped)} | Failed: {len(failed)}")
    if failed:
        for item in failed:
            print(f"   ✗ {item}")
        sys.exit(1)


if __name__ == "__main__":
    main()
