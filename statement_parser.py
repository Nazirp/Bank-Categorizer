"""
statement_parser.py — read any bank or credit-card statement PDF.

No bank-specific layout is assumed. The parser:

  1. Gets every word on every page with its position (pdfplumber). Pages
     without a text layer (scans, photos) go through on-device OCR
     (macOS Vision via ocrmac) first.
  2. Rebuilds the visual lines and finds date and amount tokens in each,
     in any common style: 03.08.2026, 03.08., 08/03, 2026-08-03,
     03 Aug 2026, Aug 3; 1.234,56 / 1,234.56 / -15,79 € / 15,79- /
     23,45 S / 600.00 CR / (12.00) / £1,234.56 OD.
  3. Treats a line as a transaction when it has a date followed by an
     amount, skipping summary lines (balances, totals, minimum payment).
     Lines just below a transaction without their own date are joined to
     its description (multi-line bookings).
  4. Works out what each amount column means from the table header or
     from the numbers themselves: a single signed amount, separate
     debit/credit (Soll/Haben, Paid out/Paid in) columns, a running
     balance, or a foreign-currency amount.
  5. Decides which direction is money out. Explicit markers (S/H, DR/CR,
     debit/credit columns) win; otherwise the sign shared by most
     transactions is spending (most transactions are purchases).
  6. Finds the billing period, opening and closing balance, and checks
     whether the balances add up with the transactions.

Output convention, the same for every statement: amount > 0 is money
going out (spending), amount < 0 is money coming in.
"""

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import median

import pdfplumber

# pdfminer warns about harmless font quirks in many PDFs.
logging.getLogger("pdfminer").setLevel(logging.ERROR)

# --------------------------------------------------------------------------- tokens

MONTH_NAMES = {
    "jan": 1, "januar": 1, "january": 1, "jän": 1, "jänner": 1,
    "feb": 2, "februar": 2, "february": 2,
    "mar": 3, "mär": 3, "märz": 3, "maerz": 3, "march": 3, "mrz": 3,
    "apr": 4, "april": 4,
    "may": 5, "mai": 5,
    "jun": 6, "juni": 6, "june": 6,
    "jul": 7, "juli": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "okt": 10, "october": 10, "oktober": 10,
    "nov": 11, "november": 11,
    "dec": 12, "dez": 12, "december": 12, "dezember": 12,
}
_MONTH_ALT = "|".join(sorted(MONTH_NAMES, key=len, reverse=True))

NUM_DATE = re.compile(r"(?<![\d.,/])(\d{1,2})([./-])(\d{1,2})(?:\2(\d{4}|\d{2}))?(?![\d,]|[./-]\d)(\.?)")
ISO_DATE = re.compile(r"(?<![\d.])(\d{4})-(\d{2})-(\d{2})(?!\d)")
TEXT_DATE_DMY = re.compile(rf"(?<![\d.])(\d{{1,2}})\.?\s?({_MONTH_ALT})\b\.?(?:,?\s?(\d{{4}}|\d{{2}}(?![\d.,])))?", re.I)
TEXT_DATE_MDY = re.compile(rf"\b({_MONTH_ALT})\b\.?\s(\d{{1,2}})(?!\d|[.,]\d)(?:,?\s(\d{{4}})(?!\d))?", re.I)

CURRENCY = r"[€$£]|EUR|USD|GBP|CHF"
CURRENCY_CODE = {"€": "EUR", "$": "USD", "£": "GBP"}
AMOUNT = re.compile(
    rf"""
    (?<![\w.,/:])
    (?P<lead>\(|[+\-−–])?\s?
    (?P<cur1>{CURRENCY})?\s?
    (?P<lead2>[+\-−–])?
    (?P<num>\d{{1,3}}(?:[.,'  ]\d{{3}})+[.,]\d{{2}}|\d+[.,]\d{{2}})
    (?![\d]|[.,]\d)
    (?:\s?(?P<cur2>{CURRENCY})(?![A-Za-z]))?
    (?:(?P<tsign>[+\-−–])(?![\w])|\s?(?P<marker>\)|S|H|CR|DR|Cr|Dr|OD)(?=\s|$))?
    (?!\s?%)
    """,
    re.X,
)
MINUS = "-−–"

