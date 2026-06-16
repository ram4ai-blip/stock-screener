"""
STAGE 1: VALUE SCREEN — with Google Sheets integration
=======================================================
- Reads tickers from "Watchlist" tab in your Google Sheet
- Runs 7-check value screen on each ticker
- Writes formatted dashboard to "Dashboard" tab

Run: python stage1_screener.py
"""

import os
import gspread
import yfinance as yf
import pandas as pd
from datetime import datetime
from google.oauth2.service_account import Credentials

# SSL bypass (needed on some Windows machines)
import curl_cffi
_original_init = curl_cffi.Session.__init__


def _patched_init(self, *args, **kwargs):
    kwargs['verify'] = False
    _original_init(self, *args, **kwargs)


curl_cffi.Session.__init__ = _patched_init


# ============================================================
# CONFIGURATION — EDIT THESE 2 VALUES
# ============================================================

SHEET_ID = "1HH7piw9C20r2f0ewbHx3RWgoTstkleIrTinuhY-W8VY"
CREDENTIALS_FILE = "credentials.json"


# ============================================================
# MANUAL DATA
# Format: "TICKER.NS": {"median_pe_5yr": X, "industry_pe": Y}
# Look these up on screener.in for each stock you track.
# ============================================================

MANUAL_DATA = {
    "ATHERENERG.NS": {"median_pe_5yr": 25.0, "industry_pe": 22.0},
    "TCS.NS":        {"median_pe_5yr": 28.0, "industry_pe": 26.0},
    "INFY.NS":       {"median_pe_5yr": 24.0, "industry_pe": 26.0},
    "RELIANCE.NS":   {"median_pe_5yr": 22.0, "industry_pe": 20.0},
    "HDFCBANK.NS":   {"median_pe_5yr": 20.0, "industry_pe": 18.0},
}

SECTOR_DE_THRESHOLD = {
    "Banks": 10.0,
    "Financial Services": 5.0,
    "default": 1.5,
}


# ============================================================
# GOOGLE SHEETS — CONNECT
# ============================================================

def connect_to_sheet():
    """Authenticate and return the Google Spreadsheet object."""
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_file(
        CREDENTIALS_FILE, scopes=scopes)
    client = gspread.authorize(creds)
    return client.open_by_key(SHEET_ID)


def read_tickers_from_sheet(spreadsheet):
    """
    Read ticker list from the Watchlist tab (column A, starting row 2).
    Skips header row and empty cells.
    Automatically appends .NS suffix for NSE stocks.
    """
    worksheet = spreadsheet.worksheet("Watchlist")
    values = worksheet.col_values(1)          # All values in column A
    tickers = []
    for val in values[1:]:                    # Skip row 1 (header)
        val = val.strip()
        if val:
            ticker = val.upper()
            if not ticker.endswith(".NS"):
                ticker = ticker + ".NS"
            tickers.append(ticker)
    return tickers


# ============================================================
# HELPER FUNCTIONS
# ============================================================

def safe_get(d, key, default=None):
    val = d.get(key, default)
    return val if val is not None else default


def calculate_peg(pe, eps_current, eps_previous):
    if pe is None or eps_current is None or eps_previous is None:
        return None
    if eps_previous == 0:
        return None
    growth_rate = (eps_current - eps_previous) / abs(eps_previous) * 100
    if growth_rate <= 0:
        return None
    return round(pe / growth_rate, 2)


def calculate_52w_position(current_price, low_52w, high_52w):
    if None in (current_price, low_52w, high_52w):
        return None
    if high_52w == low_52w:
        return None
    return round((current_price - low_52w) / (high_52w - low_52w) * 100, 1)


def get_de_threshold(sector):
    return SECTOR_DE_THRESHOLD.get(sector, SECTOR_DE_THRESHOLD["default"])


def label_check(value):
    if value is True:
        return "✓"
    if value is False:
        return "✗"
    return "-"


def label_pe_comparison(current_pe, benchmark_pe):
    if current_pe is None or benchmark_pe is None:
        return "N/A"
    return "Cheaper ✓" if current_pe < benchmark_pe else "Expensive ✗"


def label_52w(position_52w):
    if position_52w is None:
        return "N/A"
    if position_52w < 20:
        return f"{position_52w}%  Low"
    if position_52w <= 60:
        return f"{position_52w}%  Sweet spot"
    return f"{position_52w}%  High"


