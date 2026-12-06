"""Unit tests for OCR parsing (text-level) and the auto-match classifier.

These test parse_receipt() with realistic OCR text from Malaysian bank
transfer receipts (Maybank2u, TNG eWallet, RHB, Boost style) plus the
classify_signup duplicate/amount logic against a temp database.
"""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ocr
from ocr import parse_receipt


class TestParseAmount(unittest.TestCase):
    def test_maybank_rm_prefix(self):
        text = "Maybank2u\nTransfer Successful\nRM 15.00\nDate: 06/12/2026 21:04\nRef: 341230001234"
        self.assertEqual(parse_receipt(text)["amount"], 15.0)

    def test_tng_negative_style(self):
        text = "TNG eWallet\nTransfer Successful\n- RM 10.00\nBalance RM 45.30\nTo: PaidLah Club\nTransaction ID 828190808061"
        self.assertEqual(parse_receipt(text)["amount"], 10.0)

    def test_bare_amount_line(self):
        text = "RHB Now\nTransfer Berjaya\n10.00\nRecipient: AJK KELAB SILAT"
        self.assertEqual(parse_receipt(text)["amount"], 10.0)

    def test_amount_with_comma(self):
        text = "RM 1,250.00\nBerjaya"
        self.assertEqual(parse_receipt(text)["amount"], 1250.0)

    def test_amount_none_when_absent(self):
        self.assertIsNone(parse_receipt("hello world 123456")["amount"])

    def test_prefers_repeated_amount(self):
        # TNG prints amount twice; balance appears once and is different
        text = "Transfer Successful\nRM 12.00\nRM 12.00\nBalance RM 88.00"
        self.assertEqual(parse_receipt(text)["amount"], 12.0)


class TestParseReference(unittest.TestCase):
    def test_ref_colon(self):
        text = "Ref: 341230001234\nRM 15.00"
        self.assertEqual(parse_receipt(text)["reference"], "341230001234")

    def test_reference_no(self):
        self.assertEqual(parse_receipt("Reference no: 88123456\nRM 5")["reference"], "88123456")

    def test_trans_id(self):
        self.assertEqual(parse_receipt("Transaction ID: 828190808061")["reference"], "828190808061")

    def test_no_ruujukan(self):
        self.assertEqual(parse_receipt("No rujukan: 9911002233\nBerjaya")["reference"], "9911002233")

    def test_no_reference(self):
        self.assertIsNone(parse_receipt("RM 10.00 successful")["reference"])

    def test_ignores_phone_like_short(self):
        self.assertIsNone(parse_receipt("RM 10.00\nTel: 0123456789")["reference"])


class TestParseDatetime(unittest.TestCase):
    def test_slash_date_with_time(self):
        text = "RM 15.00\n06/12/2026 21:04"
        self.assertEqual(parse_receipt(text)["datetime"], "2026-12-06 21:04")

    def test_ampm_time(self):
        text = "12/09/2026 11:30 PM\nRM 10.00"
        self.assertEqual(parse_receipt(text)["datetime"], "2026-09-12 23:30")

    def test_dash_date_only(self):
        self.assertEqual(parse_receipt("05-12-2026\nRM 1.00")["datetime"], "2026-12-05")

    def test_word_date(self):
        self.assertEqual(parse_receipt("6 Dec 2026\nRM 2.00")["datetime"], "2026-12-06")

    def test_none(self):
        self.assertIsNone(parse_receipt("RM 3.00")["datetime"])


class TestParseRecipient(unittest.TestCase):
    def test_to_name(self):
        self.assertEqual(parse_receipt("To: PaidLah Club\nRM 10.00")["recipient"], "PaidLah Club")

    def test_paid_to(self):
        self.assertEqual(parse_receipt("Paid to NURUL AISYAH\nRM 5.00")["recipient"], "NURUL AISYAH")

    def test_kepada(self):
        self.assertEqual(parse_receipt("Kepada: Kelab Silat Cekak\nRM 15.00")["recipient"], "Kelab Silat Cekak")


