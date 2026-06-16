# Stock Screener — Stage 1: Value Screen

Automated stock screening tool that fetches fundamental data
and scores NSE-listed stocks against a 7-point value checklist.
Results are written directly to a Google Sheet dashboard.

## What it does
- Reads tickers from a Google Sheet (Watchlist tab)
- Fetches live data via yfinance
- Runs 7 checks: PE vs median, PE vs industry, PEG ratio,
  52W position, revenue growth, profit growth, debt/equity
- Writes color-coded results to a Dashboard tab with
  plain-English insight per stock

## Setup

1. Clone the repo
2. Create a virtual environment and install dependencies:
   pip install -r requirements.txt
3. Add your Google service account credentials file
   as credentials.json (not committed — see .gitignore)
4. Add your Google Sheet ID to stage1_screener.py
5. Run: python stage1_screener.py

## Project structure
stage1_screener.py   — main script
requirements.txt     — dependencies
.gitignore           — excludes credentials and generated files