def generate_insight(result, checks):
    """
    Rule-based one-line plain English insight.
    Covers the most common combinations seen in practice.
    """
    verdict = result.get("Verdict", "")
    rev_ok = checks.get("revenue_growth")
    prof_ok = checks.get("profit_growth")
    pe_cheap = checks.get("pe_vs_median")
    peg_ok = checks.get("peg_ratio")
    pos_ok = checks.get("52w_position")
    peg_val = result.get("PEG Ratio")
    pos_val = result.get("52W Position %")

    # No data
    if "INSUFFICIENT" in verdict:
        return "Too little data to score — add Median PE / Industry PE in MANUAL_DATA"

    # Error
    if "ERROR" in verdict:
        return "Data fetch failed — check ticker spelling or internet connection"

    # PASS cases
    if "PASS" in verdict:
        if prof_ok and rev_ok and pe_cheap and peg_ok:
            return "Growing revenue & profit, cheap vs history and sector — strong value candidate"
        if prof_ok and rev_ok and pe_cheap:
            return "Fundamentals look healthy and PE is cheap vs history — worth watching"
        if prof_ok and not pos_ok and pos_val and pos_val < 20:
            return "Near 52-week low and fundamentals solid — check if beaten down unfairly"
        return "Passes most checks — review remaining gaps before entering"

    # BORDERLINE cases
    if "BORDERLINE" in verdict:
        if prof_ok is False and rev_ok is True:
            return "Revenue growing but profits falling — verify if one-off cost or worsening trend"
        if prof_ok is True and pe_cheap is False:
            return "Growing profits but priced above historical average — wait for a pullback"
        if peg_val and peg_val > 2.0:
            return "PEG above 2 — stock expensive relative to its growth rate"
        if pos_val and pos_val > 80:
            return "Near 52-week high — limited upside, higher entry risk"
        return "Mixed signals — do a quick manual check before considering entry"

    # FAIL cases
    if "FAIL" in verdict:
        if prof_ok is False and rev_ok is False:
            return "Both revenue and profits declining — avoid until business stabilises"
        if pe_cheap is False and peg_val and peg_val > 2:
            return "Expensive on both PE and PEG — not a value opportunity at this price"
        return "Does not meet value criteria — monitor but do not enter yet"

    return "Review manually"


# ============================================================
# CORE ANALYSIS
# ============================================================

