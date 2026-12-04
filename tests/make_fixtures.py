"""Generate made-up statements in many layouts, each with an answer key (.json).

    pip install reportlab           # only needed to regenerate
    python tests/make_fixtures.py   # writes tests/fixtures/

All names, accounts and amounts are invented. Answer-key amounts use the
app's convention: positive = money out, negative = money in.
"""
import json, random, sys
from datetime import date, timedelta
from pathlib import Path
from reportlab.lib.pagesizes import A4, letter
from reportlab.pdfgen import canvas

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "fixtures"
OUT.mkdir(exist_ok=True)
random.seed(7)

SPEND = [("EDEKA Center Mitte", "Berlin"), ("REWE Markt", "Berlin"), ("Lidl sagt Danke", "Berlin"),
         ("Rossmann Filiale 2231", "Berlin"), ("Zalando SE", "Berlin"), ("Spotify AB", "Stockholm"),
         ("BVG Ticket App", "Berlin"), ("Burger King 1123", "Berlin"), ("Netflix.com", "Amsterdam"),
         ("DB Vertrieb GmbH", "Frankfurt"), ("Apotheke am Markt", "Berlin"), ("Shell Station", "Potsdam"),
         ("IKEA Tempelhof", "Berlin"), ("Starbucks Coffee", "Berlin"), ("Amazon EU S.a.r.l.", "Luxemburg")]
UK = [("TESCO STORES 3021", "London"), ("SAINSBURYS", "London"), ("PRET A MANGER", "London"),
      ("TFL TRAVEL CH", "London"), ("BOOTS 1123", "London"), ("AMAZON.CO.UK", ""), ("NETFLIX.COM", ""),
      ("COSTA COFFEE", "London"), ("UBER *TRIP", "London"), ("ASDA SUPERSTORE", "Croydon")]
US = [("WHOLE FOODS MKT #10234", "AUSTIN TX"), ("STARBUCKS STORE 1123", "AUSTIN TX"), ("SHELL OIL 5744", "AUSTIN TX"),
      ("AMAZON.COM*2K4LM", "SEATTLE WA"), ("SPOTIFY USA", "NEW YORK NY"), ("UBER *TRIP", "SAN FRANCISCO CA"),
      ("TARGET 00012345", "AUSTIN TX"), ("CHIPOTLE 2231", "AUSTIN TX"), ("CVS/PHARMACY #4411", "AUSTIN TX")]


def de(v, sign=False):
    s = f"{abs(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return (("-" if v < 0 else "+") + s) if sign else s


def en(v):
    return f"{v:,.2f}"


def txs(pool, n, start, days, incomes=()):
    rows = []
    for _ in range(n):
        d = start + timedelta(days=random.randint(0, days - 1))
        m, loc = random.choice(pool)
        rows.append({"date": d, "desc": m, "loc": loc, "amount": round(random.uniform(2, 90), 2)})
    for d_off, desc, amt in incomes:
        rows.append({"date": start + timedelta(days=d_off), "desc": desc, "loc": "", "amount": amt})
    rows.sort(key=lambda r: r["date"])
    return rows


def truth(name, rows, opening, closing, month, extra=None):
    t = {"month": month, "opening": opening, "closing": closing,
         "transactions": [{"date": r["date"].isoformat(), "amount": r["amount"], "desc": r["desc"]} for r in rows]}
    if extra:
        t.update(extra)
    (OUT / f"{name}.json").write_text(json.dumps(t, indent=1))


class Doc:
    def __init__(self, name, size=A4):
        self.c = canvas.Canvas(str(OUT / f"{name}.pdf"), pagesize=size)
        self.w, self.h = size
        self.y = self.h - 60

    def text(self, x, s, font="Helvetica", size=9, right=False):
        self.c.setFont(font, size)
        (self.c.drawRightString if right else self.c.drawString)(x, self.y, s)

    def nl(self, dy=13):
        self.y -= dy
        if self.y < 70:
            self.c.setFont("Helvetica", 7)
            self.c.drawString(40, 40, "Seite / Page footer text – Musterbank AG, Musterstraße 1, 10115 Berlin, BIC MUSTDEBBXXX")
            self.c.showPage()
            self.y = self.h - 60
            return True
        return False

    def save(self):
        self.c.save()


