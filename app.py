#!/usr/bin/env python3
"""
app.py — local web app for the bank statement categorizer.

Run it with:
    .venv/bin/python app.py

then open http://127.0.0.1:8000, drop in up to 12 statement PDFs and
explore them.

How it fits together:
  - statement_parser.py reads any statement PDF (any bank, layout or
    language it can recognize, scans via on-device OCR) into transactions,
    balances and the statement month.
  - ml_categorizer.py gives every transaction a category and sub-category
    using local ML models (see that file for how).
  - templates/index.html is a single-page app: it uploads each PDF to
    /api/statements, keeps the results in your browser, and draws the
    grid, the overview deck and the trend charts.

Privacy: uploaded PDFs are read from memory and never written to disk,
the models run locally, and the server only listens on 127.0.0.1. The only
file written is data/merchant_memory.json (merchant -> category), which is
how the app remembers your corrections.
"""

import io

from flask import Flask, jsonify, render_template, request

from ml_categorizer import get_categorizer
from statement_parser import extract_statement

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024  # per upload; a statement is < 1 MB


def error(message, status=400):
    return jsonify({"error": message}), status


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/status")
def status():
    return jsonify(get_categorizer().status)


@app.get("/api/taxonomy")
def taxonomy():
    return jsonify(get_categorizer().taxonomy_tree())


@app.post("/api/statements")
def analyze_statement():
    uploaded = request.files.get("statement")
    if uploaded is None or uploaded.filename == "":
        return error("Please choose a PDF file.")
    if not uploaded.filename.lower().endswith(".pdf"):
        return error(f"“{uploaded.filename}” isn't a PDF.")

    try:
        statement = extract_statement(io.BytesIO(uploaded.read()))
    except Exception:  # noqa: BLE001 - pdfplumber raises many different types
        return error(f"Couldn't read “{uploaded.filename}”. It may be damaged or password-protected.")

    if not statement["is_statement"] or not statement["transactions"]:
        reason = statement["reason"] or "No transactions were found."
        return error(f"“{uploaded.filename}”: {reason}", 422)

    try:
        get_categorizer().categorize(statement["transactions"])
    except RuntimeError as exc:
        return error(str(exc), 503)

    statement["filename"] = uploaded.filename
    return jsonify(statement)


@app.post("/api/corrections")
def correct():
    data = request.get_json(silent=True) or {}
    try:
        get_categorizer().correct(
            data["merchant"], data["category"], data["subcategory"], data.get("example", "")
        )
    except (KeyError, ValueError) as exc:
        return error(f"Invalid correction: {exc}")
    return jsonify({"ok": True})


@app.errorhandler(413)
def too_large(_error):
    return error("That file is too large (limit is 20 MB).", 413)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run the statement categorizer web app.")
    # 8000 because macOS uses 5000 for AirPlay.
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    get_categorizer()  # start loading the models right away
    # use_reloader=False so the (large) models are loaded once, not twice.
    app.run(host="127.0.0.1", port=args.port, debug=True, use_reloader=False, threaded=True)