def analyze_stock(ticker_symbol):
    print(f"  Fetching {ticker_symbol}...")
    ticker = yf.Ticker(ticker_symbol)
    info = ticker.info

    current_price = safe_get(info, "currentPrice") or safe_get(
        info, "regularMarketPrice")
    current_pe = safe_get(info, "trailingPE")
    high_52w = safe_get(info, "fiftyTwoWeekHigh")
    low_52w = safe_get(info, "fiftyTwoWeekLow")
    debt_to_equity = safe_get(info, "debtToEquity")
    sector = safe_get(info, "sector", "Unknown")
    revenue_growth = safe_get(info, "revenueGrowth")
    earnings_growth = safe_get(info, "earningsGrowth")
    eps_current = safe_get(info, "trailingEps")

    eps_previous = None
    if eps_current is not None and earnings_growth is not None and earnings_growth != -1:
        eps_previous = eps_current / (1 + earnings_growth)

    manual = MANUAL_DATA.get(ticker_symbol, {})
    median_pe = manual.get("median_pe_5yr")
    industry_pe = manual.get("industry_pe")

    peg_ratio = calculate_peg(current_pe, eps_current, eps_previous)
    position_52w = calculate_52w_position(current_price, low_52w, high_52w)
    de_threshold = get_de_threshold(sector)
    de_ratio = debt_to_equity / 100 if debt_to_equity is not None else None

    checks = {}
    notes = {}

    if current_pe is not None and median_pe is not None:
        checks["pe_vs_median"] = current_pe < median_pe
    else:
        checks["pe_vs_median"] = None
        notes["pe_vs_median"] = "Missing median PE"

    if current_pe is not None and industry_pe is not None:
        checks["pe_vs_industry"] = current_pe < industry_pe
    else:
        checks["pe_vs_industry"] = None
        notes["pe_vs_industry"] = "Missing industry PE"

    if peg_ratio is not None:
        checks["peg_ratio"] = peg_ratio < 1.5
    else:
        checks["peg_ratio"] = None
        notes["peg_ratio"] = "Cannot calculate PEG"

    if position_52w is not None:
        checks["52w_position"] = 20 <= position_52w <= 60
    else:
        checks["52w_position"] = None
        notes["52w_position"] = "Missing price data"

    if revenue_growth is not None:
        checks["revenue_growth"] = revenue_growth > 0
    else:
        checks["revenue_growth"] = None
        notes["revenue_growth"] = "Missing revenue data"

    if earnings_growth is not None:
        checks["profit_growth"] = earnings_growth > 0
    else:
        checks["profit_growth"] = None
        notes["profit_growth"] = "Missing earnings data"

    if de_ratio is not None:
        checks["debt_to_equity"] = de_ratio < de_threshold
    else:
        checks["debt_to_equity"] = None
        notes["debt_to_equity"] = "Missing D/E data"

    valid_checks = {k: v for k, v in checks.items() if v is not None}
    score = sum(1 for v in valid_checks.values() if v is True)
    max_possible = len(valid_checks)

    if max_possible < 4:
        verdict = "INSUFFICIENT DATA"
    elif score >= 5:
        verdict = "PASS" if max_possible == 7 else "PASS (partial data)"
    elif score >= 3:
        verdict = "BORDERLINE"
    else:
        verdict = "FAIL"

    result = {
        "Ticker":           ticker_symbol,
        "Sector":           sector,
        "Current Price":    current_price,
        "PE":               current_pe,
        "Median PE (5yr)":  median_pe,
        "Industry PE":      industry_pe,
        "PEG Ratio":        peg_ratio,
        "52W Low":          low_52w,
        "52W High":         high_52w,
        "52W Position %":   position_52w,
        "Revenue Growth %": round(revenue_growth * 100, 1) if revenue_growth is not None else None,
        "Earnings Growth %": round(earnings_growth * 100, 1) if earnings_growth is not None else None,
        "D/E Ratio":        round(de_ratio, 2) if de_ratio is not None else None,
        "Check1_PE_vs_Median":   checks["pe_vs_median"],
        "Check2_PE_vs_Industry": checks["pe_vs_industry"],
        "Check3_PEG":            checks["peg_ratio"],
        "Check4_52W_Position":   checks["52w_position"],
        "Check5_Revenue_Growth": checks["revenue_growth"],
        "Check6_Profit_Growth":  checks["profit_growth"],
        "Check7_DE_Ratio":       checks["debt_to_equity"],
        "Score":            f"{score}/{max_possible}" if max_possible > 0 else "0/0",
        "Score_Numeric":    score,
        "Max_Possible":     max_possible,
        "Verdict":          verdict,
        "Insight":          generate_insight({"Verdict": verdict, "PEG Ratio": peg_ratio, "52W Position %": position_52w}, checks),
        "Notes":            "; ".join(notes.values()) if notes else "",
    }
    return result


# ============================================================
# GOOGLE SHEETS — WRITE DASHBOARD
# ============================================================