class TestLooksLikeReceipt(unittest.TestCase):
    def test_status_word(self):
        self.assertTrue(parse_receipt("Transfer Successful\nRM 10.00")["looks_like_receipt"])

    def test_amount_plus_ref(self):
        self.assertTrue(parse_receipt("RM 10.00\nRef: 123456789")["looks_like_receipt"])

    def test_random_text(self):
        self.assertFalse(parse_receipt("hello this is a cat photo")["looks_like_receipt"])


class TestClassify(unittest.TestCase):
    """classify_signup against an in-memory DB with the app's schema."""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        from app import SCHEMA
        self.db.executescript(SCHEMA)
        self.db.execute(
            "INSERT INTO events (code, name, date, fee, passcode, expected_recipient, created_at) "
            "VALUES ('abcd1234', 'Test', '2026-12-06', 20.0, '1234', 'AJK KELAB SILAT', '2026-11-01')")
        self.ev = self.db.execute("SELECT * FROM events").fetchone()

    def _insert(self, **kw):
        cols = dict(event_id=self.ev["id"], name="Aiman", matric="A123", phone="012345",
                    status="pending", note=None, created_at="2026-12-06", token=None,
                    receipt_path=None, receipt_hash=None, receipt_phash=None,
                    ocr_amount=None, ocr_reference=None, ocr_datetime=None,
                    ocr_recipient=None, ocr_account=None, ocr_format=None,
                    ocr_raw_text=None, refund_amount=None, refunded_at=None)
        cols.update(kw)
        keys = ", ".join(cols)
        marks = ", ".join("?" for _ in cols)
        cur = self.db.execute(f"INSERT INTO signups ({keys}) VALUES ({marks})",
                              tuple(cols.values()))
        self.db.commit()
        return self.db.execute("SELECT * FROM signups WHERE id = ?", (cur.lastrowid,)).fetchone()

    def test_amount_match_paid(self):
        from app import classify_signup
        s = self._insert(receipt_path="a.jpg", ocr_amount=20.0,
                         ocr_recipient="AJK KELAB SILAT CEKAK")
        self.assertEqual(classify_signup(self.db, s, self.ev)[0], "paid")

    def test_wrong_amount_is_now_partial(self):
        from app import classify_signup
        s = self._insert(receipt_path="a.jpg", ocr_amount=10.0)
        status, note = classify_signup(self.db, s, self.ev)
        self.assertEqual(status, "partial")
        self.assertIn("10.00", note)

    def test_overpaid(self):
        from app import classify_signup
        s = self._insert(receipt_path="a.jpg", ocr_amount=25.0)
        status, note = classify_signup(self.db, s, self.ev)
        self.assertEqual(status, "overpaid")
        self.assertIn("25.00", note)

    def test_duplicate_image(self):
        from app import classify_signup
        self._insert(name="Ali", matric="B1", receipt_path="a.jpg", receipt_hash="HASH1",
                     ocr_amount=20.0, ocr_recipient="AJK KELAB SILAT")
        s2 = self._insert(name="Abu", matric="B2", receipt_path="b.jpg", receipt_hash="HASH1",
                          ocr_amount=20.0, ocr_recipient="AJK KELAB SILAT")
        status, note = classify_signup(self.db, s2, self.ev)
        self.assertEqual(status, "mismatch")
        self.assertIn("Ali", note)

    def test_duplicate_reference(self):
        from app import classify_signup
        self._insert(name="Ali", matric="B1", receipt_path="a.jpg", receipt_hash="H1",
                     ocr_amount=20.0, ocr_reference="REF12345",
                     ocr_recipient="AJK KELAB SILAT")
        s2 = self._insert(name="Abu", matric="B2", receipt_path="b.jpg", receipt_hash="H2",
                          ocr_amount=20.0, ocr_reference="REF12345",
                          ocr_recipient="AJK KELAB SILAT")
        status, note = classify_signup(self.db, s2, self.ev)
        self.assertEqual(status, "mismatch")
        self.assertIn("Ali", note)

    def test_edited_screenshot_detected(self):
        from app import classify_signup
        # same perceptual hash but different file bytes -> edited/re-used image
        ph = "0" * 15 + "1"
        self._insert(name="Ali", matric="B1", receipt_path="a.jpg", receipt_hash="H1",
                     receipt_phash=ph, ocr_amount=20.0, ocr_recipient="AJK KELAB SILAT")
        s2 = self._insert(name="Abu", matric="B2", receipt_path="b.jpg", receipt_hash="H2",
                          receipt_phash=ph, ocr_amount=20.0, ocr_recipient="AJK KELAB SILAT")
        status, note = classify_signup(self.db, s2, self.ev)
        self.assertEqual(status, "mismatch")
        self.assertIn("Ali", note)

    def test_wrong_recipient(self):
        from app import classify_signup
        s = self._insert(receipt_path="a.jpg", ocr_amount=20.0,
                         ocr_recipient="RANDOM SHOPPER SDN BHD")
        status, note = classify_signup(self.db, s, self.ev)
        self.assertEqual(status, "mismatch")
        self.assertIn("RANDOM", note)

    def test_right_recipient_ok(self):
        from app import classify_signup
        s = self._insert(receipt_path="a.jpg", ocr_amount=20.0,
                         ocr_recipient="KELAB SILAT AJK")
        self.assertEqual(classify_signup(self.db, s, self.ev)[0], "paid")

    def test_wrong_account(self):
        from app import classify_signup
        # expected recipient given as an account number, receipt has no name
        self.db.execute("UPDATE events SET expected_recipient = '12345678901234' WHERE id = ?",
                        (self.ev["id"],))
        self.ev = self.db.execute("SELECT * FROM events WHERE id = ?", (self.ev["id"],)).fetchone()
        s = self._insert(receipt_path="a.jpg", ocr_amount=20.0, ocr_account="99988877766655")
        status, note = classify_signup(self.db, s, self.ev)
        self.assertEqual(status, "mismatch")
        self.assertIn("99988877766655", note)

    def test_account_with_matching_name_not_flagged(self):
        from app import classify_signup
        # CIMB-style receipt: correct recipient name PLUS an account number.
        # The name is the primary signal; the account must not be compared
        # against the committee's free-text name.
        s = self._insert(receipt_path="a.jpg", ocr_amount=20.0,
                         ocr_recipient="KELAB SILAT CEKAK UTM",
                         ocr_account="12345678901234")
        self.assertEqual(classify_signup(self.db, s, self.ev)[0], "paid")

    def test_no_recipient_info_not_flagged(self):
        from app import classify_signup
        # OCR found neither recipient nor account -> cannot verify, not flagged
        s = self._insert(receipt_path="a.jpg", ocr_amount=20.0)
        self.assertEqual(classify_signup(self.db, s, self.ev)[0], "paid")

    def test_stale_receipt(self):
        from app import classify_signup
        s = self._insert(receipt_path="a.jpg", ocr_amount=20.0,
                         ocr_recipient="AJK KELAB SILAT", ocr_datetime="2025-01-01 10:00")
        status, note = classify_signup(self.db, s, self.ev)
        self.assertEqual(status, "mismatch")
        self.assertIn("2025-01-01", note)

    def test_unreadable_receipt_needs_human(self):
        from app import classify_signup
        s = self._insert(receipt_path="a.jpg", ocr_amount=None, ocr_reference="REF1")
        status, note = classify_signup(self.db, s, self.ev)
        self.assertEqual(status, "mismatch")

    def test_committee_decision_sticks(self):
        from app import classify_signup
        s = self._insert(receipt_path="a.jpg", ocr_amount=99.0, status="approved")
        self.assertEqual(classify_signup(self.db, s, self.ev)[0], "approved")

    def test_refunded_sticks(self):
        from app import classify_signup
        s = self._insert(receipt_path="a.jpg", ocr_amount=20.0, status="refunded",
                         refund_amount=25.0)
        self.assertEqual(classify_signup(self.db, s, self.ev)[0], "refunded")



