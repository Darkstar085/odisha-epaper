import os
from pathlib import Path
import pymupdf

MAX_BOT_API_MB = 48.5


def pdf_size_mb(path):
    return Path(path).stat().st_size / (1024 * 1024)


def _save_optimized(source, dest):
    source.save(
        dest,
        garbage=4,
        clean=True,
        deflate=True,
        deflate_images=True,
        deflate_fonts=True,
        use_objstms=True,
    )


def compress_pdf_for_upload(pdf_path, max_mb=MAX_BOT_API_MB):
    path = Path(pdf_path)
    original_size = pdf_size_mb(path)

    if original_size <= max_mb:
        return str(path), False

    attempts = (
        (220, 78),
        (200, 75),
        (180, 70),
        (160, 66),
        (140, 60),
        (125, 55),
    )

    best_path = path
    best_size = original_size

    for dpi, quality in attempts:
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
                bitonal=True,
                color=True,
                gray=True,
            )
            _save_optimized(source, temp)
        finally:
            source.close()

        try:
            candidate_size = pdf_size_mb(temp)
            if candidate_size < best_size:
                check = pymupdf.open(temp)
                valid_pages = check.page_count == page_count
                check.close()
                if valid_pages:
                    if best_path != path:
                        try:
                            os.remove(best_path)
                        except OSError:
                            pass
                    best_path = temp
                    best_size = candidate_size
                else:
                    os.remove(temp)
            else:
                os.remove(temp)
        except Exception:
            try:
                os.remove(temp)
            except OSError:
                pass

        if best_size <= max_mb:
            print(f"   ✓ Matched {label}: {best_size:.2f} MB")
            break

    if best_path != path:
        os.replace(best_path, path)
        print(f"🗜 PDF compressed: {original_size:.2f} MB → {pdf_size_mb(path):.2f} MB")
        return str(path), True

    print(f"⚠ PDF remains {original_size:.2f} MB after compression attempts (limit {max_mb} MB).")
    return str(path), False