# Lines that summarize the statement rather than record a transaction.
SUMMARY = re.compile(
    r"(?:alter|neuer|alt|neu|anfangs|end|old|new|previous|opening|closing|ending|beginning|start)\s*"
    r"(?:saldo|kontostand|balance)\b"
    r"|\b(?:saldo|kontostand)\s+(?:alt|neu|vom|am|per|aus|zum|vortrag)\b|saldovortrag|saldo\s*vortrag"
    r"|\bkontostand\b|\bendsaldo\b|\banfangssaldo\b"
    r"|balance\s+(?:brought|carried)\s+forward|brought\s+forward|carried\s+forward|\bübertrag\b"
    r"|minimum\s+(?:payment|amount|due)|mindest(?:betrag|zahlung)|zahlbar\s+bis|fällig\s+am|payment\s+due"
    r"|credit\s+limit|kreditlimit|verfügbar|available\s+(?:credit|balance)"
    r"|\bsumme\b|zwischensumme|gesamtbetrag|\btotal\s+(?:amount|payments|purchases|credits|debits|due|fees|interest)\b"
    r"|^\s*(?:total|gesamt|summe)\s*:?\s*$",
    re.I,
)
OPENING = re.compile(
    r"(?:alter|old|previous|opening|beginning|start|anfangs)\s*(?:saldo|kontostand|balance)"
    r"|(?:saldo|kontostand)\s+(?:alt|vortrag|aus\s+vor)|saldovortrag|anfangssaldo|brought\s+forward",
    re.I,
)
CLOSING = re.compile(
    r"(?:neuer|new|closing|ending|end)\s*(?:saldo|kontostand|balance)"
    r"|(?:saldo|kontostand)\s+neu|endsaldo|carried\s+forward",
    re.I,
)
GENERIC_BALANCE = re.compile(r"\bkontostand\s+(?:am|vom|per|zum)\b|\bbalance\s+(?:on|as\s+of|at)\b", re.I)
PERIOD_HINT = re.compile(
    r"abrechnung|zeitraum|statement\s+period|period|vom|from|bis|to|auszug|statement", re.I)

WEEKDAYS = re.compile(
    r"^(?:mo|di|mi|do|fr|sa|so|mon|tue|wed|thu|fri|sat|sun|montag|dienstag|mittwoch|donnerstag|freitag"
    r"|samstag|sonntag|monday|tuesday|wednesday|thursday|friday|saturday|sunday|heute|gestern|today|yesterday)$",
    re.I)

HEADER_WORDS = {
    "datum", "date", "buchung", "buchungstag", "buchungsdatum", "valuta", "wert", "wertstellung",
    "beschreibung", "description", "verwendungszweck", "erläuterung", "vorgang", "buchungstext",
    "umsatz", "betrag", "amount", "soll", "haben", "debit", "credit", "paid", "balance", "saldo",
    "ort", "location", "city", "transaction", "details", "posting", "trans", "post", "booking",
    "empfänger", "payee", "reference", "verbuchungsdatum", "fremdwährung", "auftraggeber", "text",
    "withdrawals", "deposits", "money", "eur", "usd", "gbp", "bu-tag", "kontostand",
}
LOCATION_HEADERS = {"ort", "location", "city", "place"}
DESC_HEADERS = {"beschreibung", "description", "verwendungszweck", "erläuterung", "vorgang", "buchungstext",
                "umsatz", "details", "transaction", "payee", "empfänger", "text", "auftraggeber"}

# Generic booking-type words that say how money moved, not who received it.
BOOKING_WORDS = re.compile(
    r"\b(?:kartenzahlung|kartenumsatz|lastschrift|basislastschrift|sepa-?lastschrift|sepa|gutschrift"
    r"|überweisung|ueberweisung|dauerauftrag|kartenzahlung/-abrechnung|girocard|maestro|debitkarte"
    r"|card\s+payment|pos\s+purchase|purchase|pos|direct\s+debit|dd|standing\s+order|faster\s+payment)\b",
    re.I,
)
REFERENCE_NOISE = re.compile(
    r"\b(?:karte\s+nr\.?|kartennr\.?|ref\.?|referenz|mandat(?:sref)?\.?|gläubiger-?id|end-to-end-?ref\.?"
    r"|eref|mref|cred|iban|bic|kundenreferenz|auth(?:orization)?\.?)\s*:?\s*[\w./-]*",
    re.I,
)
INCOME_HINT = re.compile(
    r"gutschrift|gehalt|lohn|einzahlung|eingang|erstattung|rückzahlung|salary|payroll|deposit"
    r"|payment\s*(?:-\s*)?(?:thank\s+you|received)|zahlung\s+erhalten|refund|cashback|interest\s+paid",
    re.I,
)
CARD_HINT = re.compile(
    r"kreditkarte|credit\s*card|mastercard|visa|american\s+express|amex|card\s+services"
    r"|kartenabrechnung|umsatzaufstellung|kreditkartenabrechnung", re.I)
ACCOUNT_HINT = re.compile(
    r"girokonto|\bkontoauszug|current\s+account|checking|sort\s+code|tagesgeld|sparkonto", re.I)
STATEMENT_HINT = re.compile(
    r"kontoauszug|statement|rechnung|abrechnung|saldo|balance|kontostand|iban|umsätze|transactions", re.I)