def write_dashboard(spreadsheet, results):
    """
    Clears the Dashboard tab and writes a clean, formatted table.
    Row colors: green = PASS, yellow = BORDERLINE, red = FAIL, gray = insufficient.
    """
    ws = spreadsheet.worksheet("Dashboard")
    ws.clear()

    now = datetime.now().strftime("%d %b %Y, %H:%M")

    # ---- Count summary ----
    total = len(results)
    passed = sum(1 for r in results if "PASS" in r.get("Verdict", ""))
    borderline = sum(
        1 for r in results if "BORDERLINE" in r.get("Verdict", ""))
    failed = sum(1 for r in results if r.get("Verdict", "")
                 in ("FAIL", "INSUFFICIENT DATA", "ERROR"))

    # ---- Build all rows to write ----
    all_rows = []

    # Row 1: Title + timestamp
    all_rows.append([f"Stock Screener — Stage 1: Value Screen", "",
                    "", "", "", "", "", "", "", "", "", f"Last updated: {now}"])

    # Row 2: blank
    all_rows.append([""] * 12)

    # Row 3: KPI summary
    all_rows.append([
        f"Total tracked: {total}", "",
        f"Pass: {passed}", "",
        f"Borderline: {borderline}", "",
        f"Fail / No data: {failed}", "",
        "", "", "", ""
    ])

    # Row 4: blank
    all_rows.append([""] * 12)

    # Row 5: Column headers
    headers = [
        "Ticker", "Sector", "Price (₹)",
        "PE vs Median", "PE vs Industry", "PEG",
        "52W Position", "Revenue", "Profit", "Debt",
        "Score", "Verdict", "Insight"
    ]
    all_rows.append(headers)

    # Rows 6+: One row per stock
    data_start_row = 6   # 1-indexed row where stock data begins
    stock_rows = []

    for r in results:
        row = [
            r.get("Ticker", "").replace(".NS", ""),
            r.get("Sector", "Unknown"),
            r.get("Current Price", "N/A"),
            label_pe_comparison(r.get("PE"), r.get("Median PE (5yr)")),
            label_pe_comparison(r.get("PE"), r.get("Industry PE")),
            r.get("PEG Ratio", "N/A") if r.get("PEG Ratio") is not None else "N/A",
            label_52w(r.get("52W Position %")),
            label_check(r.get("Check5_Revenue_Growth")),
            label_check(r.get("Check6_Profit_Growth")),
            label_check(r.get("Check7_DE_Ratio")),
            r.get("Score", "N/A"),
            r.get("Verdict", "ERROR"),
            r.get("Insight", ""),
        ]
        stock_rows.append(row)

    all_rows.extend(stock_rows)

    # ---- Write everything in one API call ----
    ws.update(f"A1", all_rows)

    # ---- Formatting ----
    requests = []

    SHEET_ID_NUM = ws._properties["sheetId"]

    # Helper: build a color dict for gspread
    def rgb(r, g, b):
        return {"red": r/255, "green": g/255, "blue": b/255}

    # Colors
    COLOR_HEADER_BG = rgb(30,  30,  30)
    COLOR_HEADER_TEXT = rgb(255, 255, 255)
    COLOR_COL_HEADER = rgb(55,  55,  55)
    COLOR_PASS = rgb(214, 234, 190)
    COLOR_BORDERLINE = rgb(255, 240, 195)
    COLOR_FAIL = rgb(252, 210, 210)
    COLOR_NODATA = rgb(235, 235, 235)
    COLOR_WHITE = rgb(255, 255, 255)

    def cell_range(start_row, start_col, end_row, end_col):
        """0-indexed row/col to GridRange dict."""
        return {
            "sheetId": SHEET_ID_NUM,
            "startRowIndex": start_row,
            "endRowIndex": end_row,
            "startColumnIndex": start_col,
            "endColumnIndex": end_col,
        }

    def bg_color_request(start_row, end_row, color):
        return {
            "repeatCell": {
                "range": cell_range(start_row, 0, end_row, 13),
                "cell": {"userEnteredFormat": {"backgroundColor": color}},
                "fields": "userEnteredFormat.backgroundColor",
            }
        }

    def text_format_request(start_row, end_row, bold=False, font_size=10, color=None):
        fmt = {"bold": bold, "fontSize": font_size}
        if color:
            fmt["foregroundColor"] = color
        return {
            "repeatCell": {
                "range": cell_range(start_row, 0, end_row, 13),
                "cell": {"userEnteredFormat": {"textFormat": fmt}},
                "fields": "userEnteredFormat.textFormat",
            }
        }

    # Title row (row 0, 0-indexed)
    requests.append(bg_color_request(0, 1, COLOR_HEADER_BG))
    requests.append(text_format_request(0, 1, bold=True,
                    font_size=12, color=COLOR_HEADER_TEXT))

    # KPI row (row 2)
    requests.append(bg_color_request(2, 3, rgb(245, 245, 245)))
    requests.append(text_format_request(2, 3, bold=True, font_size=10))

    # Column headers (row 4, 0-indexed)
    requests.append(bg_color_request(4, 5, COLOR_COL_HEADER))
    requests.append(text_format_request(4, 5, bold=True,
                    font_size=10, color=COLOR_HEADER_TEXT))

    # Stock rows — color by verdict
    for i, r in enumerate(results):
        row_0idx = data_start_row - 1 + i   # 0-indexed
        verdict = r.get("Verdict", "")

        if "PASS" in verdict:
            color = COLOR_PASS
        elif "BORDERLINE" in verdict:
            color = COLOR_BORDERLINE
        elif "FAIL" in verdict:
            color = COLOR_FAIL
        else:
            color = COLOR_NODATA

        requests.append(bg_color_request(row_0idx, row_0idx + 1, color))

    # Freeze top 5 rows and first column
    requests.append({
        "updateSheetProperties": {
            "properties": {
                "sheetId": SHEET_ID_NUM,
                "gridProperties": {"frozenRowCount": 5, "frozenColumnCount": 1},
            },
            "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount",
        }
    })

    # Auto-resize all columns
    requests.append({
        "autoResizeDimensions": {
            "dimensions": {
                "sheetId": SHEET_ID_NUM,
                "dimension": "COLUMNS",
                "startIndex": 0,
                "endIndex": 13,
            }
        }
    })

    # Bold the Ticker column for all stock rows
    if stock_rows:
        requests.append({
            "repeatCell": {
                "range": cell_range(data_start_row - 1, 0, data_start_row - 1 + len(stock_rows), 1),
                "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                "fields": "userEnteredFormat.textFormat.bold",
            }
        })

    # Execute all formatting in one batch
    spreadsheet.batch_update({"requests": requests})

    print(f"  Dashboard written — {len(results)} stocks, {passed} passed.")


