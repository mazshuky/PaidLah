"""One-shot patcher for RytBank parsing gaps. Run once."""
src = open("ocr.py", encoding="utf-8").read()

# 1. _REF_RE: add "Rujukan" and "txn ref"
old_ref = r'''    r"|txn\s*(?:id|no\.?|#)\s*[:\-]?\s*"
'''
new_ref = r'''    r"|txn\s*(?:id|ref|no\.?|#)\s*[:\-]?\s*"
'''
assert old_ref in src, "txn anchor"
src = src.replace(old_ref, new_ref, 1)

old_ruj = r'''    r"|no\.?\s*rujukan\s*[:\-]?\s*")'''
new_ruj = r'''    r"|rujukan\s*[:\-]?\s*")'''
assert old_ruj in src, "rujukan anchor"
src = src.replace(old_ruj, new_ruj, 1)

# 2. _parse_reference: label on one line, value on the next
old_tail = '''    # no labelled reference found: accept a bare long digit run that stands
    # alone on its own line (mobile receipts often show just the number)
    for line in lines:
        stripped = line.strip()
        if re.fullmatch(r"\\d{6,20}", stripped):
            return stripped
    return None'''
new_tail = '''    # label on one line, value on the next (OCR splits them)
    label_re = re.compile(
        r"(?:reference|ref|rujukan|txn|transaction|transaksi|receipt)"
        r"(?:\\s*(?:no\\.|no|number|#|id|ref))?\\s*[:\\-]?\\s*$", re.I)
    for i, line in enumerate(lines):
        if label_re.search(line.strip()) and i + 1 < len(lines):
            nxt = lines[i + 1].strip()
            m = re.match(r"([A-Z0-9][A-Z0-9\\-]{5,30})\\b", nxt, re.I)
            if m and any(c.isdigit() for c in m.group(1)):
                return m.group(1).upper()
    # no labelled reference found: accept a bare long digit run that stands
    # alone on its own line (mobile receipts often show just the number)
    for line in lines:
        stripped = line.strip()
        if re.fullmatch(r"\\d{6,20}", stripped):
            return stripped
    return None'''
assert old_tail in src, "parse_reference tail anchor"
src = src.replace(old_tail, new_tail, 1)

# 3. date patterns: tolerate OCR spaces around separators
old_dates = r'''    (re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(am|pm)?\b", re.I), "dmy_time"),
    (re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b"), "dmy"),'''
new_dates = r'''    (re.compile(r"\b(\d{1,2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{2,4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(am|pm)?\b", re.I), "dmy_time"),
    (re.compile(r"\b(\d{1,2})\s*[/.-]\s*(\d{1,2})\s*[/.-]\s*(\d{2,4})\b"), "dmy"),'''
assert old_dates in src, "dates anchor"
src = src.replace(old_dates, new_dates, 1)

open("ocr.py", "w", encoding="utf-8", newline="").write(src)
print("patched: rujukan + txn ref + label-split fallback + spaced dates")