class TestImageHash(unittest.TestCase):
    def test_hash_stable(self):
        self.assertEqual(ocr.image_hash(b"abc"), ocr.image_hash(b"abc"))
        self.assertNotEqual(ocr.image_hash(b"abc"), ocr.image_hash(b"abd"))


class TestPerceptualHash(unittest.TestCase):
    def _img(self, lines, size=(500, 900)):
        import io
        from PIL import Image, ImageDraw
        img = Image.new("RGB", size, "white")
        d = ImageDraw.Draw(img)
        y = 30
        for line in lines:
            d.text((30, y), line, fill="black")
            y += 42
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()

    def test_same_image_same_hash(self):
        data = self._img(["Receipt", "RM 20.00"])
        self.assertEqual(ocr.perceptual_hash(data), ocr.perceptual_hash(data))

    def test_reencoded_image_close_hash(self):
        import io
        from PIL import Image
        data = self._img(["Receipt", "RM 20.00", "Ref: 123456789", "To: AJK KELAB SILAT CEKAK"])
        img = Image.open(io.BytesIO(data)).convert("L")
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=60)
        d1, d2 = ocr.perceptual_hash(data), ocr.perceptual_hash(buf.getvalue())
        self.assertLessEqual(ocr.phash_distance(d1, d2), 12)

    def test_different_images_far_hash(self):
        a = self._img(["Receipt", "RM 20.00", "Ref: 123456789", "To: AJK KELAB SILAT CEKAK"])
        b = self._img(["A completely different layout of a transfer receipt with lots of text lines here",
                       "Amount RM 35.50", "Date 06/12/2026", "Ref 998877665544",
                       "Recipient RANDOM SHOPPER SDN BHD KUALA LUMPUR MALAYSIA"], size=(400, 700))
        d = ocr.phash_distance(ocr.perceptual_hash(a), ocr.perceptual_hash(b))
        self.assertIsNotNone(d)
        self.assertGreater(d, 10)