# --------------------------------------------------------------------------- data

@dataclass
class Word:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float


@dataclass
class Line:
    page: int
    words: list
    top: float = 0.0
    text: str = ""
    starts: list = field(default_factory=list)

    def __post_init__(self):
        self.words.sort(key=lambda w: w.x0)
        self.top = min(w.top for w in self.words)
        self.starts, pos = [], 0
        for w in self.words:
            self.starts.append(pos)
            pos += len(w.text) + 1
        self.text = " ".join(w.text for w in self.words)

    def words_in(self, start, end):
        return [i for i, s in enumerate(self.starts) if s < end and s + len(self.words[i].text) > start]


@dataclass
class DateTok:
    start: int
    end: int
    day: int
    month: int
    year: int | None
    ambiguous: tuple | None = None  # (a, b) for numeric dates that could be D/M or M/D


@dataclass
class AmountTok:
    start: int
    end: int
    value: float  # unsigned
    sign: int     # -1, +1 or 0 (no sign shown)
    marker: str   # S/H/CR/DR/OD or ""
    currency: str
    x0: float = 0.0
    x1: float = 0.0
    role: str = "amount"


# --------------------------------------------------------------------------- text extraction

def _group_lines(words, page, tolerance=3.0):
    lines = []
    for w in sorted(words, key=lambda w: (w.top, w.x0)):
        if lines and abs(lines[-1][0] - w.top) <= tolerance:
            lines[-1][1].append(w)
        else:
            lines.append([w.top, [w]])
    return [Line(page, ws) for _, ws in lines]


def _ocr_page_words(page):
    """On-device OCR for a page with no text layer (macOS Vision)."""
    try:
        from ocrmac import ocrmac
    except ImportError:
        return []
    image = page.to_image(resolution=200).original
    results = ocrmac.OCR(image, recognition_level="accurate",
                         language_preference=["de-DE", "en-US"]).recognize()
    width, height = float(page.width), float(page.height)
    words = []
    for text, _conf, (x, y, w, h) in results:
        text = text.strip()
        if not text:
            continue
        x0, x1 = x * width, (x + w) * width
        top, bottom = (1 - y - h) * height, (1 - y) * height
        # Spread the observation's words across its box by character count.
        per_char = (x1 - x0) / max(len(text), 1)
        pos = 0
        for part in text.split(" "):
            if part:
                words.append(Word(part, x0 + pos * per_char, x0 + (pos + len(part)) * per_char, top, bottom))
            pos += len(part) + 1
    return words


def read_lines(pdf_source):
    """All visual lines of the PDF, plus how they were read ('text' or 'ocr')."""
    lines, method = [], "text"
    with pdfplumber.open(pdf_source) as pdf:
        for number, page in enumerate(pdf.pages, start=1):
            words = [Word(re.sub(r"\(cid:\d+\)", "•", w["text"]), w["x0"], w["x1"], w["top"], w["bottom"])
                     for w in page.extract_words(x_tolerance=1.5, keep_blank_chars=False)]
            if not page.chars and (page.images or not words):
                ocr_words = _ocr_page_words(page)
                if len(ocr_words) > len(words):
                    words, method = ocr_words, "ocr"
            if words:
                lines.extend(_group_lines(words, number))
    return lines, method


# --------------------------------------------------------------------------- token finders

def find_dates(text):
    found = []
    taken = [False] * len(text)

    def add(m, tok):
        if any(taken[m.start():m.end()]):
            return
        for i in range(m.start(), m.end()):
            taken[i] = True
        found.append(tok)

    for m in ISO_DATE.finditer(text):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            add(m, DateTok(m.start(), m.end(), d, mo, y))
    for m in TEXT_DATE_DMY.finditer(text):
        d, mo = int(m.group(1)), MONTH_NAMES[m.group(2).lower()]
        y = m.group(3)
        if 1 <= d <= 31:
            add(m, DateTok(m.start(), m.end(), d, mo, _year(y)))
    for m in TEXT_DATE_MDY.finditer(text):
        mo, d = MONTH_NAMES[m.group(1).lower()], int(m.group(2))
        if 1 <= d <= 31:
            add(m, DateTok(m.start(), m.end(), d, mo, _year(m.group(3))))
    for m in NUM_DATE.finditer(text):
        a, sep, b, y, trail = int(m.group(1)), m.group(2), int(m.group(3)), m.group(4), m.group(5)
        if y is None and sep == "." and not trail:
            continue  # "12.08" without a trailing dot is a number, not a date
        if y is None and sep == "-":
            continue
        if sep == "-" and len(y or "") != 4:
            continue  # sort codes like 12-34-56
        if not (1 <= a <= 31 and 1 <= b <= 31) or (a > 12 and b > 12):
            continue
        tok = DateTok(m.start(), m.end(), a, b, _year(y), ambiguous=(a, b))
        add(m, tok)
    found.sort(key=lambda t: t.start)
    return found


