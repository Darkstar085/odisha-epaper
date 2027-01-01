import io
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import pymupdf
from bs4 import BeautifulSoup
from PIL import Image

import pdf_utils
import state as state_mod
import telegram_uploader
from scrapers import additional, common, dharitri, sambad


class TestState(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_file = Path(self.tmp.name) / "state.json"
        self.patch = mock.patch.object(state_mod, "STATE_FILE", self.state_file)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_load_corrupt_returns_empty(self):
        self.state_file.write_text("{broken json", encoding="utf-8")
        self.assertEqual(state_mod.load_state(), {"sent": {}, "hashes": {}})

    def test_latest_only_prunes_old_editions_and_hashes(self):
        raw = {
            "sent": {
                "samaja:2026-12-31": {"sha256": "oldhash"},
                "samaja:2027-01-01": {"sha256": "newhash"},
            },
            "hashes": {"oldhash": "samaja:2026-12-31", "newhash": "samaja:2027-01-01"},
        }
        self.state_file.write_text(json.dumps(raw), encoding="utf-8")
        loaded = state_mod.load_state()
        self.assertEqual(list(loaded["sent"]), ["samaja:2027-01-01"])
        self.assertEqual(loaded["hashes"], {"newhash": "samaja:2027-01-01"})

    def test_record_sent_keeps_shared_hash_owned_by_other_paper(self):
        st = {
            "sent": {
                "samaja:2026-12-31": {"sha256": "shared"},
                "sambad:2026-12-31": {"sha256": "shared"},
            },
            "hashes": {"shared": "samaja:2026-12-31"},
        }
        state_mod.record_sent(st, "Samaja", "2027-01-01", "fresh", pages=20, size_mb=30.123)
        self.assertEqual(st["hashes"]["shared"], "sambad:2026-12-31")
        self.assertEqual(st["hashes"]["fresh"], "samaja:2027-01-01")
        self.assertEqual(st["sent"]["samaja:2027-01-01"]["size_mb"], 30.12)


class TestPdfUtils(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_small_pdf_untouched(self):
        p = self.dir / "small.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((72, 72), "Hello")
            doc.save(p)
        out, changed = pdf_utils.compress_pdf_for_upload(str(p))
        self.assertFalse(changed)
        self.assertEqual(out, str(p))

    def test_vector_pdf_preserves_text_and_converts_rgb_image(self):
        p = self.dir / "vec.pdf"
        im = Image.new("RGB", (600, 600), (20, 120, 220))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        with pymupdf.open() as doc:
            page = doc.new_page(width=600, height=800)
            page.insert_text((40, 40), "Odia vector text check")
            page.insert_image(pymupdf.Rect(50, 100, 350, 400), stream=buf.getvalue())
            # Store raw uncompressed RGB so stream exceeds MIN_RECOMPRESS_BYTES
            xref = page.get_images(full=True)[0][0]
            doc.update_stream(xref, im.tobytes(), compress=False)
            doc.xref_set_key(xref, "Filter", "null")
            doc.save(p, deflate=False)

        before = pdf_utils.pdf_size_mb(p)
        out, changed = pdf_utils.compress_pdf_for_upload(str(p), trigger_mb=0.0, target_mb=0.2)
        self.assertTrue(changed)
        self.assertLess(pdf_utils.pdf_size_mb(out), before)
        with pymupdf.open(out) as doc:
            self.assertEqual(doc.page_count, 1)
            self.assertIn("Odia vector text check", doc[0].get_text("text"))

    def test_fullpage_raster_detected_and_skips_bad_image_safely(self):
        p = self.dir / "raster.pdf"
        im = Image.effect_noise((1200, 1600), 30).convert("RGB")
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=95)
        with pymupdf.open() as doc:
            page = doc.new_page(width=1200, height=1600)
            page.insert_image(page.rect, stream=buf.getvalue())
            doc.save(p)
        self.assertTrue(pdf_utils._is_fullpage_raster_pdf(p))
        with mock.patch.object(pdf_utils.Image, "frombytes", side_effect=OSError("bad image")):
            out, _ = pdf_utils.compress_pdf_for_upload(str(p), trigger_mb=0.0, target_mb=0.1)
        with pymupdf.open(out) as doc:
            self.assertEqual(doc.page_count, 1)


class TestTelegramUploader(unittest.TestCase):
    def test_redact_token_literal_encoded_and_path(self):
        token = "123456:ABC-DEF_ghi"
        raw = f"Error at https://api.telegram.org/bot{token}/sendDocument?t=123456%3AABC-DEF_ghi"
        redacted = telegram_uploader._redact_token(raw, token)
        self.assertNotIn(token, redacted)
        self.assertNotIn("123456%3AABC-DEF_ghi", redacted)
        self.assertIn("/bot***/", redacted)

    def test_rejects_file_at_or_above_50mb(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "big.pdf"
            p.write_bytes(b"%PDF")
            with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "1:abc", "TELEGRAM_CHAT_ID": "@c"}):
                with mock.patch.object(telegram_uploader.os.path, "getsize", return_value=50 * 1024 * 1024):
                    self.assertFalse(telegram_uploader.send_pdf_to_telegram(str(p), "cap"))

    def test_honors_retry_after_on_429(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "ok.pdf"
            p.write_bytes(b"%PDF")
            r429 = mock.Mock(ok=False, status_code=429, text="Too Many Requests")
            r429.json.return_value = {"parameters": {"retry_after": 4}}
            r200 = mock.Mock(ok=True, status_code=200, text='{"ok":true}')
            r200.json.return_value = {"ok": True}
            fake_session = mock.Mock()
            fake_session.post.side_effect = [r429, r200]
            fake_session.__enter__ = mock.Mock(return_value=fake_session)
            fake_session.__exit__ = mock.Mock(return_value=False)
            with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "1:abc", "TELEGRAM_CHAT_ID": "@c"}):
                with mock.patch.object(telegram_uploader, "build_session", return_value=fake_session):
                    with mock.patch.object(telegram_uploader.time, "sleep") as sleep_mock:
                        self.assertTrue(telegram_uploader.send_pdf_to_telegram(str(p), "cap"))
                        sleep_mock.assert_called_once_with(5)