# ---------------------------------------------------------------- A: German Girokonto, signed, multi-line, two dates
def giro():
    start = date(2026, 8, 1)
    rows = txs(SPEND, 34, start, 31, [(0, "Miete August", 850.00), (14, "Gehalt August ACME GmbH", -2450.00),
                                       (2, "Rundfunkbeitrag", 18.36)])
    opening = 1523.40
    bal = opening - sum(r["amount"] for r in rows)  # bank account: money out lowers the balance
    d = Doc("a_giro_de")
    d.text(40, "Musterbank Berlin", "Helvetica-Bold", 14); d.nl(20)
    d.text(40, "Kontoauszug 8/2026   Girokonto   IBAN DE12 3456 7890 1234 5678 90"); d.nl()
    d.text(40, "Max Mustermann, Beispielweg 5, 10115 Berlin"); d.nl(24)
    d.text(40, f"Kontostand am 31.07.2026"); d.text(555, f"{de(opening)} EUR", right=True); d.nl(22)
    d.text(40, "Buchung", "Helvetica-Bold"); d.text(95, "Valuta", "Helvetica-Bold"); d.text(150, "Erläuterung", "Helvetica-Bold"); d.text(555, "Betrag EUR", "Helvetica-Bold", right=True); d.nl(16)
    for r in rows:
        kind = "Gutschrift" if r["amount"] < 0 else ("Dauerauftrag" if "Miete" in r["desc"] else "Kartenzahlung")
        dd = r["date"].strftime("%d.%m.%Y")
        d.text(40, dd); d.text(95, dd); d.text(150, kind); d.text(555, de(-r["amount"], sign=True), right=True); d.nl(11)
        d.text(150, f"{r['desc']} {r['loc']}".strip()); d.nl(11)
        if kind == "Kartenzahlung":
            d.text(150, f"Karte Nr. 1234 {random.randint(100000, 999999)} Ref. {random.randint(10**8, 10**9)}"); d.nl(11)
        d.nl(4)
    d.nl(8)
    d.text(40, "Kontostand am 31.08.2026", "Helvetica-Bold"); d.text(555, f"{de(bal)} EUR", "Helvetica-Bold", right=True); d.nl()
    d.save()
    truth("a_giro_de", rows, opening, round(bal, 2), "2026-08")


# ---------------------------------------------------------------- B: Soll / Haben columns, dates without year
def soll_haben():
    start = date(2026, 7, 1)
    rows = txs(SPEND, 22, start, 31, [(4, "Lohn Juli Beispiel GmbH", -1980.00), (20, "Erstattung Zalando", -39.95)])
    opening = 1200.00
    bal = opening - sum(r["amount"] for r in rows)
    d = Doc("b_soll_haben")
    d.text(40, "Volks- und Raiffeisenbank Musterstadt eG", "Helvetica-Bold", 13); d.nl(18)
    d.text(40, "Kontoauszug Nr. 7/2026 vom 31.07.2026   Konto 123456789"); d.nl(24)
    d.text(40, "alter Kontostand vom 30.06.2026"); d.text(555, f"{de(opening)} H", right=True); d.nl(20)
    d.text(40, "Bu-Tag", "Helvetica-Bold"); d.text(85, "Wert", "Helvetica-Bold"); d.text(130, "Vorgang", "Helvetica-Bold")
    d.text(470, "Soll", "Helvetica-Bold", right=True); d.text(555, "Haben", "Helvetica-Bold", right=True); d.nl(16)
    for r in rows:
        dd = r["date"].strftime("%d.%m.")
        d.text(40, dd); d.text(85, dd); d.text(130, f"{'Gutschrift' if r['amount'] < 0 else 'Lastschrift'} {r['desc']}")
        if r["amount"] > 0: d.text(470, de(r["amount"]), right=True)
        else: d.text(555, de(-r["amount"]), right=True)
        d.nl()
    d.nl(8)
    d.text(40, "neuer Kontostand vom 31.07.2026", "Helvetica-Bold"); d.text(555, f"{de(bal)} {'H' if bal >= 0 else 'S'}", "Helvetica-Bold", right=True)
    d.save()
    truth("b_soll_haben", rows, opening, round(bal, 2), "2026-07")


