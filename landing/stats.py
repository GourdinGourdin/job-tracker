"""The four numbers on the landing page, from a database: totals only, nothing about you.

    JOB_TRACKER_DB=/path/to/copy.db uv run python landing/stats.py           # print them
    JOB_TRACKER_DB=/path/to/copy.db uv run python landing/stats.py --write   # and put them in index.html

Run it on a copy (sqlite3 tracker.db ".backup /tmp/copy.db"), not on the live file.
"Strong matches" is counted exactly like the dashboard's "strong (70+)" pill,
so the page and the live demo show the same number.
"""

import re
import sys
import warnings
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
warnings.filterwarnings("ignore")  # Streamlit's "no runtime" notes: this is not the dashboard

import db  # noqa: E402
from ui_common import _load_jobs, header_counts  # noqa: E402


def numbers() -> dict[str, str]:
    companies = sum(c["ats"] != "imported" for c in db.active_companies())
    runs = db.runs_dataframe(limit=20)
    good = runs[(runs["companies_ok"] > 0) & runs["finished_at"].notna()]
    read = int(good.iloc[0]["jobs_seen"]) if len(good) else 0
    df = _load_jobs(True, 0)
    open_jobs = df[df["closed"] == 0]
    cut = round(100 * open_jobs["filtered_reason"].notna().mean()) if len(open_jobs) else 0
    strong = dict((label, n) for n, label in header_counts(df))["strong (70+)"]
    return {"companies": str(companies), "read": str(read), "filtered": str(cut), "strong": str(strong),
            "date": f"{date.today():%-d %B %Y}"}


def write(values: dict[str, str]) -> None:
    page = ROOT / "landing" / "index.html"
    html = page.read_text()
    for name, value in values.items():
        # <span data-stat="read" data-count="30437">30,437</span>
        shown = f"{int(value):,}" if value.isdigit() else value
        html = re.sub(rf'(data-stat="{name}"(?: data-count="[^"]*")?)([^>]*>)[^<]*<',
                      lambda m: (re.sub(r'data-count="[^"]*"', f'data-count="{value}"', m.group(1))
                                 + m.group(2) + shown + "<"), html)
    page.write_text(html)


if __name__ == "__main__":
    values = numbers()
    for name, value in values.items():
        print(f"{name:10} {value}")
    if "--write" in sys.argv:
        write(values)
        print("Written to landing/index.html")
