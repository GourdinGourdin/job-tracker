"""Re-apply the pre-filter rules to every open job already in the database.

The daily run calls it too, so jobs drop out once they are over a month old.
Run it by hand after changing a rule in prefilter.py:
    uv run python refilter.py

Jobs you already saved, applied to, etc. are never filtered out.
"""

import db
from prefilter import filter_reason


def refilter() -> dict:
    changed = {"removed": 0, "restored": 0}
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT key, title, location, description, posted_at, status, filtered_reason FROM jobs WHERE closed = 0"
        ).fetchall()
        for row in rows:
            reason = filter_reason(row["title"], row["location"], row["description"], row["posted_at"])
            if row["status"] != "new":
                reason = None  # your pipeline always wins
            if reason != row["filtered_reason"]:
                conn.execute("UPDATE jobs SET filtered_reason = ? WHERE key = ?", (reason, row["key"]))
                changed["removed" if reason else "restored"] += 1
    return changed


if __name__ == "__main__":
    print(refilter())