# ---------------------------------------------------------------- C: UK bank, paid out / paid in / balance, "03 Aug 2026"
def uk():
    start = date(2026, 6, 1)
    rows = txs(UK, 30, start, 30, [(25, "SALARY ACME LTD", -2100.00), (1, "DD COUNCIL TAX", 145.00)])
    opening = 812.33
    bal = opening
    d = Doc("c_uk_bank")
    d.text(40, "Example Bank plc", "Helvetica-Bold", 14); d.nl(18)
    d.text(40, "Your Current Account statement   1 June 2026 to 30 June 2026"); d.nl()
    d.text(40, "Sort code 12-34-56   Account number 12345678"); d.nl(24)
    d.text(40, "Date", "Helvetica-Bold"); d.text(115, "Description", "Helvetica-Bold"); d.text(400, "Paid out", "Helvetica-Bold", right=True)
    d.text(475, "Paid in", "Helvetica-Bold", right=True); d.text(555, "Balance", "Helvetica-Bold", right=True); d.nl(16)
    d.text(40, "01 Jun 2026"); d.text(115, "BALANCE BROUGHT FORWARD"); d.text(555, en(opening), right=True); d.nl()
    for r in rows:
        bal -= r["amount"]
        d.text(40, r["date"].strftime("%d %b %Y")); d.text(115, f"{r['desc']} {r['loc']}".strip())
        if r["amount"] > 0: d.text(400, en(r["amount"]), right=True)
        else: d.text(475, en(-r["amount"]), right=True)
        d.text(555, en(bal) if bal >= 0 else f"{en(-bal)} OD", right=True)
        d.nl()
    d.text(40, "30 Jun 2026"); d.text(115, "BALANCE CARRIED FORWARD"); d.text(555, en(bal) if bal >= 0 else f"{en(-bal)} OD", right=True)
    d.save()
    truth("c_uk_bank", rows, opening, round(bal, 2), "2026-06")


# ---------------------------------------------------------------- D: US credit card, MM/DD dates, payments negative
def us_card():
    start = date(2026, 8, 4)
    rows = txs(US, 26, start, 31, [(10, "PAYMENT - THANK YOU", -600.00), (18, "AMAZON.COM REFUND", -24.99)])
    previous = 1340.12
    new = previous + sum(r["amount"] for r in rows)
    d = Doc("d_us_card", letter)
    d.text(40, "EXAMPLE CARD SERVICES", "Helvetica-Bold", 14); d.nl(18)
    d.text(40, "Account ending in 4321    Statement Period: 08/04/2026 - 09/03/2026"); d.nl(20)
    d.text(40, "Previous Balance"); d.text(250, f"${en(previous)}"); d.nl()
    d.text(40, "New Balance"); d.text(250, f"${en(new)}"); d.nl()
    d.text(40, "Minimum Payment Due 09/28/2026"); d.text(250, "$35.00"); d.nl(24)
    d.text(40, "Trans Date", "Helvetica-Bold"); d.text(100, "Post Date", "Helvetica-Bold"); d.text(160, "Description", "Helvetica-Bold"); d.text(570, "Amount", "Helvetica-Bold", right=True); d.nl(16)
    for r in rows:
        dd = r["date"].strftime("%m/%d"); pd = (r["date"] + timedelta(days=1)).strftime("%m/%d")
        d.text(40, dd); d.text(100, pd); d.text(160, f"{r['desc']} {r['loc']}".strip())
        d.text(570, (f"-${en(-r['amount'])}" if r["amount"] < 0 else f"${en(r['amount'])}"), right=True); d.nl()
    d.save()
    truth("d_us_card", rows, previous, round(new, 2), "2026-08")