def _date_heading(ln):
    """A line that is only a date, maybe with a weekday: 'Montag, 3. August 2026', 'Fri 03.10.'."""
    dates = find_dates(ln.text)
    if len(dates) != 1 or find_amounts(ln.text, [(dates[0].start, dates[0].end)]):
        return False
    rest = (ln.text[:dates[0].start] + " " + ln.text[dates[0].end:]).replace(",", " ").replace(".", " ")
    return all(WEEKDAYS.match(w) for w in rest.split())


def _year(raw):
    if not raw:
        return None
    y = int(raw)
    return y + 2000 if y < 100 else y


def parse_number(num):
    dec = num[-3]
    whole = re.sub(r"[.,'  ]", "", num[:-3])
    return float(f"{whole}.{num[-2:]}") if dec in ".," else float(num)


def find_amounts(text, date_spans):
    masked = list(text)
    for s, e in date_spans:
        masked[s:e] = " " * (e - s)
    masked = "".join(masked)
    found = []
    for m in AMOUNT.finditer(masked):
        lead, lead2, tsign, marker = m.group("lead"), m.group("lead2"), m.group("tsign"), m.group("marker")
        sign = 0
        if (lead and lead in MINUS) or (lead2 and lead2 in MINUS) or (tsign and tsign in MINUS):
            sign = -1
        elif lead == "(" and marker == ")":
            sign = -1
        elif "+" in (lead or "", lead2 or "", tsign or ""):
            sign = 1
        cur = m.group("cur1") or m.group("cur2") or ""
        found.append(AmountTok(
            m.start("num") if not (lead or lead2) else m.start(), m.end(),
            parse_number(m.group("num")), sign,
            "" if marker in (None, ")") else marker.upper(),
            CURRENCY_CODE.get(cur, cur),
        ))
    return found


# --------------------------------------------------------------------------- header / columns

def _header_columns(line):
    """Merge neighbouring header words into column labels with their x-range."""
    cols = []
    for w in line.words:
        if cols and w.x0 - cols[-1]["x1"] < 5.5:
            cols[-1]["text"] += " " + w.text
            cols[-1]["x1"] = w.x1
        else:
            cols.append({"text": w.text, "x0": w.x0, "x1": w.x1})
    for c in cols:
        c["role"] = _column_role(c["text"])
    return cols


def _column_role(label):
    t = label.lower()
    if re.search(r"fremdw|foreign|original|währung\b|devisen", t):
        return "fx"
    if re.search(r"saldo|balance|kontostand", t):
        return "balance"
    if re.search(r"\bsoll\b|debit|paid\s*out|money\s*out|withdraw|ausgang|belastung|ausgaben|abbuchung", t):
        return "out"
    if re.search(r"\bhaben\b|credit|paid\s*in|money\s*in|deposit|eingang|gutschrift|einnahmen", t):
        return "in"
    if re.search(r"betrag|amount|\beur\b|\busd\b|\bgbp\b|summe|value", t):
        return "amount"
    if t.split()[0] in LOCATION_HEADERS:
        return "location"
    if any(word in DESC_HEADERS for word in re.split(r"\W+", t)):
        return "description"
    return "other"


def _is_header(line):
    words = {re.sub(r"[^\wäöüß-]", "", w.text.lower()) for w in line.words}
    hits = len(words & HEADER_WORDS)
    return hits >= 2 and not find_amounts(line.text, []) and hits >= len(words) / 3


# --------------------------------------------------------------------------- main

@dataclass
class Row:
    line: Line
    dates: list
    amounts: list
    extra: list = field(default_factory=list)  # continuation lines
    header: list | None = None
    sticky: bool = False  # date comes from a date heading above, not this line