class TestScrapers(unittest.TestCase):
    def test_matches_date_formats(self):
        dt = datetime(2027, 1, 1)
        self.assertTrue(common.matches_date("Edition 2027-01-01", dt))
        self.assertTrue(common.matches_date("01/01/2027", dt))
        self.assertTrue(common.matches_date("1 Jan, 2027", dt))
        self.assertFalse(common.matches_date("2026-12-31", dt))

    def test_sambad_does_not_grab_wrong_city_ced(self):
        fake_session = mock.Mock()
        resp = mock.Mock()
        resp.text = '<a href="/?ced=99">Cuttack</a><span>Bhubaneswar</span>'
        resp.raise_for_status = mock.Mock()
        fake_session.get.return_value = resp
        with self.assertRaises(RuntimeError):
            sambad._find_bhubaneswar_ced(fake_session, "01/01/2027")

    def test_dharitri_dedups_by_url_and_avoids_substring_page_bonus(self):
        html = """
        <img src="https://dharitriepaper.in/uploads/2027_photo.jpg">
        <script>var u = "https://dharitriepaper.in/uploads/2027_photo.jpg";</script>
        <img src="https://dharitriepaper.in/uploads/epaper_01.jpg">
        <script>var v = "https://dharitriepaper.in/uploads/epaper_01.jpg";</script>
        """
        cands = dharitri.image_candidates(html, "https://dharitriepaper.in/", 1)
        by_url = {u: score for score, u, _ in cands}
        self.assertEqual(len(cands), len(by_url))
        self.assertGreater(
            by_url["https://dharitriepaper.in/uploads/epaper_01.jpg"],
            by_url["https://dharitriepaper.in/uploads/2027_photo.jpg"],
        )

    def test_sanchar_recovers_missing_thumbnail_page_from_og_image(self):
        html = """
        <a class="pagethumb" href="https://epaper.sanchar.live/edition/bhubaneswar/2027-01-01">
          <img src="https://epaper.sanchar.live/assets/public/epaper/edition/012027/p1_page_master.jpg">
        </a>
        <a class="pagethumb" href="https://epaper.sanchar.live/edition/bhubaneswar/2027-01-01/page/2">
          <img src="https://epaper.sanchar.live/assets/public/epaper/thumbnail/012027/p2.jpg">
        </a>
        """
        p2_html = '<meta property="og:image" content="https://epaper.sanchar.live/assets/public/epaper/edition/012027/p2.jpg">'
        p2_soup = BeautifulSoup(p2_html, "html.parser")
        with mock.patch.object(additional, "_page", return_value=(mock.Mock(), p2_soup)):
            pages = additional._extract_sanchar_pages(
                mock.Mock(),
                BeautifulSoup(html, "html.parser"),
                "https://epaper.sanchar.live/edition/bhubaneswar/2027-01-01",
                html,
            )
        self.assertEqual(
            pages,
            [
                (1, "https://epaper.sanchar.live/assets/public/epaper/edition/012027/p1_page_master.jpg"),
                (2, "https://epaper.sanchar.live/assets/public/epaper/edition/012027/p2.jpg"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
