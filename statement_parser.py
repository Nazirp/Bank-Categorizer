"""
statement_parser.py — turn a statement PDF into structured data.

Returns the transactions plus the statement's metadata (billing period,
month, opening/closing balance). Categorizing is NOT done here; see
ml_categorizer.py.

Built against a German credit-card statement (Advanzia / Gebührenfrei
Mastercard) whose lines look like

    DD.MM.YYYY   Description   Ort   Betrag

but it degrades gracefully: if no "Ort"/"Location" column header is found,
the whole middle part of the line becomes the description.
"""

import re
from datetime import date

import pdfplumber

AMOUNT = r"-?\d{1,3}(?:[.,]\d{3})*[.,]\d{2}"
DATE = r"\d{2}[./]\d{2}[./]\d{2,4}"

DATE_LINE = re.compile(rf"^(?P<date>{DATE})\s+(?P<desc>.+?)\s+(?P<amount>{AMOUNT})\s*$")

# Lines that describe the statement itself rather than a transaction.
OPENING_BALANCE = re.compile(
    rf"(?:alter saldo|saldo vortrag|opening balance|previous balance)\s+(?P<amount>{AMOUNT})", re.I
)
CLOSING_BALANCE = re.compile(
    rf"(?:neuer saldo|closing balance|new balance)\s+(?P<amount>{AMOUNT})", re.I
)
PERIOD = re.compile(
    rf"(?:abrechnung vom|abrechnungszeitraum|statement period|period)\s*:?\s*(?P<start>{DATE})"
    rf"\s*(?:bis|to|-|–)\s*(?P<end>{DATE})",
    re.I,
)
LOCATION_HEADERS = {"ort", "location", "city", "place"}


def parse_amount(raw):
    """Convert '1.234,56' / '12,34' / '12.34' into a float."""
    raw = raw.strip()
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")   # 1.234,56
        else:
            raw = raw.replace(",", "")                     # 1,234.56
    elif "," in raw:
        raw = raw.replace(",", ".")
    return float(raw)


def parse_date(raw):
    """'03.07.2026' / '03/07/26' -> date(2026, 7, 3)."""
    day, month, year = (int(p) for p in re.split(r"[./]", raw))
    if year < 100:
        year += 2000
    return date(year, month, day)


def _group_lines(words, tolerance=2.5):
    """Group pdfplumber words into visual lines by their vertical position."""
    lines = []
    for w in sorted(words, key=lambda w: (round(w["top"]), w["x0"])):
        if lines and abs(lines[-1][0] - w["top"]) <= tolerance:
            lines[-1][1].append(w)
        else:
            lines.append([w["top"], [w]])
    return [sorted(ws, key=lambda w: w["x0"]) for _, ws in lines]


def extract_statement(pdf_source, debug=False):
    """Read a statement PDF (path or file-like object)."""
    transactions = []
    full_text = []
    location_x = None  # x position of the "Ort" column, remembered across pages

    with pdfplumber.open(pdf_source) as pdf:
        for page_num, page in enumerate(pdf.pages, start=1):
            full_text.append(page.extract_text() or "")
            for words in _group_lines(page.extract_words()):
                text = " ".join(w["text"] for w in words)
                if debug:
                    print(f"[page {page_num}] {text}")

                lowered = [w["text"].lower() for w in words]
                if location_x is None and ("datum" in lowered or "date" in lowered):
                    for w in words:
                        if w["text"].lower() in LOCATION_HEADERS:
                            location_x = w["x0"] - 3

                match = DATE_LINE.match(text)
                if not match:
                    continue
                desc = match.group("desc").strip()
                if OPENING_BALANCE.search(text) or CLOSING_BALANCE.search(text):
                    continue

                location = ""
                if location_x is not None and len(words) > 3:
                    middle = words[1:-1]
                    d = [w["text"] for w in middle if w["x0"] < location_x]
                    loc = [w["text"] for w in middle if w["x0"] >= location_x]
                    if d:  # never leave the description empty
                        desc, location = " ".join(d), " ".join(loc)

                try:
                    tx_date = parse_date(match.group("date"))
                except ValueError:
                    continue
                transactions.append({
                    "date": tx_date.isoformat(),
                    "description": desc,
                    "location": location,
                    "amount": parse_amount(match.group("amount")),
                })

    text = "\n".join(full_text)
    opening = OPENING_BALANCE.search(text)
    closing = CLOSING_BALANCE.search(text)
    period = PERIOD.search(text)

    period_start = period_end = None
    if period:
        period_start = parse_date(period.group("start"))
        period_end = parse_date(period.group("end"))
    elif transactions:
        dates = sorted(tx["date"] for tx in transactions)
        period_start, period_end = date.fromisoformat(dates[0]), date.fromisoformat(dates[-1])

    month = None
    if period_start and period_end:
        # The month that most of the billing period falls in.
        midpoint = period_start + (period_end - period_start) / 2
        month = f"{midpoint.year:04d}-{midpoint.month:02d}"

    transactions.sort(key=lambda t: t["date"])
    return {
        "month": month,
        "period_start": period_start.isoformat() if period_start else None,
        "period_end": period_end.isoformat() if period_end else None,
        "opening_balance": parse_amount(opening.group("amount")) if opening else None,
        "closing_balance": parse_amount(closing.group("amount")) if closing else None,
        "transactions": transactions,
    }