def extract_statement(pdf_source, debug=False):
    """Parse a statement PDF into transactions and statement details."""
    lines, method = read_lines(pdf_source)
    if debug:
        for ln in lines:
            print(f"[page {ln.page}] {ln.text}")
    full_text = "\n".join(ln.text for ln in lines)

    rows, summaries, period_lines = [], [], []
    header = None
    header_page = None
    last_row = None
    line_gaps = []
    # Some statements group bookings under a date heading ("Montag, 3. August 2026")
    # and leave the date off each booking line. Only trust that when it happens twice.
    headings = sum(1 for ln in lines if _date_heading(ln))
    sticky = None

    for idx, ln in enumerate(lines):
        if _is_header(ln):
            header, header_page, last_row = _header_columns(ln), ln.page, None
            continue
        dates = find_dates(ln.text)
        amounts = find_amounts(ln.text, [(d.start, d.end) for d in dates])
        for a in amounts:
            span = ln.words_in(a.start, a.end)
            a.x0, a.x1 = ln.words[span[0]].x0, ln.words[span[-1]].x1

        if len(dates) >= 2 and not amounts and PERIOD_HINT.search(ln.text):
            period_lines.append((ln, dates))
        if SUMMARY.search(ln.text):
            summaries.append((ln, dates, amounts))
            last_row = None
            continue
        if headings >= 2 and dates and not amounts and _date_heading(ln):
            sticky, last_row = dates[0], None
            continue
        if sticky and amounts and not dates and re.search(r"[A-Za-zÄÖÜäöü]{2}", ln.text[:amounts[-1].start]):
            row = Row(ln, [sticky], amounts, header=header, sticky=True)
            rows.append(row)
            if last_row is not None and last_row.line.page == ln.page:
                line_gaps.append(ln.top - last_row.line.top)
            last_row = row
            continue
        if dates and amounts and dates[0].start < amounts[-1].start:
            if len(dates) >= 2 and PERIOD_HINT.search(ln.text) and dates[1].start < amounts[0].start \
                    and re.search(r"\b(bis|to)\b|[–—]| - ", ln.text[dates[0].end:dates[1].start]):
                period_lines.append((ln, dates))
            row = Row(ln, dates, amounts, header=header if header_page == ln.page or header else None)
            rows.append(row)
            if last_row is not None and last_row.line.page == ln.page:
                line_gaps.append(ln.top - last_row.line.top)
            last_row = row
            continue
        if dates and not amounts and len(dates) >= 2:
            period_lines.append((ln, dates))
        # Continuation of the previous booking's text (no date of its own).
        if last_row is not None and ln.page == last_row.line.page and not dates:
            prev = last_row.extra[-1] if last_row.extra else last_row.line
            gap = ln.top - prev.top
            typical = median(line_gaps) if line_gaps else 14.0
            if 0 < gap <= max(typical * 0.95, 13.5) and len(last_row.extra) < 3 and not amounts:
                last_row.extra.append(ln)
                continue
        if ln.page != (last_row.line.page if last_row else None) or dates:
            last_row = None

    if debug:
        print(f"\n{len(rows)} candidate rows, {len(summaries)} summary lines, method={method}")

    result = _assemble(lines, rows, summaries, period_lines, method, full_text)
    if not result["is_statement"]:
        paired = _neighbour_date_rows(lines)
        if paired:
            result = _assemble(lines, paired, summaries, period_lines, method, full_text)
    return result


def _assemble(lines, rows, summaries, period_lines, method, full_text):
    order = _date_order(rows + [type("S", (), {"dates": d})() for _, d in period_lines])
    ref = _reference_date(rows, period_lines, summaries, full_text, order)
    transactions = _build_transactions(rows, order, ref)
    transactions.sort(key=lambda t: t["date"])

    opening, closing = _balances(summaries, rows, transactions)
    period_start, period_end = _period(period_lines, order, ref)
    if not (period_start and period_end) and transactions:
        period_start = date.fromisoformat(transactions[0]["date"])
        period_end = date.fromisoformat(transactions[-1]["date"])
        month = Counter(t["date"][:7] for t in transactions).most_common(1)[0][0]
    elif period_start and period_end:
        mid = period_start + (period_end - period_start) / 2
        month = f"{mid.year:04d}-{mid.month:02d}"
    else:
        month = None

    kind = "Bank account" if ACCOUNT_HINT.search(full_text) and not re.search(r"kreditkart|credit\s*card", full_text, re.I) \
        else "Credit card" if CARD_HINT.search(full_text) \
        else "Bank account" if ACCOUNT_HINT.search(full_text) else "Statement"
    currency = _statement_currency(rows) or _currency(rows, summaries, full_text)
    reconciled = _reconcile(opening, closing, transactions)

    is_statement = len(transactions) >= 3 or (len(transactions) >= 1 and bool(STATEMENT_HINT.search(full_text)))
    reason = None
    if not lines:
        reason = "The PDF has no readable text, and on-device OCR found nothing either."
    elif not is_statement:
        reason = "This PDF doesn't look like a bank or credit-card statement: no lines with a date and an amount were found."

    return {
        "is_statement": is_statement,
        "reason": reason,
        "kind": kind,
        "currency": currency,
        "method": method,
        "month": month,
        "period_start": period_start.isoformat() if period_start else None,
        "period_end": period_end.isoformat() if period_end else None,
        "opening_balance": opening,
        "closing_balance": closing,
        "reconciled": reconciled,
        "transactions": transactions if is_statement else [],
    }


# --------------------------------------------------------------------------- dates

