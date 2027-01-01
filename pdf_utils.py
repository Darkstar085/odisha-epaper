import io
import os
from pathlib import Path
import pymupdf
from PIL import Image

COMPRESS_TRIGGER_MB = 48.0
TARGET_SAFE_MB = 45.0
MAX_BOT_API_MB = 49.25
MIN_RECOMPRESS_BYTES = 15_000
SAFE_IMAGE_COLORSPACES = frozenset({"DeviceRGB", "DeviceGray", "DeviceCMYK", "ICCBased"})

VECTOR_ATTEMPTS = (
    (300, 85, 3200),
    (240, 80, 2800),
    (200, 75, 2400),
    (170, 68, 2000),
    (140, 62, 1700),
    (115, 55, 1450),
    (95, 48, 1200),
)

RASTER_ATTEMPTS = (
    (0, 72, 4000),
    (0, 66, 4000),
    (0, 60, 4000),
    (0, 55, 2600),
    (0, 62, 2200),
    (0, 56, 1900),
    (0, 52, 1650),
    (0, 48, 1400),
    (0, 45, 1150),
)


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


def _recompress_images_rgb(doc, target_dpi, quality, max_fullpage_width):
    xref_max_size = {}
    masked_xrefs = set()
    fullpage_xrefs = set()

    for page in doc:
        imgs = page.get_images(full=True)
        is_text_free = len(page.get_text("text").strip()) < 50
        for img in imgs:
            xref, smask = img[0], img[1]
            if smask:
                masked_xrefs.add(xref)
                masked_xrefs.add(smask)
            for rc in page.get_image_rects(xref):
                rw, rh = abs(rc.width), abs(rc.height)
                pw, ph = xref_max_size.get(xref, (0.0, 0.0))
                xref_max_size[xref] = (max(pw, rw), max(ph, rh))
                if (
                    len(imgs) == 1
                    and is_text_free
                    and rw >= 0.85 * page.rect.width
                    and rh >= 0.85 * page.rect.height
                ):
                    fullpage_xrefs.add(xref)

    seen = set()
    for page in doc:
        for img in page.get_images(full=True):
            xref, smask, w, h, bpc, cs_name = img[0], img[1], img[2], img[3], img[4], img[5]
            if xref in seen:
                continue
            seen.add(xref)

            if xref in masked_xrefs or smask != 0 or bpc != 8 or cs_name not in SAFE_IMAGE_COLORSPACES:
                continue
            if (
                doc.xref_get_key(xref, "Decode")[0] != "null"
                or doc.xref_get_key(xref, "Mask")[0] != "null"
                or doc.xref_get_key(xref, "ImageMask")[0] != "null"
            ):
                continue

            raw = doc.xref_stream_raw(xref) or b""
            if len(raw) < MIN_RECOMPRESS_BYTES:
                continue

            rw, rh = xref_max_size.get(xref, (0.0, 0.0))
            if xref in fullpage_xrefs:
                scale = min(1.0, max_fullpage_width / max(1, w))
            elif target_dpi > 0 and rw > 1 and rh > 1:
                tw = (rw / 72.0) * target_dpi
                th = (rh / 72.0) * target_dpi
                scale = min(1.0, max(tw / max(1, w), th / max(1, h)))
            else:
                scale = 1.0

            pix = None
            try:
                pix = pymupdf.Pixmap(doc, xref)
                if pix.alpha or pix.colorspace is None:
                    continue
                if pix.colorspace.n == 1:
                    mode = "L"
                else:
                    if pix.colorspace.name != "DeviceRGB":
                        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                    mode = "RGB"

                im = Image.frombytes(mode, (pix.width, pix.height), pix.samples)
                pix = None

                new_w = max(1, int(round(w * scale)))
                new_h = max(1, int(round(h * scale)))
                if scale < 0.98 and (new_w < im.width or new_h < im.height):
                    im = im.resize((new_w, new_h), Image.Resampling.LANCZOS)

                buf = io.BytesIO()
                save_kwargs = {"format": "JPEG", "quality": quality, "optimize": True, "progressive": True}
                if mode == "RGB":
                    save_kwargs["subsampling"] = 2
                im.save(buf, **save_kwargs)
                jpg = buf.getvalue()
            except Exception:
                continue
            finally:
                pix = None
            if len(jpg) + 512 >= len(raw):
                continue

            doc.update_stream(xref, jpg, compress=False)
            doc.xref_set_key(xref, "Filter", "/DCTDecode")
            doc.xref_set_key(xref, "DecodeParms", "null")
            doc.xref_set_key(xref, "Width", str(im.width))
            doc.xref_set_key(xref, "Height", str(im.height))
            doc.xref_set_key(xref, "BitsPerComponent", "8")
            doc.xref_set_key(xref, "ColorSpace", "/DeviceGray" if mode == "L" else "/DeviceRGB")
            doc.xref_set_key(xref, "Decode", "null")


def _is_fullpage_raster_pdf(path):
    with pymupdf.open(path) as doc:
        if doc.page_count == 0:
            return False
        for page in doc:
            imgs = page.get_images(full=True)
            if len(imgs) != 1 or len(page.get_text("text").strip()) >= 50:
                return False
        return True


def compress_pdf_for_upload(pdf_path, trigger_mb=COMPRESS_TRIGGER_MB, target_mb=TARGET_SAFE_MB, max_mb=MAX_BOT_API_MB):
    path = Path(pdf_path)
    original_size = pdf_size_mb(path)

    if original_size <= trigger_mb:
        return str(path), False

    if _is_fullpage_raster_pdf(path):
        ratio = target_mb / original_size
        start_idx = 0 if ratio >= 0.80 else (1 if ratio >= 0.72 else 2)
        attempts = RASTER_ATTEMPTS[start_idx:]
    else:
        attempts = VECTOR_ATTEMPTS

    best_path = path
    best_size = original_size

    for dpi, quality, max_width in attempts:
        label = f"{dpi}dpi_{max_width}w_q{quality}" if dpi else f"native_{max_width}w_q{quality}"
        temp = path.with_name(f".{path.stem}_compressed_{label}.pdf")
        source = pymupdf.open(path)
        try:
            page_count = source.page_count
            _recompress_images_rgb(source, dpi, quality, max_width)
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

    if best_path != path:
        os.replace(best_path, path)
        compressed_size = pdf_size_mb(path)
        print(f"🗜 PDF compressed: {original_size:.2f} MB → {compressed_size:.2f} MB")
        if compressed_size > max_mb:
            print(f"⚠ PDF is still {compressed_size:.2f} MB (above {max_mb:.2f} MB limit).")
        return str(path), True

    print(f"⚠ PDF remains {original_size:.2f} MB after compression attempts (limit {max_mb:.2f} MB).")
    return str(path), False
