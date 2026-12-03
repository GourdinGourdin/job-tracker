# Job tracker: UI redesign spec

Agreed 2026-12-02 through a grilling session. The tracker stays on Streamlit + SQLite.

## Structure
- Four tabs: **Triage** (home), **Pipeline**, **Explore**, **Settings** (Profile + Companies merged).
- Suggestions is hidden until it does something.

## Triage
- Split view at every width: a thin list on the left (logo, score, company, title, chips, about 280px) and the full detail pane on the right.
- Queue: unseen jobs, best score first.
  - A job is "seen" once it has been opened in the detail pane (`jobs.seen_at`).
  - On day 1, open jobs scoring below 55 start as seen.
- Keys:
  - J/K: next / previous job.
  - S: save. A: applied. D: dismiss. 1–7: dismiss with that reason in one key ("Other" needs typing, so no key).
  - O: open the posting. U: restore a dismissed job.
  - (Changed while building: X/star dropped, since stars belong to companies and live in Settings.)
- Save or Dismiss moves to the next unseen job automatically.
- Empty queue: "All caught up · next fetch in X h", an Update jobs button, and the best saved jobs not yet applied to.

## Pipeline
- A board with Saved → Applied → Interview columns. Offer and Rejected are collapsed.
- Each card shows company, title, days in stage, and next step + date (red if overdue).
- A quick → button moves a card to the next stage. Clicking a card opens the shared detail pane (status, next step, date, notes).

## Explore
- Filters on top, then the same split view and detail pane, without auto-advance.
- The Details dialog is removed.

## Look
- Dark theme forced on, indigo accent, the Mac's system font, dense Linear-like layout.
- Logos: `companies.domain`, filled once by Claude and editable in Settings.
  - Image source: Google's favicon service.
  - Fallback: a coloured initial.
- The header shows the unseen count.

## Scoring chips
- For now: chips built from existing fields (role, contract, location, VIE/Graduate).
- Later, after the current rescore finishes: the prompt also asks for 2–3 ✓ match / ⚠ concern chips, then one more full rescore (about 5 h, local).

## Order of work
1. ✅ Theme, tabs, `seen_at` + `domain` columns.
2. ✅ Shared detail pane + split view (Triage and Explore).
3. ✅ Keyboard shortcuts + auto-advance.
4. ✅ Pipeline board.
5. AI chips + rescore, after the current run.