def _date_order(rows):
    """'dmy' or 'mdy' for ambiguous numeric dates, decided for the whole document."""
    dmy = mdy = 0
    for r in rows:
        for d in r.dates:
            if not d.ambiguous:
                continue
            a, b = d.ambiguous
            if a > 12:
                dmy += 1
            elif b > 12:
                mdy += 1
    if mdy > dmy:
        return "mdy"
    return "dmy"


def _resolve(d, order, ref):
    if d.ambiguous:
        a, b = d.ambiguous
        day, month = (a, b) if order == "dmy" else (b, a)
    else:
        day, month = d.day, d.month
    year = d.year
    if year is None:
        base = ref or date.today()
        options = []
        for y in (base.year - 1, base.year, base.year + 1):
            try:
                options.append(date(y, month, day))
            except ValueError:
                pass
        if not options:
            return None
        return min(options, key=lambda x: abs((x - base).days))
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _reference_date(rows, period_lines, summaries, full_text, order):
    """A date with a known year, to give year-less dates ('03.08.') their year."""
    full = []
    for _, dates in period_lines:
        full += [d for d in dates if d.year]
    for _, dates, _ in summaries:
        full += [d for d in dates if d.year]
    for r in rows:
        full += [d for d in r.dates if d.year]
    if not full:
        for d in find_dates(full_text):
            if d.year:
                full.append(d)
    resolved = [x for x in (_resolve(d, order, None) for d in full) if x]
    return max(resolved) if resolved else None


def _period(period_lines, order, ref):
    best = None
    for ln, dates in period_lines:
        ds = [x for x in (_resolve(d, order, ref) for d in dates[:2]) if x]
        if len(ds) == 2 and timedelta(days=20) <= ds[1] - ds[0] <= timedelta(days=95):
            score = 2 if re.search(r"abrechnung|zeitraum|period|vom|from|statement", ln.text, re.I) else 1
            if best is None or score > best[0]:
                best = (score, ds[0], ds[1])
    return (best[1], best[2]) if best else (None, None)


# --------------------------------------------------------------------------- transactions

def _build_transactions(rows, order, ref):
    if not rows:
        return []
    _assign_roles(rows)
    signed = _decide_direction(rows)

    out = []
    for row, value in zip(rows, signed):
        if value is None:
            continue
        tx_date = _resolve(row.dates[0], order, ref)
        if tx_date is None:
            continue
        desc, location, details = _describe(row)
        out.append({
            "date": tx_date.isoformat(),
            "description": desc,
            "location": location,
            "details": details,
            "amount": round(value, 2),
        })
    return out


def _assign_roles(rows):
    """Give every amount on every row a role: amount / out / in / balance / fx."""
    main_currency = _statement_currency(rows)

    for r in rows:
        numeric_cols = [c for c in (r.header or []) if c["role"] in ("amount", "out", "in", "balance", "fx")]
        for a in r.amounts:
            if numeric_cols:
                def dist(c):
                    if a.x1 >= c["x0"] - 2 and a.x0 <= c["x1"] + 2:
                        return 0
                    return min(abs(a.x1 - c["x1"]), abs(a.x0 - c["x0"]))
                a.role = min(numeric_cols, key=dist)["role"]
            # A different currency than the rest of the statement is the original
            # foreign amount of a card payment, not what was charged.
            if a.currency and main_currency and a.currency != main_currency and len(r.amounts) > 1:
                a.role = "fx"
            elif a.currency and not main_currency and len(r.amounts) > 1 and a is not r.amounts[-1]:
                a.role = "fx"
        if not main_currency:
            for a in r.amounts:
                if a.currency and a is not r.amounts[-1] and not r.amounts[-1].currency:
                    a.role = "fx"

    # Without header roles: look at the amount columns' positions.
    if not any(a.role in ("out", "in", "balance") for r in rows for a in r.amounts):
        clusters = _x_clusters([a for r in rows for a in r.amounts if a.role != "fx"])
        if len(clusters) >= 2:
            _roles_from_numbers(rows, clusters)


def _statement_currency(rows):
    """Currency of the charged amounts: from the table header ('Betrag EUR'), else
    the currency shown on each row's rightmost amount."""
    for r in rows:
        for c in r.header or []:
            if c["role"] in ("amount", "out", "in"):
                m = re.search(r"\b(EUR|USD|GBP|CHF)\b|[€$£]", c["text"])
                if m:
                    return m.group(1) or CURRENCY_CODE[m.group(0)]
    marks = Counter(r.amounts[-1].currency for r in rows if r.amounts and r.amounts[-1].currency)
    return marks.most_common(1)[0][0] if marks else ""


def _x_clusters(amounts, tol=14):
    xs = sorted(a.x1 for a in amounts)
    clusters = []
    for x in xs:
        if clusters and x - clusters[-1][-1] <= tol:
            clusters[-1].append(x)
        else:
            clusters.append([x])
    return [median(c) for c in clusters if len(c) >= 2]


