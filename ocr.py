"""Receipt OCR and parsing for DuitNow transfer receipts.

Runs RapidOCR over the uploaded screenshot, then extracts:
- amount (RM value transferred)
- date/time of the transfer
- bank reference number
- recipient name (the "to" party, best effort)
- recipient account number (best effort)
- which app/bank produced the receipt (format detection)

Also provides:
- SHA-256 exact image hashing (identical files)
- dHash perceptual hashing (catches edited/cropped screenshots)
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Any

_ocr_engine = None


def _engine():
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR
        # prefer models bundled with the app (serverless bundles strip
        # data files from site-packages); fall back to the package default
        import os
        models_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
        if os.path.isdir(models_dir) and any(f.endswith(".onnx") for f in os.listdir(models_dir)):
            det = os.path.join(models_dir, "ch_PP-OCRv3_det_infer.onnx")
            rec = os.path.join(models_dir, "ch_PP-OCRv3_rec_infer.onnx")
            cls = os.path.join(models_dir, "ch_ppocr_mobile_v2.0_cls_infer.onnx")
            if all(os.path.exists(p) for p in (det, rec, cls)):
                _ocr_engine = RapidOCR(
                    det_model_path=det, rec_model_path=rec, cls_model_path=cls)
                return _ocr_engine
        _ocr_engine = RapidOCR()
    return _ocr_engine


def image_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def perceptual_hash(image_bytes: bytes, hash_size: int = 16) -> str | None:
    """dHash: compares adjacent pixels. Survives re-encoding/resizing, so the
    same screenshot edited (amount photoshopped) or re-saved still hashes close.
    Returns hex string, or None if the image is unreadable."""
    from PIL import Image
    import io
    try:
        img = Image.open(io.BytesIO(image_bytes)).convert("L")
    except Exception:
        return None
    img = img.resize((hash_size + 1, hash_size), Image.LANCZOS)
    pixels = list(img.getdata())
    bits = []
    for row in range(hash_size):
        for col in range(hash_size):
            left = pixels[row * (hash_size + 1) + col]
            right = pixels[row * (hash_size + 1) + col + 1]
            bits.append("1" if left > right else "0")
    return "{:064x}".format(int("".join(bits), 2))


def phash_distance(a: str, b: str) -> int | None:
    """Hamming distance between two dHash hex strings (0-64). None if either
    is missing or lengths differ."""
    if not a or not b or len(a) != len(b):
        return None
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def run_ocr(image_bytes: bytes) -> str:
    """OCR an image, return the concatenated text (joined by newlines)."""
    import numpy as np
    from PIL import Image
    import io

    img = Image.open(io.BytesIO(image_bytes))
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    arr = np.array(img)
    result, _ = _engine()(arr)
    if not result:
        return ""
    lines = [item[1] for item in result if item and len(item) > 1]
    return "\n".join(str(line).strip() for line in lines if str(line).strip())


# --- field extraction -------------------------------------------------------

# Amounts: RM 12.50 / rm12.5 / 12.50 (with a decimal) -- avoid matching
# phone numbers or reference digits (require decimal part).
_AMOUNT_RE = re.compile(r"(?:rm|myr)\s*(\d{1,5}(?:,\d{3})*(?:\.\d{1,2})?)", re.I)
_BARE_AMOUNT_RE = re.compile(r"^\s*(\d{1,5}(?:,\d{3})*\.\d{2})\s*$")
_NEG_AMOUNT_RE = re.compile(r"-\s*(\d{1,4}(?:,\d{3})*(?:\.\d{1,2})?)\s*rm", re.I)

# References: "Ref: 34123000123456", "Reference no 123456789",
# "Reference Number 123456789", "Trans ID 8281908080617",
# "ID Transaksi: 123456", "Ref.123456789" etc.
_REF_RE = re.compile(
    r"(?:ref(?:erence)?(?:\s*(?:no\.?|number|#|id))?\s*[:\-\.]?\s*"
    r"|trans(?:action)?\s*(?:id|no\.?|#)\s*[:\-]?\s*"
    r"|txn\s*(?:id|ref|no\.?|#)\s*[:\-]?\s*"
    r"|receipt\s*(?:no\.?|number|#|id)\s*[:\-]?\s*"
    r"|(?:id|no\.?)\s+transaksi\s*[:\-]?\s*"
    r"|(?:no\.?\s*)?rujukan\s*[:\-]?\s*)"
    r"([A-Z0-9][A-Z0-9\-]{5,30})\b",
    re.I,
)

# Recipient account: "Recipient Account: 12345678901234",
# "To account 123456789012", "Account no: 1234567890"
_ACCOUNT_RE = re.compile(
    r"(?:recipient|beneficiary)?\s*(?:account|acct|a\/c)\s*(?:no\.?|number|#)?\s*[:\-]?\s*"
    r"(\d{10,16})\b",
    re.I,
)

# Lines that mention account/balance numbers — their digits are not amounts
_SAFE_AMOUNT_LINE_RE = re.compile(r"(?:account|acct|a\/c|balance|baki|no\.?)\s*\d", re.I)

# Payment-network brand names — never the actual recipient on a receipt;
# DuitNow/InstaPay receipts show the network before the real payee.
_BRAND_NAMES = {"duitnow", "instapay", "fpx", "duit now", "maybank2u", "cimb clicks"}


def _strip_brand(name: str) -> str | None:
    """Remove leading brand tokens from a captured recipient; return the
    remaining payee name or None if only the brand was present."""
    tokens = name.split()
    while tokens and " ".join(tokens[:1]).lower() in _BRAND_NAMES:
        tokens = tokens[1:]
    if not tokens:
        return None
    return " ".join(tokens)

# Receipt format detection (best effort, by header text)
_FORMAT_PATTERNS = [
    (re.compile(r"maybank", re.I), "Maybank2u"),
    (re.compile(r"cimb", re.I), "CIMB"),
    (re.compile(r"touch|tng|go\s+e-?wallet", re.I), "TNG eWallet"),
    (re.compile(r"duitnow", re.I), "DuitNow"),
    (re.compile(r"ry[tj]\s?bank|rytbank", re.I), "RytBank"),
    (re.compile(r"rhb", re.I), "RHB"),
    (re.compile(r"boost", re.I), "Boost"),
    (re.compile(r"grab", re.I), "GrabPay"),
    (re.compile(r"shopee", re.I), "ShopeePay"),
]

# Dates: 06/12/2026, 06-12-2026, 06 Dec 2026, 06 December 2026
_DATE_PATTERNS = [
    (re.compile(r"\b(\d{1,2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{2,4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(am|pm)?\b", re.I), "dmy_time"),
    (re.compile(r"\b(\d{1,2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{2,4})\b"), "dmy"),
    (re.compile(r"\b(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{4})\b", re.I), "dword"),
]

# Recipient hints: "To: Name", "T AJK..." (OCR drops the colon/α),
# "Paid to NAME", "Recipient: NAME", "Recipient Name: X", "Kepada: NAMA"
# (also OCR-split "Ke pada:"). Negative lookahead avoids "Account"/"Number"
# being captured as names. t[οοαo][:\s] tolerates OCR misreads of "To:".
_RECIPIENT_RE = re.compile(
    r"(?:^|\n|\s)\s*(?:t[οοαo]?[:\-\s]|to\s*[:\-]|paid\s+to|recipie\s?nt(?:\s+name)?|beneficiary|ke\s*pada)\s*[:\-]?\s*"
    r"(?!account\b|acct\b|a\/c\b|no\.?\s*\d|number\b)"
    r"([A-Za-z][A-Za-z .,'/&-]{2,40})",
    re.I,
)

# Words that mark status / completion of a transfer
_STATUS_WORDS = ("successful", "success", "berjaya", "berhasil", "completed", "completed successfully", "selesai")


def _parse_amount(lines: list[str]) -> float | None:
    candidates: list[float] = []
    for line in lines:
        if _SAFE_AMOUNT_LINE_RE.search(line):
            continue  # account/balance digits, not the transfer amount
        for m in _AMOUNT_RE.finditer(line):
            candidates.append(float(m.group(1).replace(",", "")))
        m = _BARE_AMOUNT_RE.match(line)
        if m:
            candidates.append(float(m.group(1).replace(",", "")))
        # TNG style: "- RM 10.00" or "10.00 RM"
        for m in _NEG_AMOUNT_RE.finditer(line):
            candidates.append(float(m.group(1).replace(",", "")))
    if not candidates:
        return None
    # The transfer amount is usually the largest RM value on the receipt
    # (other figures like balance are larger in TNG though; prefer the most
    # frequent, then the first).
    counts: dict[float, int] = {}
    for c in candidates:
        counts[c] = counts.get(c, 0) + 1
    best = max(counts.items(), key=lambda kv: kv[1])
    if best[1] > 1:
        return best[0]
    return candidates[0]


def _parse_reference(lines: list[str]) -> str | None:
    for line in lines:
        m = _REF_RE.search(line)
        if m:
            ref = m.group(1).upper()
            # OCR sometimes swallows the label tail into the value
            # ("Reference ID: ERENCEID"). Real bank refs always contain
            # digits; when the capture has none, fall back to the longest
            # digit run on the same line.
            if not any(c.isdigit() for c in ref):
                digit_runs = re.findall(r"\d{6,20}", line)
                if digit_runs:
                    return max(digit_runs, key=len)
                continue  # garbled label line — try the next one
            return ref
    # label on one line, value on the next (OCR splits them)
    label_re = re.compile(
        r"(?:reference|ref|rujukan|txn|transaction|transaksi|receipt)"
        r"(?:\s*(?:no\.?|no|number|#|id|ref))?\s*[:\-]?\s*$", re.I)
    for i, line in enumerate(lines):
        if label_re.search(line.strip()) and i + 1 < len(lines):
            # next line may itself carry a small label ("No: 556677889900")
            nxt = re.sub(r"^[A-Za-z#.]+\s*[:\-]?\s*", "", lines[i + 1].strip())
            m = re.match(r"([A-Z0-9][A-Z0-9\-]{5,30})\b", nxt, re.I)
            if m and any(c.isdigit() for c in m.group(1)):
                return m.group(1).upper()
    # no labelled reference found: accept a bare long digit run that stands
    # alone on its own line (mobile receipts often show just the number)
    for line in lines:
        stripped = line.strip()
        if re.fullmatch(r"\d{6,20}", stripped):
            return stripped
    return None


_TIME_LABEL_RE = re.compile(r"\btime\s*[:\-]?\s*(\d{1,2}):(\d{2})\s*(am|pm)?\b", re.I)


def _parse_datetime(lines: list[str]) -> str | None:
    text = "\n".join(lines)
    for pat, kind in _DATE_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        try:
            if kind == "dmy_time":
                d, mo, y, hh, mm, ss, ap = m.groups()
                y = int(y)
                if y < 100:
                    y += 2000
                hh = int(hh)
                if ap and ap.lower() == "pm" and hh < 12:
                    hh += 12
                if ap and ap.lower() == "am" and hh == 12:
                    hh = 0
                return datetime(int(y), int(mo), int(d), hh, int(mm)).strftime("%Y-%m-%d %H:%M")
            if kind == "dmy":
                d, mo, y = m.groups()
                y = int(y)
                if y < 100:
                    y += 2000
                date_part = datetime(int(y), int(mo), int(d)).strftime("%Y-%m-%d")
                # date-only line: look for a labelled or bare time elsewhere
                tm = _TIME_LABEL_RE.search(text)
                if tm:
                    hh, mm, ap = tm.groups()
                    hh = int(hh)
                    if ap and ap.lower() == "pm" and hh < 12:
                        hh += 12
                    if ap and ap.lower() == "am" and hh == 12:
                        hh = 0
                    return f"{date_part} {hh}:{mm}"
                # bare clock time on its own line (not part of the date match)
                for line in lines:
                    stripped = line.strip()
                    if re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?\s*(am|pm)?", stripped, re.I):
                        hh_s, mm_s = stripped.split(":")[0], stripped.split(":")[1][:2]
                        hh = int(hh_s)
                        if stripped.lower().endswith("pm") and hh < 12:
                            hh += 12
                        if stripped.lower().endswith("am") and hh == 12:
                            hh = 0
                        return f"{date_part} {hh}:{mm_s}"
                return date_part
            if kind == "dword":
                d, mon, y = m.groups()
                months = {m.lower()[:3]: i for i, m in enumerate(
                    ["January", "February", "March", "April", "May", "June", "July",
                     "August", "September", "October", "November", "December"], 1)}
                return datetime(int(y), months[mon[:3].lower()], int(d)).strftime("%Y-%m-%d")
        except (ValueError, KeyError):
            continue
    return None


def _parse_recipient(lines: list[str]) -> str | None:
    text = "\n".join(lines)
    m = _RECIPIENT_RE.search(text)
    if m:
        name = m.group(1).strip()
        # "To DuitNow NMM" → strip the network brand, keep the payee;
        # "To DuitNow" alone → no real recipient found
        name = _strip_brand(name)
        if not name:
            return None
        # strip trailing OCR noise
        return re.sub(r"\s+", " ", name)[:60]
    return None


def _parse_account(lines: list[str]) -> str | None:
    text = "\n".join(lines)
    for m in _ACCOUNT_RE.finditer(text):
        return m.group(1)
    return None


def _parse_format(lines: list[str]) -> str | None:
    header = "\n".join(lines[:4])  # app/bank name appears at the top
    for pat, name in _FORMAT_PATTERNS:
        if pat.search(header):
            return name
    return None


def _parse_dates_found(text: str) -> bool:
    return any(pat.search(text) for pat, _ in _DATE_PATTERNS)


def parse_receipt(text: str) -> dict[str, Any]:
    lines = [l for l in text.split("\n") if l.strip()]
    amount = _parse_amount(lines)
    reference = _parse_reference(lines)
    when = _parse_datetime(lines)
    recipient = _parse_recipient(lines)
    account = _parse_account(lines)
    fmt = _parse_format(lines)
    looks_like_receipt = any(w in text.lower() for w in _STATUS_WORDS) or (amount is not None and reference is not None)
    return {
        "amount": amount,
        "reference": reference,
        "datetime": when,
        "recipient": recipient,
        "account": account,
        "format": fmt,
        "raw_text": text,
        "looks_like_receipt": looks_like_receipt,
    }


def process_receipt(image_bytes: bytes) -> dict[str, Any]:
    """Full pipeline: OCR + parse + exact & perceptual hash. Never raises for
    bad images; returns dict with an error key instead."""
    out: dict[str, Any] = {"hash": image_hash(image_bytes),
                           "phash": perceptual_hash(image_bytes)}
    try:
        text = run_ocr(image_bytes)
    except Exception as e:  # unreadable image
        out.update({"error": f"could not read image: {e}", "amount": None,
                    "reference": None, "datetime": None, "recipient": None,
                    "account": None, "format": None,
                    "raw_text": "", "looks_like_receipt": False})
        return out
    out.update(parse_receipt(text))
    return out
