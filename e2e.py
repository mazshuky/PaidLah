"""End-to-end smoke test: generate synthetic DuitNow-style receipt images,
run them through real OCR + the full Flask request flow (test client).

Verifies: event creation, member sign-up with receipt, auto-match to
paid/mismatch, duplicate detection, committee approve, CSV export.
"""
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

os.environ["PAIDLAH_SECRET"] = "test-secret"

from PIL import Image, ImageDraw

import app as appmod
import ocr

appmod.DB_PATH = os.path.join(appmod.BASE_DIR, "test_paidlah.db")
appmod.UPLOAD_DIR = os.path.join(appmod.BASE_DIR, "test_uploads")

TEST_DB = appmod.DB_PATH
TEST_UPLOADS = appmod.UPLOAD_DIR


def make_receipt(lines: list[str], size=(500, 900), dark=False) -> bytes:
    """Render a receipt-like image (white bg, black text) for OCR."""
    img = Image.new("RGB", size, (10, 10, 10) if dark else "white")
    d = ImageDraw.Draw(img)
    y = 30
    for line in lines:
        d.text((30, y), line, fill="white" if dark else "black")
        y += 42
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


MAYBANK_RECEIPT = [
    "Maybank2u",
    "Transfer Successful",
    "To: KELAB SILAT CEKAK UTM",
    "Amount: RM 20.00",
    "Date/Time: 06/12/2026 21:04",
    "Ref no: 341230001234567",
]

# RM 15 instead of RM 20 — partial payment case (event fee is 20)
WRONG_AMOUNT_RECEIPT = [
    "Maybank2u",
    "Transfer Successful",
    "Amount: RM 15.00",
    "Date/Time: 06/12/2026 22:10",
    "Ref no: 341230009988776",
]

# the top-up receipt that fixes the partial payment
TOPUP_RECEIPT = [
    "Maybank2u",
    "Transfer Successful",
    "To: KELAB SILAT CEKAK UTM",
    "Amount: RM 20.00",
    "Date/Time: 06/12/2026 23:10",
    "Ref no: 341230007766554",
]

CIMB_RECEIPT = [
    "CIMB Clicks",
    "Transfer Successful",
    "Recipient Name: KELAB SILAT CEKAK UTM",
    "Recipient Account: 12345678901234",
    "Amount: RM 20.00",
    "Transaction Date: 06/12/2026",
    "Reference Number: 881234567",
]

TNG_RECEIPT = [
    "Touch 'n Go eWallet",
    "Transfer Berjaya",
    "Kepada: Kelab Silat UTM",
    "RM 20.00",
    "Tarikh: 06/12/2026 21:04",
    "ID Transaksi: 828190808061234",
]

DUITNOW_RECEIPT = [
    "DuitNow Transfer",
    "Payment Successful",
    "To: KELAB SILAT CEKAK UTM",
    "RM 20.00",
    "06/12/2026 22:30",
    "Ref: 998877665544332",
]


