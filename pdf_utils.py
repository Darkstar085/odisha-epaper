import os
from pathlib import Path
import pymupdf

COMPRESS_TRIGGER_MB = 48.0
TARGET_SAFE_MB = 45.0
MAX_BOT_API_MB = 49.25


def pdf_size_mb(path):
    return Path(path).stat().st_size / (1024 * 1024)


def _save_optimized(source, dest):
    try:
        source.subset_fonts()
    except Exception:
        pass
    source.save(
        dest,
        garbage=4,
        clean=True,
        deflate=True,
        deflate_images=True,
        deflate_fonts=True,
        use_objstms=True,
    )


def compress_pdf_for_upload(pdf_path, trigger_mb=COMPRESS_TRIGGER_MB, target_mb=TARGET_SAFE_MB, max_mb=MAX_BOT_API_MB):
    path = Path(pdf_path)
    original_size = pdf_size_mb(path)

    if original_size <= trigger_mb:
        return str(path), False

    attempts = (
        (220, 78),
        (195, 74),
        (170, 68),
        (150, 62),
    )
    ratio = target_mb / original_size
    start_idx = 0 if ratio >= 0.85 else (1 if ratio >= 0.72 else 2)

    best_path = path
    best_size = original_size

    for dpi, quality in attempts[start_idx:]:
        label = f"{dpi}dpi_q{quality}"
        temp = path.with_name(f".{path.stem}_compressed_{label}.pdf")
        source = pymupdf.open(path)
        try:
            page_count = source.page_count
            source.rewrite_images(
                dpi_threshold=dpi + 10,
                dpi_target=dpi,
                quality=quality,
                lossy=True,
                lossless=True,
                bitonal=False,
                color=True,
                gray=True,
            )
            _save_optimized(source, temp)
        finally:
            source.close()

        try:
            candidate_size = pdf_size_mb(temp)
            if candidate_size < best_size:
                with pymupdf.open(temp) as check:
                    valid_pages = check.page_count == page_count
                if valid_pages:
                    if best_path != path:
                        best_path.unlink(missing_ok=True)
                    best_path = temp
                    best_size = candidate_size
                else:
                    temp.unlink(missing_ok=True)
            else:
                temp.unlink(missing_ok=True)
        except Exception:
            temp.unlink(missing_ok=True)

        if best_size <= target_mb:
            print(f"   ✓ Matched {label}: {best_size:.2f} MB (target {target_mb:.2f} MB)")
            break

    if best_path != path and best_size <= max_mb:
        os.replace(best_path, path)
        print(f"🗜 PDF compressed: {original_size:.2f} MB → {pdf_size_mb(path):.2f} MB")
        return str(path), True

    if best_path != path:
        best_path.unlink(missing_ok=True)

    print(f"⚠ PDF remains {original_size:.2f} MB after compression attempts (limit {max_mb:.2f} MB).")
    return str(path), False


def split_pdf_for_upload(pdf_path, max_mb=MAX_BOT_API_MB):
    path = Path(pdf_path)
    if pdf_size_mb(path) <= max_mb:
        return [str(path)]

    src = pymupdf.open(path)
    parts = []
    try:
        if src.page_count <= 1:
            return [str(path)]

        def _write_range(start, end):
            idx = len(parts) + 1
            out = path.with_name(f"{path.stem}_part{idx}.pdf")
            try:
                with pymupdf.open() as doc:
                    doc.insert_pdf(src, from_page=start, to_page=end)
                    _save_optimized(doc, out)
            except Exception:
                out.unlink(missing_ok=True)
                raise

            if pdf_size_mb(out) > max_mb and end > start:
                out.unlink(missing_ok=True)
                mid = (start + end) // 2
                _write_range(start, mid)
                _write_range(mid + 1, end)
            else:
                parts.append(str(out))

        try:
            mid = (src.page_count - 1) // 2
            _write_range(0, mid)
            _write_range(mid + 1, src.page_count - 1)
        except Exception:
            for p in parts:
                Path(p).unlink(missing_ok=True)
            raise
    finally:
        src.close()

    print(f"✂ Split {path.name} into {len(parts)} parts (limit {max_mb} MB)")
    return parts