# ---------------------------------------------------------------- E: N26-style, ISO date in the middle, € suffix
def n26():
    start = date(2026, 5, 1)
    rows = txs(SPEND, 24, start, 31, [(0, "Arbeitgeber GmbH Gehalt", -2300.00)])
    opening = 410.00
    bal = opening - sum(r["amount"] for r in rows)
    d = Doc("e_n26_like")
    d.text(40, "Kontoauszug", "Helvetica-Bold", 16); d.nl(18)
    d.text(40, "01.05.2026 bis 31.05.2026   Max Mustermann   IBAN DE00 1001 1001 2620 0000 00"); d.nl(24)
    d.text(40, "Beschreibung", "Helvetica-Bold"); d.text(330, "Verbuchungsdatum", "Helvetica-Bold"); d.text(555, "Betrag", "Helvetica-Bold", right=True); d.nl(18)
    for r in rows:
        d.text(40, r["desc"], "Helvetica-Bold"); d.text(330, r["date"].isoformat())
        d.text(555, ("+" if r["amount"] < 0 else "-") + de(abs(r["amount"])) + "€", right=True); d.nl(11)
        d.text(40, "Mastercard • " + random.choice(["Lebensmittel", "Shopping", "Transport", "Freizeit"]) if r["amount"] > 0 else "Gutschrift", size=8); d.nl(18)
    d.nl()
    d.text(40, "Alter Kontostand"); d.text(555, f"+{de(opening)}€", right=True); d.nl()
    d.text(40, "Neuer Kontostand"); d.text(555, ("+" if bal >= 0 else "-") + de(abs(bal)) + "€", right=True)
    d.save()
    truth("e_n26_like", rows, opening, round(bal, 2), "2026-05")


# ---------------------------------------------------------------- F: S/H suffix (DKB style)
def sh_suffix():
    start = date(2026, 4, 1)
    rows = txs(SPEND, 20, start, 30, [(9, "Einzahlung Bareinzahlung", -300.00)])
    opening = 95.50
    bal = opening - sum(r["amount"] for r in rows)
    d = Doc("f_sh_suffix")
    d.text(40, "Beispiel Kreditbank AG – Kontoauszug April 2026", "Helvetica-Bold", 12); d.nl(24)
    d.text(40, "Buchungstag", "Helvetica-Bold"); d.text(110, "Wertstellung", "Helvetica-Bold"); d.text(180, "Buchungstext", "Helvetica-Bold"); d.text(555, "Betrag", "Helvetica-Bold", right=True); d.nl(16)
    d.text(180, "Saldo alt"); d.text(555, f"{de(abs(opening))} {'H' if opening >= 0 else 'S'}", right=True); d.nl()
    for r in rows:
        dd = r["date"].strftime("%d.%m.%Y")
        d.text(40, dd); d.text(110, dd); d.text(180, f"{r['desc']} {r['loc']}".strip())
        d.text(555, f"{de(abs(r['amount']))} {'S' if r['amount'] > 0 else 'H'}", right=True); d.nl()
    d.text(180, "Saldo neu"); d.text(555, f"{de(abs(bal))} {'H' if bal >= 0 else 'S'}", right=True)
    d.save()
    truth("f_sh_suffix", rows, opening, round(bal, 2), "2026-04")


# ---------------------------------------------------------------- G: trailing minus, short year, foreign currency column
def trailing_minus():
    start = date(2026, 3, 3)
    rows = txs(SPEND, 18, start, 30, [(12, "Zahlung erhalten - Danke", -400.00)])
    for r in rows[:3]:
        if r["amount"] > 0:
            r["fx"] = ("USD", round(r["amount"] * 1.09, 2))
    opening = 812.10
    new = opening + sum(r["amount"] for r in rows)  # credit card: purchases raise the balance owed
    d = Doc("g_trailing_minus")
    d.text(40, "Muster Visa Card – Umsatzaufstellung", "Helvetica-Bold", 12); d.nl(16)
    d.text(40, "Abrechnungszeitraum 03.03.26 - 02.04.26"); d.nl(22)
    d.text(40, "Datum", "Helvetica-Bold"); d.text(100, "Umsatz", "Helvetica-Bold"); d.text(420, "Fremdwährung", "Helvetica-Bold", right=True); d.text(555, "Betrag EUR", "Helvetica-Bold", right=True); d.nl(16)
    d.text(100, "Saldo aus Vorabrechnung"); d.text(555, de(opening), right=True); d.nl()
    for r in rows:
        d.text(40, r["date"].strftime("%d.%m.%y")); d.text(100, f"{r['desc']} {r['loc']}".strip())
        if "fx" in r: d.text(420, f"{r['fx'][0]} {de(r['fx'][1])}", right=True)
        d.text(555, de(abs(r["amount"])) + ("-" if r["amount"] < 0 else ""), right=True); d.nl()
    d.text(100, "Neuer Saldo", "Helvetica-Bold"); d.text(555, de(new), "Helvetica-Bold", right=True)
    d.save()
    truth("g_trailing_minus", rows, opening, round(new, 2), "2026-03")


