#!/usr/bin/env python3
"""
Check statement_parser against the made-up statements in tests/fixtures.

    .venv/bin/python tests/check_parser.py              # all fixtures
    .venv/bin/python tests/check_parser.py giro uk      # only matching names
    .venv/bin/python tests/check_parser.py -v           # also show missed/extra rows

A fixture passes when every transaction (date + amount, with the right
direction), the opening/closing balance and the statement month match its
answer key. PDFs without an answer key must be rejected as "not a statement".
"""

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import statement_parser  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def check(pdf, verbose):
    key = pdf.with_suffix(".json")
    started = time.time()
    result = statement_parser.extract_statement(str(pdf))
    took = f"{time.time() - started:.1f}s"

    if not key.exists():
        ok = not result["is_statement"]
        print(f"{pdf.stem:22} {'PASS' if ok else 'FAIL'}  rejected as not a statement  ({took})")
        return ok

    truth = json.loads(key.read_text())
    want = [(t["date"], round(t["amount"], 2)) for t in truth["transactions"]]
    left = [(t["date"], round(t["amount"], 2)) for t in result["transactions"]]
    hit, flipped, missed = 0, 0, []
    for w in want:
        if w in left:
            left.remove(w); hit += 1
        elif (w[0], -w[1]) in left:
            left.remove((w[0], -w[1])); flipped += 1
        else:
            missed.append(w)
    balances = (result["opening_balance"], result["closing_balance"])
    balances_ok = balances == (truth["opening"], truth["closing"])
    month_ok = result["month"] == truth["month"]
    ok = hit == len(want) and not left and balances_ok and month_ok

    notes = []
    if flipped:
        notes.append(f"{flipped} wrong direction")
    if missed:
        notes.append(f"{len(missed)} missed")
    if left:
        notes.append(f"{len(left)} extra")
    if not balances_ok:
        notes.append(f"balances {balances}, expected {(truth['opening'], truth['closing'])}")
    if not month_ok:
        notes.append(f"month {result['month']}, expected {truth['month']}")
    print(f"{pdf.stem:22} {'PASS' if ok else 'FAIL'}  {hit}/{len(want)} transactions  "
          f"{result['kind']}, {result['currency']}, {result['method']}  ({took})"
          + (f"  — {'; '.join(notes)}" if notes else ""))
    if verbose:
        for m in missed[:10]:
            print("    missed", m)
        for e in left[:10]:
            print("    extra ", e)
    return ok


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    verbose = "-v" in sys.argv
    pdfs = sorted(FIXTURES.glob("*.pdf"))
    if args:
        pdfs = [p for p in pdfs if any(a in p.stem for a in args)]
    results = [check(p, verbose) for p in pdfs]
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