def _roles_from_numbers(rows, clusters):
    def col(a):
        return min(range(len(clusters)), key=lambda i: abs(a.x1 - clusters[i]))

    per_row = [{col(a): a for a in r.amounts if a.role != "fx"} for r in rows]
    right = len(clusters) - 1
    # Running balance: rightmost column present on (almost) every row and
    # changing by exactly the row's other amount.
    has_right = [right in pr and len(pr) >= 2 for pr in per_row]
    if sum(has_right) >= 0.8 * len(rows):
        matches = 0
        for i in range(1, len(rows)):
            if has_right[i] and has_right[i - 1]:
                delta = abs(per_row[i][right].value * _sgn(per_row[i][right]) -
                            per_row[i - 1][right].value * _sgn(per_row[i - 1][right]))
                others = [a.value for c, a in per_row[i].items() if c != right]
                if any(abs(delta - v) < 0.011 for v in others):
                    matches += 1
        if matches >= 0.6 * max(1, sum(has_right) - 1):
            for pr in per_row:
                if right in pr and len(pr) >= 2:
                    pr[right].role = "balance"
    # Separate debit / credit columns: each row uses exactly one of two columns.
    remaining = [{c: a for c, a in pr.items() if a.role == "amount"} for pr in per_row]
    used = Counter(c for pr in remaining for c in pr)
    if len(used) == 2 and all(len(pr) == 1 for pr in remaining if pr):
        (c1, n1), (c2, n2) = used.most_common(2)
        if n2 >= 1 and not any(a.sign for pr in remaining for a in pr.values()):
            for pr in remaining:
                for c, a in pr.items():
                    a.role = "out" if c == c1 else "in"  # most rows are spending


def _sgn(a):
    return -1 if a.sign < 0 or a.marker in ("S", "DR", "OD") else 1


def _decide_direction(rows):
    """Signed value per row (positive = money out) or None when the row has no usable amount."""
    values = []
    kinds = []  # how each row's direction was decided
    for r in rows:
        main = [a for a in r.amounts if a.role in ("amount", "out", "in")]
        if not main:
            values.append(None); kinds.append(None)
            continue
        a = main[-1] if len(main) > 1 and main[-1].role == main[0].role else main[0]
        if a.role == "out":
            values.append(a.value); kinds.append("column")
        elif a.role == "in":
            values.append(-a.value); kinds.append("column")
        elif a.marker in ("S", "DR"):
            values.append(a.value); kinds.append("marker")
        elif a.marker in ("H", "CR"):
            values.append(-a.value); kinds.append("marker")
        else:
            values.append(a.value * (a.sign or 1)); kinds.append("sign" if a.sign else "plain")

    # Rows whose direction is only shown by a sign: is "-" money out or in?
    signed = [(i, v) for i, (v, k) in enumerate(zip(values, kinds)) if k == "sign"]
    plain = [i for i, k in enumerate(kinds) if k == "plain"]
    marked = [i for i, k in enumerate(kinds) if k == "marker"]

    if signed or plain:
        neg = sum(1 for _, v in signed if v < 0)
        pos = sum(1 for _, v in signed if v > 0) + len(plain)
        income_votes = 0
        for i, v in signed:
            if INCOME_HINT.search(_row_text(rows[i])):
                income_votes += 1 if v < 0 else -1  # +1 means "negative = money in"
        negative_is_out = neg > pos
        if income_votes >= 2 and negative_is_out:
            negative_is_out = False
        elif income_votes <= -2 and not negative_is_out:
            negative_is_out = True
        if negative_is_out:
            for i, _ in signed:
                values[i] = -values[i]
            for i in plain:  # unsigned lines in a statement where "-" means out are money in
                values[i] = -values[i]

    # Marker statements where only one side is marked (e.g. "600.00 CR"):
    # unmarked lines are the other direction.
    if marked:
        markers = {rows[i].amounts and next((a.marker for a in rows[i].amounts if a.marker), "") for i in marked}
        if markers <= {"CR", "H"}:
            for i in plain:
                pass  # already positive = out
        elif markers <= {"S", "DR"}:
            for i in plain:
                values[i] = -abs(values[i])

    # Unsigned single-column statements: lines that read like income are money in.
    if plain and not signed and not marked:
        for i in plain:
            if INCOME_HINT.search(_row_text(rows[i])):
                values[i] = -abs(values[i])
    return values


def _row_text(r):
    return " ".join([r.line.text] + [x.text for x in r.extra])