# ---------------------------------------------------------------- I: not a statement
def letter_doc():
    d = Doc("i_not_a_statement")
    d.text(40, "Einladung zum Sommerfest", "Helvetica-Bold", 14); d.nl(24)
    for line in ["Liebe Nachbarinnen und Nachbarn,", "am 15.08.2026 feiern wir ab 16:00 Uhr im Hof unser Sommerfest.",
                 "Der Beitrag für Getränke beträgt 5,00 € pro Person, Kinder frei.", "Bitte meldet euch bis zum 01.08.2026 an.",
                 "Für das Buffet haben wir bereits 120,50 € gesammelt – danke!", "", "Viele Grüße", "Eure Hausgemeinschaft"]:
        d.text(40, line, size=11); d.nl(16)
    d.save()


giro(); soll_haben(); uk(); us_card(); n26(); sh_suffix(); trailing_minus(); letter_doc()
print(sorted(p.name for p in OUT.iterdir()))


# ---------------------------------------------------------------- J: Revolut-like, "Aug 3, 2026", €-prefix, money out/in/balance, 2 pages
def revolut():
    start = date(2026, 2, 1)
    rows = txs(SPEND, 48, start, 28, [(3, "Top-up by *1234", -500.00), (17, "Payment from Max Mustermann", -45.00)])
    opening = 120.00; bal = opening
    d = Doc("j_revolut_like")
    d.text(40, "EUR Statement", "Helvetica-Bold", 16); d.nl(16)
    d.text(40, "Generated on the 3 March 2026"); d.nl(); d.text(40, "Revolut Bank UAB"); d.nl(24)
    d.text(40, "Balance summary", "Helvetica-Bold"); d.nl()
    d.text(40, "Opening balance"); d.text(300, f"€{en(opening)}"); d.nl()
    closing = opening - sum(r["amount"] for r in rows)
    d.text(40, "Closing balance"); d.text(300, f"€{en(closing)}"); d.nl(24)
    d.text(40, "Account transactions from February 1, 2026 to February 28, 2026", "Helvetica-Bold"); d.nl(18)
    def header():
        d.text(40, "Date", "Helvetica-Bold"); d.text(130, "Description", "Helvetica-Bold"); d.text(420, "Money out", "Helvetica-Bold", right=True)
        d.text(490, "Money in", "Helvetica-Bold", right=True); d.text(560, "Balance", "Helvetica-Bold", right=True); d.nl(16)
    header()
    for r in rows:
        bal -= r["amount"]
        d.text(40, r["date"].strftime("%b %-d, %Y")); d.text(130, r["desc"])
        if r["amount"] > 0: d.text(420, f"€{en(r['amount'])}", right=True)
        else: d.text(490, f"€{en(-r['amount'])}", right=True)
        d.text(560, f"€{en(bal)}" if bal >= 0 else f"-€{en(-bal)}", right=True)
        if d.nl(): header()
        if r["amount"] > 0 and random.random() < 0.4:
            d.text(130, f"To: {r['desc']}, {r['loc'] or 'Online'}", size=7); 
            if d.nl(10): header()
    d.save()
    truth("j_revolut_like", rows, opening, round(closing, 2), "2026-02")


# ---------------------------------------------------------------- K: Amex-like, "Aug 03" no year, fx lines below, credits "-$"
def amex():
    start = date(2026, 1, 6)
    rows = txs(US, 22, start, 30, [(9, "ONLINE PAYMENT - THANK YOU", -1000.00)])
    prev = 1500.00; new = prev + sum(r["amount"] for r in rows)
    d = Doc("k_amex_like", letter)
    d.text(40, "American Express", "Helvetica-Bold", 14); d.nl(16)
    d.text(40, "Closing Date 02/05/26      Account Ending 1-23456"); d.nl(20)
    d.text(40, "Previous Balance $" + en(prev)); d.nl(); d.text(40, "New Balance $" + en(new)); d.nl(24)
    d.text(40, "Detail", "Helvetica-Bold"); d.nl(16)
    for i, r in enumerate(rows):
        d.text(40, r["date"].strftime("%m/%d/%y")); d.text(110, f"{r['desc']}  {r['loc']}")
        d.text(570, (f"-${en(-r['amount'])}" if r["amount"] < 0 else f"${en(r['amount'])}"), right=True); d.nl(11)
        if i % 5 == 2 and r["amount"] > 0:
            d.text(110, f"{en(r['amount'] / 1.09)} Euro  Exchange rate 1.0900", size=7); d.nl(11)
        d.nl(3)
    d.save()
    truth("k_amex_like", rows, prev, round(new, 2), "2026-01")


