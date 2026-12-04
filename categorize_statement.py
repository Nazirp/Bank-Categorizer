#!/usr/bin/env python3
"""
categorize_statement.py — terminal version of the categorizer.

    .venv/bin/python categorize_statement.py statement.pdf [more.pdf ...]
    .venv/bin/python categorize_statement.py --debug statement.pdf

Prints each statement's transactions grouped by category and
sub-category. Parsing lives in statement_parser.py and the ML
categorizing in ml_categorizer.py, shared with the web app.
"""

import argparse
from collections import defaultdict

from ml_categorizer import get_categorizer
from statement_parser import extract_statement


def print_statement(statement, name):
    txs = statement["transactions"]
    spent = sum(t["amount"] for t in txs if t["amount"] > 0)
    credits = sum(t["amount"] for t in txs if t["amount"] < 0)

    tree = defaultdict(lambda: defaultdict(list))
    for tx in txs:
        tree[tx["category"]][tx["subcategory"]].append(tx)

    print(f"\n{name} — {statement['kind']}, month {statement['month']}, {len(txs)} transactions, "
          f"{statement['currency']}{' (read with OCR)' if statement['method'] == 'ocr' else ''}")
    if statement["closing_balance"] is not None:
        print(f"Closing balance: {statement['closing_balance']:,.2f}")
    if statement["reconciled"] is not None:
        print("Balances add up with the transactions." if statement["reconciled"]
              else "Warning: opening/closing balance don't add up with the transactions found.")
    print("=" * 72)
    for cat, subs in sorted(tree.items(), key=lambda kv: -sum(t["amount"] for s in kv[1].values() for t in s)):
        cat_total = sum(t["amount"] for s in subs.values() for t in s)
        print(f"\n{cat}  ({cat_total:,.2f})")
        for sub, items in subs.items():
            print(f"  {sub}  ({sum(t['amount'] for t in items):,.2f})")
            for tx in items:
                print(f"    {tx['date']}  {tx['description'][:38]:<38} {tx['amount']:>10,.2f}  [{tx['source']}]")
    print("\n" + "=" * 72)
    print(f"Total spending: {spent:,.2f}    Payments / credits: {credits:,.2f}\n")


def main():
    parser = argparse.ArgumentParser(description="Categorize bank/credit-card statement PDFs.")
    parser.add_argument("pdfs", nargs="+", help="Statement PDF(s)")
    parser.add_argument("--debug", action="store_true", help="Print every raw line read from the PDF")
    args = parser.parse_args()

    categorizer = get_categorizer()
    for path in args.pdfs:
        statement = extract_statement(path, debug=args.debug)
        if not statement["is_statement"] or not statement["transactions"]:
            print(f"\n{path}: {statement['reason'] or 'no transactions found'}\n"
                  "Re-run with --debug to see the lines the reader found.\n")
            continue
        categorizer.categorize(statement["transactions"])
        print_statement(statement, path)


if __name__ == "__main__":
    main()