def _describe(row):
    ln = row.line
    taken = set()
    for d in ([] if row.sticky else row.dates):
        taken.update(ln.words_in(d.start, d.end))
    for a in row.amounts:
        taken.update(ln.words_in(a.start, a.end))
    loc_col = next((c for c in (row.header or []) if c["role"] == "location"), None)
    first_amount_x = min((a.x0 for a in row.amounts), default=10 ** 6)
    desc_words, loc_words = [], []
    for i, w in enumerate(ln.words):
        if i in taken or re.fullmatch(rf"(?:{CURRENCY})", w.text):
            continue
        if loc_col and loc_col["x0"] - 3 <= w.x0 < first_amount_x:
            loc_words.append(w.text)
        else:
            desc_words.append(w.text)
    parts = [" ".join(desc_words)] + [x.text for x in row.extra]
    raw = " · ".join(p for p in parts if p.strip())

    # The merchant: the first part that is not just a booking type or reference.
    description = ""
    for p in parts:
        cleaned = REFERENCE_NOISE.sub(" ", p)
        cleaned = BOOKING_WORDS.sub(" ", cleaned)
        cleaned = re.sub(r"^[\s/·:,-]+|[\s/·:,-]+$", "", re.sub(r"\s{2,}", " ", cleaned))
        if re.search(r"[A-Za-zÄÖÜäöü]{2,}", cleaned):
            description = cleaned
            break
    if not description:
        description = parts[0].strip() or raw
    details = raw if raw != description else ""
    return description, " ".join(loc_words), details


# --------------------------------------------------------------------------- balances

def _balance_value(amounts):
    if not amounts:
        return None
    a = amounts[-1]
    negative = a.sign < 0 or a.marker in ("S", "DR", "OD")
    return round(-a.value if negative else a.value, 2)


def _balances(summaries, rows, transactions):
    opening = closing = None
    generic = []
    for ln, _dates, amounts in summaries:
        value = _balance_value(amounts)
        if value is None:
            continue
        if OPENING.search(ln.text) and opening is None:
            opening = value
        elif CLOSING.search(ln.text):
            closing = value
        elif GENERIC_BALANCE.search(ln.text):
            generic.append(value)
    if generic:
        if opening is None and (closing is not None or len(generic) >= 2):
            opening = generic[0]
        if closing is None and (opening is not None and len(generic) >= 2 or len(generic) == 1 and opening is not None):
            closing = generic[-1]
        if opening is None and closing is None and len(generic) == 1:
            closing = generic[0]

    # Running balance column.
    bals = [(r, a) for r in rows for a in r.amounts if a.role == "balance"]
    if bals and closing is None:
        closing = _balance_value([bals[-1][1]])
    return opening, closing


def _reconcile(opening, closing, transactions):
    if opening is None or closing is None or not transactions:
        return None
    total = sum(t["amount"] for t in transactions)
    diff = round(closing - opening, 2)
    return abs(diff - total) < 0.02 or abs(diff + total) < 0.02


def _currency(rows, summaries, text):
    marks = Counter(a.currency for r in rows for a in r.amounts if a.currency and a.role != "fx")
    marks.update(a.currency for _, _, amounts in summaries for a in amounts if a.currency)
    if marks:
        return marks.most_common(1)[0][0]
    words = Counter(re.findall(r"\b(EUR|USD|GBP|CHF)\b", text))
    if words:
        return words.most_common(1)[0][0]
    if re.search(r"£|sort\s+code|\bplc\b", text, re.I):
        return "GBP"
    if "$" in text:
        return "USD"
    return "EUR"


# --------------------------------------------------------------------------- date on a neighbouring line

def _neighbour_date_rows(lines):
    """Layouts that print the date on its own line just above or below the
    merchant and amount ('Shell Station  -43,66 €' / '02.11.2026 · Kartenzahlung').
    Accepted only when one offset (+1 or -1) explains most amount lines."""
    info = []
    for ln in lines:
        dates = find_dates(ln.text)
        amounts = find_amounts(ln.text, [(d.start, d.end) for d in dates])
        info.append((dates, amounts))
    amount_lines = [i for i, (d, a) in enumerate(info)
                    if a and not d and not SUMMARY.search(lines[i].text)
                    and re.search(r"[A-Za-zÄÖÜäöü]{2}", lines[i].text[:a[-1].start])]
    if len(amount_lines) < 3:
        return []

    def date_only(j):
        return 0 <= j < len(lines) and info[j][0] and not info[j][1] and lines[j].page == lines[i].page

    best = []
    for offset in (1, -1):
        rows = []
        for i in amount_lines:
            if date_only(i + offset):
                ln = lines[i]
                for a in info[i][1]:
                    span = ln.words_in(a.start, a.end)
                    a.x0, a.x1 = ln.words[span[0]].x0, ln.words[span[-1]].x1
                rows.append(Row(ln, [info[i + offset][0][0]], info[i][1], extra=[lines[i + offset]], sticky=True))
        if len(rows) > len(best):
            best = rows
    return best if len(best) >= 0.7 * len(amount_lines) else []

