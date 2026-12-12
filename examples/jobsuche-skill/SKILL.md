---
name: jobsuche
description: Find new job postings, pre-filter them against the CV and criteria, store them in jobsuche.db and hand them to the job agent's UI. Only when asked ("job search", /jobsuche).
---

# Job search

Example of a Claude Code skill that feeds the job agent. Copy it to `.claude/skills/jobsuche/SKILL.md` in the folder
you run Claude Code in and adapt the sources, paths and search terms. `<repo>` is the job-agent checkout.

State between runs (create these files on the first run):
- `jobsuche/stand.md`: date of the last run and anything to remember for the next one.
- `jobsuche/gesehen.txt`: one posting ID per line, everything already shown. Use stable IDs: the job board's
  reference number, or `mail:<posting URL without tracking parameters>`.

1. Read `jobsuche/stand.md`.
2. Collect new postings since the last run, from whatever sources you use, for example:
   - a job board API or a search script of your own,
   - job-alert e-mails (via an e-mail connector, read only: never send, delete or label anything),
   - career pages of companies you care about.
   Skip IDs already in `gesehen.txt`. Merge the same posting found in two sources (same company, similar title).
3. Pre-filter against the CV and `<repo>/kriterien.md`:
   - Never drop a posting by title or location alone without reading the ad.
   - Clearly unsuitable postings (e.g. wrong field, apprenticeships, pure sales) may be dropped, but count them.
4. Read the full ad text of every posting that is not clearly out by its title. If a page cannot be read
   automatically, ask the user to save it as PDF into a folder and read that with `pdftotext -layout`.
5. Store every posting of this run, the dropped ones too (they are useful eval cases), with
   `JOBSUCHE_DB=<path> python3 <repo>/db.py add < stellen.json`: a JSON list of objects with
   `id`, `quelle`, `url`, `firma`, `titel`, `ort`, `frist` (ISO date or null), `text_datei` (path to a file with the
   ad text, or `anzeige_text` directly), `einschaetzung` (`passt` / `quereinstieg` / `grenzfall` / `weg` /
   `ungelesen`), `begruendung` (one sentence), `gelesen` (false = judged by title only).
   The same posting from a second source gets its own row with `duplikat_von` = ID of the original.
6. Let the agent rate the open postings: `cd <repo> && python3 agent.py --offen`.
7. Tell the user only the number of open postings, the number dropped and the UI link (http://127.0.0.1:8000).
   Do not discuss single postings before the user has decided in the UI: otherwise the decisions are no clean
   eval cases.
8. Add the new IDs to `gesehen.txt` and set the date of the last run in `stand.md`. When the user names a new reason
   for a decision, add it to `<repo>/kriterien.md`.
