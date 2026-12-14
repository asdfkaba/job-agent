# Job-Agent

An LLM agent that rates job postings against your CV and your criteria, a web UI where you decide on each posting
yourself, and a cover-letter workflow for the ones you apply to. Your decisions double as an eval set, so you can
measure how well the agent rates.

The agent exists twice, for comparison: `agent.py` is a hand-written tool-use loop over plain HTTP (no SDK, no
framework) against any OpenAI-compatible `/chat/completions` endpoint; `langchain-variante/agent_lc.py` is the same
agent built with LangChain. The cover-letter workflow uses LangGraph.

## How it works

1. **Postings** land in a SQLite database (`jobsuche.db`, see [Data](#data)).
2. **The agent rates** every open posting (`passt`, `quereinstieg`, `grenzfall`, `weg`) with tools for CV, criteria,
   ad text, similar past decisions and running applications.
3. **You decide** in the web UI: apply, keep for later, or reject with a reason. The agent's rating stays hidden
   until you have decided, so your decision is an unbiased eval case.
4. **Cover letter**: for "apply", the UI asks you a few questions, drafts the letter, lets you edit and approve it and
   builds the PDF from your LaTeX template. Optionally it writes the cover e-mail too.
5. **Eval**: `eval.py` compares a rater's ratings with your decisions (precision/recall).

## Files

| File | Purpose |
|---|---|
| `agent.py` | the agent, own tool-use loop |
| `langchain-variante/agent_lc.py` | the same agent with LangChain |
| `gedaechtnis.py` | memory: embeddings of past postings, finds similar decided ones |
| `eval.py` | precision/recall of a rater against your decisions |
| `server.py` | web UI backend (FastAPI); serves the built UI |
| `frontend/` | web UI (Vue 3, TypeScript, vue-router, Vite) |
| `langchain-variante/anschreiben.py` | cover-letter workflow (LangGraph, pauses for your answers and approval) |
| `taskz.py` | optional: one [Taskz](https://github.com/asdfkaba/Taskz) task per application |
| `vv.py` | optional: imports placement offers of the German employment agency (BA) from PDFs |
| `db.py` | creates `jobsuche.db` and imports postings (JSON) |
| `examples/jobsuche-skill/` | example Claude Code skill that searches postings and feeds them in |
| `systemd/` | user units for the web UI and the placement-offer import |

## Requirements

- [uv](https://docs.astral.sh/uv/), Python 3.14
- Node.js 20+ and npm, to build the UI
- `pdftotext` (poppler) to read the CV, `lualatex` and `qpdf` to build the application PDF
- An OpenAI-compatible LLM endpoint, e.g. [OpenRouter](https://openrouter.ai)

## Setup

```sh
cp .env.example .env
cp kriterien.example.md kriterien.md                    # what you want and don't want in a job
cp anschreiben-regeln.example.md anschreiben-regeln.md  # personal rules and facts for cover letters
(cd frontend && npm ci && npm run build)                # build the UI into frontend/dist
```

`kriterien.md`, `anschreiben-regeln.md` and `.env` are gitignored: everything personal goes there.

Settings in `.env`:

| Variable | Required | Meaning |
|---|---|---|
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | yes | chat endpoint and model |
| `EMBED_MODELL`, `EMBED_BASE_URL`, `EMBED_API_KEY` | no | embeddings; default: the LLM endpoint with `baai/bge-m3`. Local Ollama: `EMBED_BASE_URL=http://127.0.0.1:11434/v1`, `EMBED_MODELL=bge-m3` |
| `TASKZ_URL` | no | Taskz server; without it all Taskz steps are skipped |
| `ANSCHREIBEN_MODEL` | no | default model for cover letters (otherwise `LLM_MODEL`); it must handle tool calls reliably: cheap models sometimes answer in plain text, which the UI reports as a failed step to retry |
| `ANSCHREIBEN_DB` | no | default `anschreiben.db` in the repo |
| `JOBSUCHE_DB` | no | default `~/Bewerbungen/jobsuche/jobsuche.db` |
| `BEWERBUNGEN_DIR` | no | default `~/Bewerbungen`, must contain `template/` (see below) |
| `LEBENSLAUF_PDF` | no | default `~/Bewerbungen/template/ll/Lebenslauf.pdf` |

The cover-letter step copies `BEWERBUNGEN_DIR/template/` into a new folder per application and expects there:
`anschreiben/main.tex` (KOMA-Script letter with `\setkomavar{subject}`, `\begin{letter}`, `\opening` … `\closing`),
`ll/` (your CV), `Abschlusszeugnis_de.pdf` and a `build.sh` that writes `bewerbungsmappe_<first>_<last>.pdf`.

## Run

```sh
python3 agent.py --offen     # rate open postings
uv run --project langchain-variante uvicorn server:app --host 127.0.0.1 --port 8000   # UI on http://127.0.0.1:8000
python3 eval.py <rater>      # rater name as printed by agent.py, e.g. agent-v7-anforderungen-<model>
```

After changes in `frontend/`: `npm run build` there (the server picks up the new files, no restart).
For UI work, `npm run dev` in `frontend/` serves it with hot reload on http://127.0.0.1:5173 and passes `/api` to port 8000.

LangChain variant (from `langchain-variante/`): `uv run python agent_lc.py --offen`, then `python3 ../eval.py <rater>`.

As systemd user services (UI always on; placement offers imported as soon as a PDF lands in the inbox):

```sh
cp systemd/* ~/.config/systemd/user/ && systemctl --user daemon-reload
systemctl --user enable --now job-agent job-agent-vv.path
loginctl enable-linger                 # start at boot, keep running after logout
systemctl --user restart job-agent     # after code changes
```

The units assume the repo in `~/aimaster` and uv in `~/.local/bin`; adjust `WorkingDirectory`/`ExecStart` otherwise.

## Optional parts

**Taskz.** [Taskz](https://github.com/asdfkaba/Taskz) is a small self-hosted kanban board. With `TASKZ_URL` set, the
UI creates a task in "Interessant" when you decide to apply, attaches the application PDF when the letter is built and
moves the task to "Abgeschickt" when you mark it as sent. The token is read from `~/Bewerbungen/.taskz_token`
(`TASKZ_TOKEN_FILE`). Board, column and label ids in `taskz.py` (and the column names in `agent.py` and `server.py`)
are those of my instance; `GET <TASKZ_URL>/api/token` lists yours.

**Placement offers (Vermittlungsvorschläge).** Print the offer page from the BA portal as PDF into
`~/Bewerbungen/jobsuche/eingang/`. `vv.py` (run by `job-agent-vv.path`) stores it as "apply", creates the Taskz task
with the PDF (if Taskz is set up) and moves the PDF to `~/Bewerbungen/`. Offers are left out of evals and memory, since they are no free
decision. Other PDFs in the folder are left alone. Log: `journalctl --user -u job-agent-vv`.

## Data

Everything lives in one SQLite file, `jobsuche.db` (`JOBSUCHE_DB`). The agent does not search for jobs itself: you
put postings in, it rates them, you decide in the UI.

**Getting postings in.** `db.py` creates the database and imports postings as JSON:

```sh
python3 db.py add < stellen.json
```

```json
[{"id": "10000-1234567890-S", "quelle": "ba", "url": "https://…", "firma": "Beispiel GmbH",
  "titel": "Python-Entwickler (m/w/d)", "ort": "Nürnberg", "frist": null,
  "text_datei": "/tmp/anzeige.txt", "einschaetzung": "passt", "begruendung": "Python backend, fits the CV.",
  "gelesen": true}]
```

`id` must be stable per posting (e.g. the board's reference number). `text_datei` points to the ad text
(or pass `anzeige_text` directly); without text the agent cannot rate the posting. `einschaetzung` is a first
assessment by whoever found the posting (`passt`, `quereinstieg`, `grenzfall`, `weg`, `ungelesen`); it is stored as a
rating like the agent's, so the pre-filter can be evaluated too. Importing a posting again only fills in missing
fields. The same posting from a second source gets its own row with `duplikat_von` set to the first ID.

Where the JSON comes from is up to you: a script for a job board's API, job-alert e-mails, or an LLM assistant
that does the search. [`examples/jobsuche-skill/SKILL.md`](examples/jobsuche-skill/SKILL.md) is a
[Claude Code skill](https://code.claude.com/docs/en/skills) that does this: it collects postings, reads
them, pre-filters against `kriterien.md`, imports them with `db.py` and runs `agent.py --offen`.

**Tables.**
- `stellen`: one row per posting, with your decision in `entscheidung` (`bewerben`/`vormerken`/`nichts`,
  NULL = undecided) and `grund`
- `bewertungen`: every rating of a posting (the pre-filter's and each agent version's), compared by `eval.py`
- `embeddings`: vectors for the memory, filled by `gedaechtnis.py`

The full schema is in `db.py`. Cover-letter state is kept separately in `anschreiben.db` (LangGraph checkpoints).

## Self-checks

```sh
python3 agent.py --selfcheck && python3 eval.py --selfcheck && python3 gedaechtnis.py --selfcheck && python3 db.py selfcheck
uv run --project langchain-variante python taskz.py
uv run --project langchain-variante python vv.py --selfcheck
cd langchain-variante && uv run python anschreiben.py --selfcheck && uv run python agent_lc.py --selfcheck
```

## License

[MIT](LICENSE)
