"""Official ERCOT 4CP intervals, from ERCOT's "Four Coincident Peak Calculations".

Source: EMIL NP9-83-M, MIS report type 13037, one spreadsheet a year (posted in
late November). Each month's column header names the 4CP date and time; the
"Total" row is ERCOT's 4CP load in MW. ERCOT's note in the file: DC Tie exports,
Block Load Transfer exports and Wholesale Storage Loads are excluded.

The file does not say whether the time is the start or the end of the 15-minute
interval, so the CSV stores it exactly as published (``interval_time_published``)
and marks the convention as unconfirmed rather than guessing.
"""

from __future__ import annotations

import io
import re
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests

from sense.config import CT, REPO_ROOT

REPORT_TYPE_ID = 13037
LIST_URL = f"https://www.ercot.com/misapp/servlets/IceDocListJsonWS?reportTypeId={REPORT_TYPE_ID}"
DOWNLOAD_URL = "https://www.ercot.com/misdownload/servlets/mirDownload?doclookupId={doc_id}"
CSV_PATH = REPO_ROOT / "sense" / "reference" / "ercot_4cp_intervals.csv"
CSV_COLUMNS = [
    "year",
    "month",
    "interval_time_published",
    "interval_convention",
    "demand_mw",
    "source_doc_id",
    "source_published_at",
]
_HEADER = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{2})")
_MONTHS = {"june": 6, "july": 7, "august": 8, "september": 9}
_UA = {"User-Agent": "4CP-Peak-Alert-Agent (class project)"}


def parse_4cp_workbook(content: bytes | Path) -> list[dict]:
    """One dict per month: year, month, interval_time_published, demand_mw."""
    import openpyxl

    source = io.BytesIO(content) if isinstance(content, bytes) else content
    ws = openpyxl.load_workbook(source, read_only=True, data_only=True).worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    header_i = next(i for i, r in enumerate(rows) if r and r[0] == "TDSP Code")
    total = next(r for r in rows[header_i:] if r and len(r) > 1 and r[1] == "Total")

    out = []
    for col, label in enumerate(rows[header_i]):
        if not isinstance(label, str):
            continue
        month = _MONTHS.get(label.split()[0].strip().lower()) if label.split() else None
        match = _HEADER.search(label)
        if month is None or match is None:
            continue
        m, d, y, hh, mm = (int(g) for g in match.groups())
        if m != month:
            raise ValueError(f"header {label!r}: month name and date disagree")
        published = datetime(y, m, d, hh, mm, tzinfo=CT)
        out.append(
            {
                "year": y,
                "month": m,
                "interval_time_published": published.isoformat(),
                "interval_convention": "unconfirmed (start or end of interval)",
                "demand_mw": round(float(total[col]), 3),
            }
        )
    if len(out) != 4:
        raise ValueError(f"expected 4 monthly columns, found {len(out)}")
    return out


def list_reports(session: requests.Session) -> list[dict]:
    resp = session.get(LIST_URL, headers=_UA, timeout=(10, 30))
    resp.raise_for_status()
    docs = resp.json()["ListDocsByRptTypeRes"]["DocumentList"]
    docs = docs if isinstance(docs, list) else [docs]
    return [
        {"doc_id": d["Document"]["DocID"], "published_at": d["Document"]["PublishDate"]}
        for d in docs
    ]


def fetch_official_4cp(years: list[int], session: requests.Session | None = None) -> pd.DataFrame:
    """Download ERCOT's 4CP spreadsheets and return the requested years.

    Raises if a year is not published yet; it never fills in a value.
    """
    session = session or requests.Session()
    rows = []
    for doc in list_reports(session):
        resp = session.get(DOWNLOAD_URL.format(doc_id=doc["doc_id"]), headers=_UA, timeout=(10, 60))
        resp.raise_for_status()
        for row in parse_4cp_workbook(resp.content):
            if row["year"] in years:
                rows.append({**row, "source_doc_id": doc["doc_id"], "source_published_at": doc["published_at"]})
    df = pd.DataFrame(rows, columns=CSV_COLUMNS).sort_values(["year", "month"])
    missing = sorted(set(years) - set(df["year"]))
    if missing:
        raise LookupError(f"ERCOT has not published 4CP results for {missing} yet")
    return df.reset_index(drop=True)


def write_csv(df: pd.DataFrame, path: Path = CSV_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    df[CSV_COLUMNS].to_csv(path, index=False)
    return path


def load_4cp(path: Path = CSV_PATH) -> pd.DataFrame:
    df = pd.read_csv(path, dtype={"source_doc_id": str})
    df["interval_time_published"] = pd.to_datetime(
        df["interval_time_published"], utc=True
    ).dt.tz_convert(CT)
    return df