class TestFormatDetection(unittest.TestCase):
    def test_rytbank_format(self):
        from ocr import parse_receipt
        for text in ("RytBank\nRM 10.00", "Ryt Bank\nRM 10.00",
                     "RYTBANK\nRM 10.00", "rytbank\nRM 10.00"):
            self.assertEqual(parse_receipt(text)["format"], "RytBank")

    def test_rytbank_receipt_end_to_end(self):
        from ocr import parse_receipt
        r = parse_receipt("RytBank Transfer\nBerjaya\nRM 10.00\n"
                          "06/12/2026 16:50\nRef: 241206001234")
        self.assertEqual(r["format"], "RytBank")
        self.assertEqual(r["amount"], 10.0)
        self.assertEqual(r["reference"], "241206001234")
        self.assertEqual(r["datetime"], "2026-12-06 16:50")


    def test_parse_formats(self):
        from ocr import parse_receipt
        self.assertEqual(parse_receipt("Maybank2u\nRM 10")["format"], "Maybank2u")
        self.assertEqual(parse_receipt("CIMB Clicks\nRM 10")["format"], "CIMB")
        self.assertEqual(parse_receipt("Touch n Go eWallet\nRM 10")["format"], "TNG eWallet")
        self.assertEqual(parse_receipt("DuitNow Transfer\nRM 10")["format"], "DuitNow")
        self.assertIsNone(parse_receipt("Unknown Bank\nRM 10")["format"])

    def test_parse_account(self):
        from ocr import parse_receipt
        self.assertEqual(parse_receipt("Recipient Account: 12345678901234")["account"], "12345678901234")
        self.assertIsNone(parse_receipt("Amount: RM 10.00")["account"])

    def test_reference_variants(self):
        from ocr import parse_receipt
        self.assertEqual(parse_receipt("Reference Number: 881234567")["reference"], "881234567")
        self.assertEqual(parse_receipt("ID Transaksi: 828190808061234")["reference"], "828190808061234")
        self.assertEqual(parse_receipt("Ref.341230001234567")["reference"], "341230001234567")


    def test_rytbank_rujukan_reference(self):
        from ocr import parse_receipt
        r = parse_receipt("RytBank\nRM 20.00\nRujukan: 556677889900\n06/12/2026 16:50")
        self.assertEqual(r["reference"], "556677889900")
        self.assertEqual(r["datetime"], "2026-12-06 16:50")

    def test_rytbank_label_split_lines(self):
        from ocr import parse_receipt
        # OCR splits "Reference No:" and the value across two lines
        r = parse_receipt("RytBank\nRM 20.00\nReference\nNo: 556677889900\n06/12/2026")
        self.assertEqual(r["reference"], "556677889900")

    def test_rytbank_txn_ref(self):
        from ocr import parse_receipt
        r = parse_receipt("RytBank\nRM 20.00\nTxn Ref: 556677889900\n06/12/2026")
        self.assertEqual(r["reference"], "556677889900")

    def test_spaced_date_ocr(self):
        from ocr import parse_receipt
        # OCR renders separators with spaces: "06 / 12 / 2026 16:50"
        r = parse_receipt("RytBank\nRM 20.00\nRef: 556677889900\n06 / 12 / 2026 16:50")
        self.assertEqual(r["reference"], "556677889900")
        self.assertEqual(r["datetime"], "2026-12-06 16:50")


