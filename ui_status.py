"""The last-update status in the dashboard header:
'Updated today 07:31 ✓', or '⚠ 17 companies failed' with the names on hover."""

from datetime import datetime
from html import escape


def when_text(iso_text: str) -> str:
    """'today 07:31', 'yesterday 07:31' or '01 Dec 07:31', in your Mac's time zone."""
    when = datetime.fromisoformat(iso_text).astimezone()  # UTC -> local time
    days = (datetime.now().astimezone().date() - when.date()).days
    day = "today" if days == 0 else "yesterday" if days == 1 else f"{when:%d %b}"
    return f"{day} {when:%H:%M}"


def last_update_html(run: dict | None) -> str:
    """`run` is db.last_finished_run()."""
    if run is None:
        return "Never updated: go to Settings → Update jobs"
    text = f"Updated {when_text(run['finished_at'])}"
    failed = run["failed_companies"]
    if not failed:
        return f'<span class="run-status ok">{text} ✓</span>'
    count = f"{len(failed)} compan{'ies' if len(failed) > 1 else 'y'} failed"
    names = escape("Failed: " + ", ".join(failed), quote=True)
    return (f'{text} · <span class="run-status warn" title="{names}" '
            f'style="color:#A8461B; opacity:1; cursor:help; border-bottom:1px dotted currentColor;">⚠ {count}</span>')