# ---------------------------------------------------------------- L: no header at all, signed amount + running balance
def no_header():
    start = date(2026, 9, 1)
    rows = txs(SPEND, 25, start, 30, [(0, "Gehalt September", -2600.00), (2, "Miete", 900.00)])
    opening = 300.00; bal = opening
    d = Doc("l_no_header")
    d.text(40, "Sparbank Musterstadt · Umsätze 01.09.2026 – 30.09.2026", "Helvetica-Bold", 11); d.nl(30)
    for r in rows:
        bal -= r["amount"]
        d.text(40, r["date"].strftime("%d.%m.%Y")); d.text(110, r["desc"]); d.text(470, de(-r["amount"], sign=True), right=True); d.text(560, de(bal), right=True); d.nl()
    d.save()
    truth("l_no_header", rows, None, round(bal, 2), "2026-09")


revolut(); amex(); no_header()


# ---------------------------------------------------------------- M: grouped under date headings (app-style)
def grouped():
    start = date(2026, 10, 1)
    rows = txs(SPEND, 30, start, 31, [(14, "Gehalt Oktober", -2500.00)])
    opening = 640.00
    closing = opening - sum(r["amount"] for r in rows)
    wd = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
    mn = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"]
    d = Doc("m_grouped_by_day")
    d.text(40, "Kontoauszug Oktober 2026", "Helvetica-Bold", 15); d.nl(16)
    d.text(40, f"Anfangssaldo  {de(opening)} €"); d.nl(); d.text(40, f"Endsaldo  {de(closing)} €"); d.nl(24)
    last = None
    for r in rows:
        if r["date"] != last:
            d.nl(4)
            d.text(40, f"{wd[r['date'].weekday()]}, {r['date'].day}. {mn[r['date'].month - 1]} {r['date'].year}", "Helvetica-Bold", 10); d.nl(15)
            last = r["date"]
        d.text(55, r["desc"]); d.text(555, f"{de(-r['amount'], sign=True)} €", right=True); d.nl(11)
        d.text(55, "Gutschrift" if r["amount"] < 0 else "Kartenzahlung", size=7); d.nl(14)
    d.save()
    truth("m_grouped_by_day", rows, opening, round(closing, 2), "2026-10")


grouped()


# ---------------------------------------------------------------- N: date printed under the merchant (needs the LLM fallback)
def date_below():
    start = date(2026, 11, 1)
    rows = txs(SPEND, 14, start, 30, [(2, "Gehalt November", -2400.00)])
    opening = 200.00; closing = opening - sum(r["amount"] for r in rows)
    d = Doc("n_date_below")
    d.text(40, "Kontoauszug November 2026", "Helvetica-Bold", 15); d.nl(16)
    d.text(40, f"Alter Kontostand {de(opening)} €"); d.nl(); d.text(40, f"Neuer Kontostand {de(closing)} €"); d.nl(26)
    for r in rows:
        d.text(40, r["desc"], "Helvetica-Bold"); d.text(555, f"{de(-r['amount'], sign=True)} €", right=True); d.nl(11)
        d.text(40, f"{r['date'].strftime('%d.%m.%Y')} · {'Gutschrift' if r['amount'] < 0 else 'Kartenzahlung'}", size=8); d.nl(18)
    d.save()
    truth("n_date_below", rows, opening, round(closing, 2), "2026-11")


date_below()



# ---------------------------------------------------------------- H: scanned copy of A (image-only PDF, needs OCR)
try:
    import shutil
    import pypdfium2 as pdfium

    pages = [p.render(scale=2.2).to_pil().convert("L") for p in pdfium.PdfDocument(str(OUT / "a_giro_de.pdf"))]
    pages[0].save(OUT / "h_scanned_giro.pdf", save_all=True, append_images=pages[1:], resolution=200)
    shutil.copy(OUT / "a_giro_de.json", OUT / "h_scanned_giro.json")
except ImportError:
    print("pypdfium2 not installed: skipped the scanned fixture")