class TestDateTimeAndRefVariants(unittest.TestCase):
    """Regression: labelled Time lines, Txn/Receipt ids and bare reference
    digits must fill the transfer-time and reference fields."""

    def test_labelled_date_and_time_merged(self):
        from ocr import parse_receipt
        r = parse_receipt("DuitNow\nRM 10.00\nDate: 06/12/2026\nTime: 16:50\nRef: 241206001234")
        self.assertEqual(r["datetime"], "2026-12-06 16:50")

    def test_labelled_time_pm(self):
        from ocr import parse_receipt
        r = parse_receipt("DuitNow\nRM 10.00\n06/12/2026\nTime: 9:30 PM\nRef: 241206001234")
        self.assertEqual(r["datetime"], "2026-12-06 21:30")

    def test_bare_time_line_merged(self):
        from ocr import parse_receipt
        r = parse_receipt("DuitNow\nRM 10.00\n06/12/2026\n16:50\nRef: 241206001234")
        self.assertEqual(r["datetime"], "2026-12-06 16:50")

    def test_txn_id_reference(self):
        from ocr import parse_receipt
        r = parse_receipt("DuitNow\nRM 10.00\n06/12/2026 16:50\nTxn ID: 5544332211")
        self.assertEqual(r["reference"], "5544332211")

    def test_receipt_no_reference(self):
        from ocr import parse_receipt
        r = parse_receipt("DuitNow\nRM 10.00\n06/12/2026 16:50\nReceipt No: 7788990011")
        self.assertEqual(r["reference"], "7788990011")

    def test_bare_digit_run_reference(self):
        from ocr import parse_receipt
        r = parse_receipt("DuitNow\nRM 10.00\n06/12/2026 16:50\n440123456789")
        self.assertEqual(r["reference"], "440123456789")

    def test_amount_not_reference(self):
        from ocr import parse_receipt
        r = parse_receipt("DuitNow\nRM 10.00\n06/12/2026 16:50\nTo: NMM")
        self.assertIsNone(r["reference"])


class TestDuitNowBrandAndGarbledRef(unittest.TestCase):
    """Regression: DuitNow receipts must not yield the network brand as the
    recipient, and garbled reference labels ("ERENCEID") must not be stored
    as reference numbers."""

    def test_brand_only_not_recipient(self):
        from ocr import parse_receipt
        r = parse_receipt("DuitNow\nTransfer\nTo DuitNow\nRM 10.00\nReference ID: 241206001234")
        self.assertIsNone(r["recipient"])
        self.assertEqual(r["reference"], "241206001234")

    def test_brand_stripped_keeps_payee(self):
        from ocr import parse_receipt
        r = parse_receipt("DuitNow\nTransfer\nTo: DuitNow NMM\nRM 10.00\nRef: 556677889900")
        self.assertEqual(r["recipient"], "NMM")

    def test_garbled_ref_falls_back_to_digits(self):
        from ocr import parse_receipt
        r = parse_receipt("DuitNow\nRM 10.00\nReference ID: ERENCEID 440123456789")
        self.assertEqual(r["reference"], "440123456789")

    def test_garbled_ref_no_digits_skipped(self):
        from ocr import parse_receipt
        # no digit run anywhere → no reference, not the garbled label
        r = parse_receipt("DuitNow\nRM 10.00\nReference ID: ERENCEID")
        self.assertIsNone(r["reference"])

    def test_alpha_ref_with_digits_still_kept(self):
        from ocr import parse_receipt
        r = parse_receipt("Boost\nRef: AB12CD345\nRM 10.00")
        self.assertEqual(r["reference"], "AB12CD345")


if __name__ == "__main__":
    unittest.main(verbosity=2)