# ============================================================
# MAIN
# ============================================================

def main():
    print("=" * 60)
    print("STAGE 1: VALUE SCREEN")
    print(f"Run time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    # --- Connect to Google Sheets ---
    print("\nConnecting to Google Sheets...")
    try:
        spreadsheet = connect_to_sheet()
        print("  Connected successfully.")
    except Exception as e:
        print(f"  ERROR connecting to Google Sheets: {e}")
        print("  Check: SHEET_ID is correct, credentials.json exists, sheet is shared with service account.")
        return

    # --- Read tickers from Watchlist tab ---
    print("\nReading tickers from Watchlist tab...")
    try:
        tickers = read_tickers_from_sheet(spreadsheet)
        print(f"  Found {len(tickers)} tickers: {', '.join(tickers)}")
    except Exception as e:
        print(f"  ERROR reading Watchlist tab: {e}")
        return

    if not tickers:
        print(
            "  No tickers found. Add tickers to column A of the Watchlist tab and re-run.")
        return

    # --- Analyse each stock ---
    print("\nFetching & analysing stocks...")
    results = []
    for ticker_symbol in tickers:
        try:
            result = analyze_stock(ticker_symbol)
            results.append(result)
        except Exception as e:
            print(f"  ERROR on {ticker_symbol}: {e}")
            results.append({
                "Ticker":  ticker_symbol,
                "Verdict": "ERROR",
                "Insight": "Data fetch failed — check ticker or internet",
                "Notes":   str(e),
            })

    # --- Write to Google Sheets Dashboard ---
    print("\nWriting Dashboard to Google Sheets...")
    try:
        write_dashboard(spreadsheet, results)
    except Exception as e:
        print(f"  ERROR writing to Dashboard: {e}")
        return

    # --- Console summary ---
    print("\n" + "=" * 60)
    print("DONE")
    print("=" * 60)
    passed = [r["Ticker"].replace(".NS", "")
              for r in results if "PASS" in r.get("Verdict", "")]
    borderline = [r["Ticker"].replace(
        ".NS", "") for r in results if "BORDERLINE" in r.get("Verdict", "")]
    failed = [r["Ticker"].replace(".NS", "") for r in results if r.get(
        "Verdict", "") in ("FAIL", "INSUFFICIENT DATA", "ERROR")]

    if passed:
        print(
            f"\nPASS ({len(passed)})  →  proceed to Stage 2 (technical timing):")
        for t in passed:
            print(f"    {t}")
    if borderline:
        print(f"\nBORDERLINE ({len(borderline)})  →  manual review needed:")
        for t in borderline:
            print(f"    {t}")
    if failed:
        print(f"\nFAIL / NO DATA ({len(failed)})  →  skip or add manual data:")
        for t in failed:
            print(f"    {t}")

    print("\nOpen your Google Sheet to see the full Dashboard.")


if __name__ == "__main__":
    main()