class E2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.path.exists(TEST_DB):
            os.remove(TEST_DB)
        os.makedirs(TEST_UPLOADS, exist_ok=True)
        cls.client = appmod.app.test_client()

    @classmethod
    def tearDownClass(cls):
        if os.path.exists(TEST_DB):
            os.remove(TEST_DB)
        import shutil
        if os.path.exists(TEST_UPLOADS):
            shutil.rmtree(TEST_UPLOADS)

    def test_01_home(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"PaidLah", r.data)

    def test_02_create_event(self):
        qr = make_receipt(["FAKE QR"], size=(300, 300))
        r = self.client.post("/create", data={
            "name": "Silat Gala Night 2026",
            "date": "2026-12-20",
            "fee": "20",
            "passcode": "2468",
            "expected_recipient": "KELAB SILAT CEKAK UTM",
            "qr": (io.BytesIO(qr), "qr.png"),
        }, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/e/", r.headers["Location"])
        # creator session is authenticated → lands on dashboard directly
        r2 = self.client.get(r.headers["Location"])
        self.assertEqual(r2.status_code, 200)
        self.assertIn(b"Silat Gala Night", r2.data)
        E2E.event_code = r.headers["Location"].split("/e/")[1].split("/")[0]

    def test_03_signup_with_matching_receipt(self):
        data = make_receipt(MAYBANK_RECEIPT)
        r = self.client.post(f"/s/{E2E.event_code}", data={
            "name": "Aiman Hakim",
            "matric": "A21EC0123",
            "phone": "0123456789",
            "receipt": (io.BytesIO(data), "receipt.png"),
        }, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        token = r.headers["Location"].split("/")[-1]
        E2E.aiman_token = token
        r2 = self.client.get(r.headers["Location"])
        self.assertEqual(r2.status_code, 200)
        # should be auto-matched to Paid
        self.assertIn(b"Paid", r2.data)

    def test_04_signup_partial_payment(self):
        # RM 15 instead of RM 20 → partial
        data = make_receipt(WRONG_AMOUNT_RECEIPT)
        r = self.client.post(f"/s/{E2E.event_code}", data={
            "name": "Balqis Izzati",
            "matric": "A21EC0456",
            "phone": "0198765432",
            "receipt": (io.BytesIO(data), "receipt.png"),
        }, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        r2 = self.client.get(r.headers["Location"])
        self.assertEqual(r2.status_code, 200)
        self.assertIn(b"Partial", r2.data)
        self.assertIn(b"5.00", r2.data)  # short RM 5.00
        E2E.balqis_token = r.headers["Location"].split("/")[-1]

    def test_05_signup_no_receipt_pending(self):
        r = self.client.post(f"/s/{E2E.event_code}", data={
            "name": "Cheah Ling",
            "matric": "A21EC0789",
            "phone": "0112233445",
        }, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        r2 = self.client.get(r.headers["Location"])
        self.assertIn(b"Pending", r2.data)
        E2E.cheah_token = r.headers["Location"].split("/")[-1]

    def test_06_duplicate_receipt_image(self):
        # Chong reuses Aiman's exact screenshot
        data = make_receipt(MAYBANK_RECEIPT)
        r = self.client.post(f"/s/{E2E.event_code}", data={
            "name": "Chong Wei",
            "matric": "A21EC0321",
            "phone": "0134567890",
            "receipt": (io.BytesIO(data), "receipt.png"),
        }, content_type="multipart/form-data")
        r2 = self.client.get(r.headers["Location"])
        self.assertIn(b"Mismatch", r2.data)
        self.assertIn(b"Aiman", r2.data)  # names the original uploader

    def test_06b_edited_screenshot_detected(self):
        # Dee takes Aiman's screenshot, edits the amount in an editor and
        # re-saves: different bytes, near-identical perceptual hash
        import numpy as np
        from PIL import Image
        data = make_receipt(MAYBANK_RECEIPT)
        img = Image.open(io.BytesIO(data))
        arr = np.array(img)
        # cover the amount area with white and re-draw a different amount
        arr[180:230, 30:300] = 255
        img2 = Image.fromarray(arr)
        from PIL import ImageDraw
        d = ImageDraw.Draw(img2)
        d.text((30, 185), "Amount: RM 20.00", fill="black")
        buf = io.BytesIO()
        img2.save(buf, "PNG")
        r = self.client.post(f"/s/{E2E.event_code}", data={
            "name": "Dee Nurul",
            "matric": "A21EC0555",
            "phone": "0144556677",
            "receipt": (io.BytesIO(buf.getvalue()), "receipt.png"),
        }, content_type="multipart/form-data")
        r2 = self.client.get(r.headers["Location"])
        self.assertIn(b"Mismatch", r2.data)
        self.assertIn(b"Edited", r2.data)

    def test_06c_wrong_recipient(self):
        # transfer went to the wrong person entirely
        data = make_receipt(["Maybank2u", "Transfer Successful",
                             "To: RANDOM SHOPPER SDN BHD", "Amount: RM 20.00",
                             "Date/Time: 06/12/2026 22:10",
                             "Ref no: 341230004455667"])
        r = self.client.post(f"/s/{E2E.event_code}", data={
            "name": "Farid Anuar",
            "matric": "A21EC0666",
            "phone": "0155667788",
            "receipt": (io.BytesIO(data), "receipt.png"),
        }, content_type="multipart/form-data")
        r2 = self.client.get(r.headers["Location"])
        self.assertIn(b"Mismatch", r2.data)
        self.assertIn(b"RANDOM", r2.data)

    def test_06d_cimb_tng_duitnow_receipts_supported(self):
        # CIMB with recipient + account number
        r = self.client.post(f"/s/{E2E.event_code}", data={
            "name": "Gopal Krishnan", "matric": "A21EC0777", "phone": "0166778899",
            "receipt": (io.BytesIO(make_receipt(CIMB_RECEIPT)), "r.png"),
        }, content_type="multipart/form-data")
        r2 = self.client.get(r.headers["Location"])
        self.assertIn(b"Paid", r2.data)
        # TNG eWallet in Malay
        r = self.client.post(f"/s/{E2E.event_code}", data={
            "name": "Hafiz Rahman", "matric": "A21EC0888", "phone": "0177889900",
            "receipt": (io.BytesIO(make_receipt(TNG_RECEIPT)), "r.png"),
        }, content_type="multipart/form-data")
        r2 = self.client.get(r.headers["Location"])
        self.assertIn(b"Paid", r2.data)
        # DuitNow QR receipt
        r = self.client.post(f"/s/{E2E.event_code}", data={
            "name": "Irfan Ismail", "matric": "A21EC0999", "phone": "0188990011",
            "receipt": (io.BytesIO(make_receipt(DUITNOW_RECEIPT)), "r.png"),
        }, content_type="multipart/form-data")
        r2 = self.client.get(r.headers["Location"])
        self.assertIn(b"Paid", r2.data)

    def test_07_upload_receipt_later(self):
        # Cheah pays after signing up (full RM 20)
        data = make_receipt(["Maybank2u", "Transfer Successful",
                             "To: KELAB SILAT CEKAK UTM", "Amount: RM 20.00",
                             "Date: 06/12/2026 23:00",
                             "Ref: 554433221100667"])
        r = self.client.post(f"/s/{E2E.event_code}/status/{E2E.cheah_token}",
                             data={"receipt": (io.BytesIO(data), "r.png")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        r2 = self.client.get(f"/s/{E2E.event_code}/status/{E2E.cheah_token}")
        self.assertIn(b"Paid", r2.data)

    def test_07b_partial_topup_reupload(self):
        # Balqis paid RM 15 (partial), then uploads a new RM 20 receipt
        r = self.client.post(f"/s/{E2E.event_code}/status/{E2E.balqis_token}",
                             data={"receipt": (io.BytesIO(make_receipt(TOPUP_RECEIPT)), "r.png")},
                             content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        r2 = self.client.get(f"/s/{E2E.event_code}/status/{E2E.balqis_token}")
        self.assertIn(b"Paid", r2.data)  # now fully paid after top-up

    def test_08_dashboard_stats(self):
        r = self.client.get(f"/e/{E2E.event_code}/dashboard")
        self.assertEqual(r.status_code, 200)
        html = r.data.decode()
        self.assertIn("Paid", html)
        # Aiman, Balqis, Cheah, Gopal, Hafiz, Irfan auto-paid (6 × RM 20)
        self.assertIn("RM 120.00", html)

    def test_09_receipt_view_and_approve(self):
        r = self.client.get(f"/e/{E2E.event_code}/dashboard?status=mismatch")
        html = r.data.decode()
        # approve Farid (wrong recipient) — find his row's approve link
        import re
        rows = re.findall(r'<span class="name">(.*?)</span>.*?href="(/e/[^/]+/decide/\d+/approve)"',
                          html, re.S)
        target = next(link for name, link in rows if "Farid" in name)
        r2 = self.client.get(target)
        self.assertEqual(r2.status_code, 302)
        r3 = self.client.get(f"/e/{E2E.event_code}/dashboard?status=approved")
        self.assertIn("Farid", r3.data.decode())

    def test_09b_refund_overpaid(self):
        # someone overpays RM 25 instead of RM 20
        data = make_receipt(["Maybank2u", "Transfer Successful",
                             "To: KELAB SILAT CEKAK UTM", "Amount: RM 25.00",
                             "Date/Time: 06/12/2026 23:30",
                             "Ref no: 112233445566778"])
        r = self.client.post(f"/s/{E2E.event_code}", data={
            "name": "Jess Lim", "matric": "A21EC1234", "phone": "0199001122",
            "receipt": (io.BytesIO(data), "receipt.png"),
        }, content_type="multipart/form-data")
        r2 = self.client.get(r.headers["Location"])
        self.assertIn(b"Overpaid", r2.data)
        jess_token = r.headers["Location"].split("/")[-1]
        # committee marks refund from the dashboard
        r3 = self.client.get(f"/e/{E2E.event_code}/dashboard?status=overpaid")
        import re
        links = re.findall(r'href="(/e/[^/]+/decide/\d+/refund)"', r3.data.decode())
        self.assertTrue(links)
        r4 = self.client.get(links[0])
        self.assertEqual(r4.status_code, 302)
        # member sees refunded status with the amount
        r5 = self.client.get(f"/s/{E2E.event_code}/status/{jess_token}")
        self.assertIn(b"Refunded", r5.data)
        self.assertIn(b"RM 25.00", r5.data)
        # dashboard shows refund stats
        r6 = self.client.get(f"/e/{E2E.event_code}/dashboard")
        self.assertIn("RM 25.00", r6.data.decode())

    def test_10_export_csv(self):
        r = self.client.get(f"/e/{E2E.event_code}/export.csv")
        self.assertEqual(r.status_code, 200)
        csv_text = r.data.decode("utf-8-sig")
        self.assertIn("Aiman Hakim", csv_text)
        self.assertIn("A21EC0123", csv_text)
        self.assertIn("approved", csv_text)
        self.assertIn("341230001234567", csv_text)
        self.assertIn("receipt_format", csv_text)  # new columns exist
        self.assertIn("CIMB", csv_text)
        self.assertIn("refunded", csv_text)

    def test_11_passcode_gate(self):
        # fresh client without session must hit passcode wall
        c = appmod.app.test_client()
        r = c.get(f"/e/{E2E.event_code}/dashboard")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["Location"], f"/e/{E2E.event_code}")
        # wrong passcode
        r2 = c.post(f"/e/{E2E.event_code}", data={"passcode": "9999"})
        self.assertEqual(r2.status_code, 302)
        r3 = c.get(f"/e/{E2E.event_code}/dashboard")
        self.assertEqual(r3.status_code, 302)
        # right passcode
        r4 = c.post(f"/e/{E2E.event_code}", data={"passcode": "2468"})
        self.assertEqual(r4.status_code, 302)
        self.assertIn("dashboard", r4.headers["Location"])
        r5 = c.get(f"/e/{E2E.event_code}/dashboard")
        self.assertEqual(r5.status_code, 200)

    def test_12_language_toggle(self):
        r = self.client.get(f"/s/{E2E.event_code}?lang=ms")
        self.assertIn("Nama penuh".encode(), r.data)
        r2 = self.client.get(f"/s/{E2E.event_code}?lang=en")
        self.assertIn(b"Full name", r2.data)

    def test_13_member_cannot_see_dashboard_without_passcode(self):
        c = appmod.app.test_client()
        r = c.get(f"/e/{E2E.event_code}/export.csv")
        self.assertEqual(r.status_code, 302)

    def test_13b_financial_report(self):
        # report exists and shows the summary figures
        r = self.client.get(f"/e/{E2E.event_code}/report")
        self.assertEqual(r.status_code, 200)
        html = r.data.decode()
        self.assertIn("Financial Report", html)
        self.assertIn("Silat Gala Night", html)
        # 7 confirmed (6 auto-paid + approved Farid) × RM 20 = RM 140 collected
        self.assertIn("RM 140.00", html)
        # one refund of RM 25 recorded in test_09b
        self.assertIn("RM 25.00", html)
        # net = 140 - 25
        self.assertIn("RM 115.00", html)
        # ledger contains the signups with statuses
        self.assertIn("Aiman Hakim", html)
        self.assertIn("Jess Lim", html)
        # receipt app breakdown mentions CIMB and TNG
        self.assertIn("CIMB", html)
        self.assertIn("TNG eWallet", html)
        # print button and ledger table present
        self.assertIn("window.print()", html)
        self.assertIn('class="ledger"', html)
        # bilingual
        r2 = self.client.get(f"/e/{E2E.event_code}/report?lang=ms")
        self.assertIn("Laporan Kewangan", r2.data.decode())

    def test_13c_report_passcode_gate(self):
        c = appmod.app.test_client()
        r = c.get(f"/e/{E2E.event_code}/report")
        self.assertEqual(r.status_code, 302)

    def test_14b_event_time_venue(self):
        # create an event with time + venue and check they surface everywhere
        r = self.client.post("/create", data={
            "name": "Batik Workshop", "date": "2026-12-22", "time": "19:30",
            "venue": "Dewan Sultan Iskandar, UTM", "fee": "10",
            "passcode": "1234"}, content_type="multipart/form-data")
        code = r.headers["Location"].split("/e/")[1].split("/")[0]
        # signup page shows time + venue (force EN; earlier tests set ms)
        r2 = self.client.get(f"/s/{code}?lang=en")
        body = r2.data.decode()
        self.assertIn("7:30 PM", body)
        self.assertIn("Dewan Sultan Iskandar", body)
        # dashboard hero
        r3 = self.client.get(f"/e/{code}/dashboard?lang=en")
        body3 = r3.data.decode()
        self.assertIn("7:30 PM", body3)
        self.assertIn("Dewan Sultan Iskandar", body3)
        # report header
        r4 = self.client.get(f"/e/{code}/report?lang=en")
        body4 = r4.data.decode()
        self.assertIn("7:30 PM", body4)
        self.assertIn("Dewan Sultan Iskandar", body4)
        # csv header row
        r5 = self.client.get(f"/e/{code}/export.csv")
        csv_text = r5.data.decode("utf-8-sig")
        self.assertIn("venue: Dewan Sultan Iskandar", csv_text)
        self.assertIn("time: 19:30", csv_text)
        # Malay 24h time format
        r6 = self.client.get(f"/s/{code}?lang=ms")
        self.assertIn("19:30", r6.data.decode())

    def test_15_delete_event_flow(self):
        # create a throwaway event with one signup + receipt
        qr = make_receipt(["FAKE QR"], size=(300, 300))
        r = self.client.post("/create", data={
            "name": "Delete Me 2026", "date": "2026-12-20", "fee": "10",
            "passcode": "1357", "qr": (io.BytesIO(qr), "qr.png"),
        }, content_type="multipart/form-data")
        code = r.headers["Location"].split("/e/")[1].split("/")[0]

        rc = make_receipt(["Maybank2u", "Transfer Successful",
                           "To: AJK TEST", "Amount: RM 10.00",
                           "Date/Time: 06/12/2026 21:04", "Ref no: 990011223344"])
        before = set(os.listdir(TEST_UPLOADS)) if os.path.exists(TEST_UPLOADS) else set()
        self.client.post(f"/s/{code}", data={
            "name": "Victim A", "matric": "A99EC0001", "phone": "0120000001",
            "receipt": (io.BytesIO(rc), "r.png"),
        }, content_type="multipart/form-data")
        event_files = (set(os.listdir(TEST_UPLOADS)) if os.path.exists(TEST_UPLOADS)
                       else set()) - before

        # 1. wrong confirmation → event survives
        r1 = self.client.post(f"/e/{code}/settings", data={
            "action": "delete", "confirm": "wrong-code"})
        self.assertEqual(r1.status_code, 302)
        r2 = self.client.get(f"/s/{code}")
        self.assertEqual(r2.status_code, 200)  # sign-up page still live

        # 2. correct confirmation (event code, case-insensitive) → deleted
        r3 = self.client.post(f"/e/{code}/settings", data={
            "action": "delete", "confirm": code.upper()})
        self.assertEqual(r3.status_code, 302)
        self.assertEqual(r3.headers["Location"], "/")

        # flash confirmation shown on home (session may be en or ms)
        # — checked FIRST, before other requests consume the flash
        r4 = self.client.get("/")
        self.assertTrue(b"Event deleted" in r4.data or "dipadam".encode() in r4.data)

        # dashboard + sign-up + report all 404/redirect now
        for path in (f"/e/{code}/dashboard", f"/s/{code}", f"/e/{code}/report",
                     f"/e/{code}/export.csv"):
            resp = self.client.get(path)
            self.assertIn(resp.status_code, (302, 404), path)

        # upload directory no longer contains THIS event's files
        remaining = set(os.listdir(TEST_UPLOADS)) if os.path.exists(TEST_UPLOADS) else set()
        self.assertEqual(remaining & event_files, set())

    def test_15b_delete_requires_committee_auth(self):
        c = appmod.app.test_client()
        r = c.post("/e/anything/settings", data={"action": "delete", "confirm": "anything"})
        self.assertEqual(r.status_code, 404)  # unknown event → 404 before auth

    def test_14_real_ocr_pipeline(self):
        """Direct check that real OCR reads a synthetic receipt correctly."""
        data = make_receipt(MAYBANK_RECEIPT)
        result = ocr.process_receipt(data)
        self.assertIsNone(result.get("error"))
        self.assertEqual(result["amount"], 20.0)
        self.assertEqual(result["reference"], "341230001234567")
        self.assertEqual(result["datetime"], "2026-12-06 21:04")
        self.assertIn("KELAB SILAT", (result["recipient"] or "").upper())
        self.assertEqual(result["format"], "Maybank2u")


if __name__ == "__main__":
    unittest.main(verbosity=2)
