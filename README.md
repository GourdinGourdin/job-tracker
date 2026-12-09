# Shortlist

For students looking for a first job: every morning Shortlist reads the careers sites of 100+
companies, keeps only the postings that fit you, scores them with an AI that runs on your own Mac,
and tracks your applications. Nothing is hosted online: each person runs their own copy.

![Shortlist's Triage tab: jobs ranked by fit score, the selected job's details on the right](landing/img/triage-cream.png)

## Run it on your Mac

You need a Mac (Apple Silicon recommended), [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com).

```bash
git clone <this repository> shortlist && cd shortlist
uv sync
ollama pull ministral-3:8b          # the scoring model, about 6 GB, downloaded once
uv run python run_daily.py          # first update: reads the companies, then scores
uv run streamlit run app.py         # opens the dashboard in your browser
```

The dashboard is a small web page served by your own Mac, so its address (`localhost:8501`) only
works on the computer running it: to show it to others, share your screen. Add your CV and brief in
the **Settings** tab: they are saved in `data/profile/` on your Mac and never uploaded. The company
list is `data/companies.yaml`.

## How scoring works (private by design)

Every job that passes the rules (places, level, no pure engineering, no 3+ years asked...) gets a
fit score from 0 to 100, written by **Ministral 3 8B** (`ministral-3:8b`, Mistral AI's small open model)
running **on this Mac through [Ollama](https://ollama.com)**. Your CV and brief never leave the
laptop: no cloud AI, no API key, no account.

- The model reads your CV and brief plus the job posting, and answers in a fixed JSON shape: three
  marks out of 10 (role, level, CV fit), what you match (✓) and what you lack (⚠).
  `scoring.py` turns the marks into the 0–100 score.
- Ollama runs as a background server (`ollama serve`), started by the update when needed, never the
  Ollama app window. The model is unloaded from memory 5 minutes after the last job.
- One job takes about 10 seconds on an Apple Silicon Mac. Each morning's update scores for at most 25 minutes.
- First setup: install Ollama, then `ollama pull ministral-3:8b`.
- Another model: set `SCORING_MODEL` (for example `qwen3.5:4b`). Compare two models on the same
  jobs with `uv run python scoring.py --compare ministral-3:8b qwen3.5:4b --limit 20`.

## Everyday use

Open a terminal in this folder (`job-tracker`), then:

1. Jobs are fetched and scored automatically **every morning at 07:30** (LaunchAgent
   `com.jobtracker.daily`, log in `logs/daily.log`). If the Mac slept through it, a second
   LaunchAgent (`com.jobtracker.catchup`) checks every hour and runs the update if the last
   good one is over 20 hours old. Both agent files are in `launchd/`.
   If the Mac is just waking up, the update first waits (up to 20 minutes) for the network.
   Fetching takes about 2 minutes, then scoring runs for up to 25 minutes: the 07:30 update is
   done by about 08:00 (the rest of a big backlog is scored at the next runs, newest postings first).
   When new jobs that passed every rule score 80 or more, a "Shortlist" Mac notification lists the
   best 3 (title · company · score). A job you saved (not applied to yet) gets one reminder when its
   application deadline is 3 days away or less.
   Each run first saves a compressed copy of the database in `backups/` (the 14 newest are kept).
   To restore one: stop the dashboard, then `gunzip -c backups/tracker-YYYY-MM-DD.db.gz > tracker.db`.
   Run it now by hand with `launchctl kickstart gui/$(id -u)/com.jobtracker.daily`, or fetch directly (about 2 minutes, then scoring):

   ```bash
   uv run python run_daily.py
   ```

2. Open the dashboard. It runs all the time in the background (a macOS LaunchAgent,
   `~/Library/LaunchAgents/com.jobtracker.dashboard.plist`): it starts when you log in and
   restarts itself if it stops. Open it in your browser at `localhost:8501` (on this Mac only).

   - After changing the code:  `launchctl kickstart -k gui/$(id -u)/com.jobtracker.dashboard`
   - To turn it off for good:  `launchctl bootout gui/$(id -u)/com.jobtracker.dashboard`, then delete the plist
   - Its log: `logs/dashboard.log`

   Without the background service, start it by hand (first start takes about 30 seconds):

   ```bash
   uv run streamlit run app.py
   ```

   It opens in your browser. You can also click **Run now** in the Settings tab instead of step 1.

### The four tabs

- **Triage**: jobs you haven't opened yet, best fit first. Click one, then Save or Dismiss (with an optional reason, which teaches the AI scoring) and the next one opens. Later puts a job off for 7 days: it leaves Triage and comes back by itself. Between equal scores, jobs that fit your start date come first, then Paris region or London, then the newest.
  **Add a job** (next to Refresh) takes a job link you found elsewhere. Public pages are read for you; for LinkedIn and JobTeaser, which need a login, paste the description. The job is scored straight away and opens in Triage.
- **Pipeline**: your saved and applied jobs as a board (Saved → Applied → Interview). → moves a card on.
  On top, **To apply**: saved jobs you haven't applied to, nearest deadline first, with an Applied button.
  When you save a job, the AI on this Mac drafts its application kit (CV points, why me, interview
  topics) in the background, one job at a time, and adds it to the job's notes (log: `logs/kits.log`).
- **Explore**: every job, with filters.
- **Settings**: your CV and brief, scoring, the company list (with each company's website for its logo) and its health: open, kept and strong jobs, the last fetch that worked, failed runs in a row, and a 💤 flag for companies with no relevant job in 30 days.
- **Companies to check** (top right): careers sites with no feed, not looked at for 14 days. Open one, then click Checked.

### Demo mode

For showing Shortlist on a projector or a shared screen: switch on **Demo mode** in Settings (next to
the theme). It hides your notes, contacts, follow-ups, next steps, application details
and kits, your CV and brief, and your dismiss reasons. Jobs, scores and the AI's reasons stay. A "Demo mode"
pill shows in the header. It is remembered until you switch it off.

## Landing page

`landing/index.html` is the one-page pitch for **Shortlist** (Tailwind from its online script, no build step).
Double-click it to open; its buttons open the Shortlist dashboard running on the same Mac. It follows the Mac's
light/dark setting and works without Wi-Fi (it falls back to `landing/tailwind-offline.css`; logos then show initials).
To refresh its dashboard screenshots and numbers, see [landing/screenshots.md](landing/screenshots.md).

## Files

| File | What it does |
|---|---|
| `app.py` | The dashboard: header, tabs, Triage and Settings |
| `intake.py` | Add a job from a link or pasted text: read the page, find the company, save, score |
| `ui_add.py` | Triage's "Add a job" button |
| `ui_split.py` | The job list + detail pane used by Triage, Explore and Pipeline |
| `ui_jobs.py` | Explore: filters |
| `ui_pipeline.py` | Pipeline board |
| `ui_companies.py` | Companies to check (header) and the company health table (Settings) |
| `ui_common.py` | Shared helpers and styles |
| `scoring.py` | AI fit score with a local model (Ollama) |
| `refilter.py` | Re-applies the title/location rules after you change `prefilter.py` |
| `run_daily.py` | Fetches every company's jobs and saves them |
| `fetchers/` | One file per job system (Greenhouse, Lever, Ashby, Workable, Workday, Jibe, Teamtailor, Amazon, Microsoft, and the HTML sites Phenom, Radancy, Avature, Deel, Revolut) |
| `prefilter.py` | Cheap rules: senior titles, work-study, outside Europe (unless VIE/graduate), posted over a month ago, requires a language other than French/English |
| `db.py` | Every database query (SQLite file `tracker.db`) |
| `models.py` | The shape of a Job and a Company |
| `data/companies.yaml` | Seed list of companies. Add new ones here or in the dashboard |
| `data/profile/` | Your CV and brief (private, not shared anywhere) |

## Status

- [x] Milestone 1–2: database, 4 job systems, 83 companies (55 automatic + 28 manual), dashboard
- [x] Milestone 3: AI fit score with Ministral 3 8B running locally through Ollama (`scoring.py`). Test with `uv run python scoring.py --limit 20`
- [ ] Milestone 4: big tech (Amazon, Microsoft, Google…) and Workday corporates
- [ ] Milestone 5–8: learning from dismissals, daily schedule, company discovery, full guide

## Tests

```bash
uv run pytest
```

They run the whole daily update against a temporary database with fake job feeds and a fake model (no network, no Ollama). Every rule bug fixed so far has a test.
