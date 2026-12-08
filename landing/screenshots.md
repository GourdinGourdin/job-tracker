# Landing page: refresh the screenshots and numbers

Everything runs on copies: the live `tracker.db` and the dashboard on 8501 are never touched.

1. **Dashboard screenshots** (`img/triage-cream.png`, `img/triage-dark.png`, Triage tab only):

   ```bash
   landing/screenshots.sh                 # from ./tracker.db
   landing/screenshots.sh path/to/demo.db # or from the demo database
   ```

   It copies the database, empties AI reasons, ✓/⚠ chips, notes and contacts, hides saved/applied jobs,
   starts the dashboard on port 8507, saves both themes, then stops it and deletes the copy.

2. **Numbers** (companies watched, postings read, % filtered out, strong matches), totals only:

   ```bash
   sqlite3 tracker.db ".backup /tmp/landing-copy.db"
   JOB_TRACKER_DB=/tmp/landing-copy.db uv run python landing/stats.py --write
   ```

3. **Offline CSS**, only if you changed classes in `index.html` (needs internet once):

   ```bash
   uv run python landing/snap.py css
   ```

4. **Pictures of the page itself** (for a PR or a slide), at projector size 1280×720:

   ```bash
   uv run python landing/snap.py page landing/preview/landing-hero.png
   uv run python landing/snap.py page /tmp/full.png --full            # whole page
   uv run python landing/snap.py page /tmp/offline.png --offline      # check it works without Wi-Fi
   ```

Then double-click `landing/index.html` to check.
