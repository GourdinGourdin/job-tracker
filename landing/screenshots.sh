#!/bin/bash
# Retake the landing page's dashboard screenshots (landing/img/triage-*.png).
#
#   landing/screenshots.sh                      # uses ./tracker.db
#   landing/screenshots.sh path/to/demo.db      # or any other database
#
# What it does, without touching the real database or the dashboard on 8501:
#   1. copies the database to a temporary folder (SQLite backup: read-only on the source)
#   2. empties everything private in the copy: AI reasons and ✓/⚠ chips (they can
#      echo your CV), notes, contacts, next steps; jobs you saved or applied to are hidden
#   3. starts the dashboard on the copy, on port 8507
#   4. saves the Triage tab in the cream and the dark theme (landing/snap.py drives a
#      headless Chrome / Brave / Edge / Chromium with a throwaway profile, not yours)
#   5. stops that dashboard and deletes the copy
# Needs: uv (the project's own), sqlite3 (built into macOS), one Chromium-based browser.
set -euo pipefail

cd "$(dirname "$0")/.."
SRC="${1:-tracker.db}"
PORT=8507
OUT=landing/img
[ -f "$SRC" ] || { echo "No database at $SRC"; exit 1; }
if lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port $PORT is busy: stop what runs there first."; exit 1
fi

TMP="$(mktemp -d)"
SERVER=""
cleanup() {
  [ -n "$SERVER" ] && kill "$SERVER" 2>/dev/null && wait "$SERVER" 2>/dev/null
  rm -rf "$TMP"
}
trap cleanup EXIT

echo "Copying $SRC..."
sqlite3 "$SRC" ".backup '$TMP/tracker.db'"
sqlite3 "$TMP/tracker.db" <<'SQL'
UPDATE jobs SET fit_reason = NULL, matches = NULL, concerns = NULL,
                notes = NULL, contact = NULL, contact_role = NULL, contact_how = NULL,
                next_step = NULL, next_step_date = NULL, follow_up_date = NULL,
                dismiss_reason = NULL, applied_at = NULL, profile_hash = NULL,
                status_updated_at = NULL, seen_at = NULL;
-- Jobs you saved or applied to are hidden (dismissed), so none of them appear.
UPDATE jobs SET status = 'dismissed' WHERE status <> 'new';
DELETE FROM settings;
DELETE FROM weekly_reviews;
DELETE FROM tasks;
SQL

echo "Starting the dashboard on the copy (port $PORT)..."
JOB_TRACKER_DB="$TMP/tracker.db" uv run streamlit run app.py \
  --server.port $PORT --server.headless true --server.fileWatcherType none \
  --browser.gatherUsageStats false >"$TMP/streamlit.log" 2>&1 &
SERVER=$!
for _ in $(seq 60); do
  curl -sf "http://localhost:$PORT/_stcore/health" >/dev/null 2>&1 && break
  sleep 1
done
curl -sf "http://localhost:$PORT/_stcore/health" >/dev/null || { cat "$TMP/streamlit.log"; exit 1; }

mkdir -p "$OUT"
for theme in Cream Dark; do
  sqlite3 "$TMP/tracker.db" "INSERT OR REPLACE INTO settings (name, value) VALUES ('theme', '\"$theme\"')"
  file="$OUT/triage-$(echo "$theme" | tr '[:upper:]' '[:lower:]').png"
  echo "Saving $file..."
  uv run python landing/snap.py shot "http://localhost:$PORT/" "$file"
  sips -Z 2400 "$file" >/dev/null   # 2400 px wide is plenty, and keeps the file small
done
echo "Done. Open landing/index.html to check them."
